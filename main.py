"""AI API 검증 플랫폼 — FastAPI 애플리케이션.

엔드포인트
- GET    /                     UI
- GET    /meta                 제공자/모델 카탈로그
- GET    /keys                 등록 키 목록(마스킹)
- POST   /keys                 키 등록
- PATCH  /keys/{id}            라벨/base_url/기본키 수정
- DELETE /keys/{id}            키 삭제
- POST   /keys/{id}/verify     키 유효성 검증
- POST   /test                 호출 테스트(비용·속도·이력)
- POST   /test/stream          SSE 스트리밍 테스트
- GET    /history              호출 이력
"""

from __future__ import annotations

import asyncio
import json
import re
import time

import httpx
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from sqlmodel import Session, SQLModel, select

from crypto import KeyDecryptionError, decrypt_key, encrypt_key, mask_key
from database import engine, get_session
from models import ApiKey, AppSetting, CallLog, ManagementKey, utcnow
from pricing import (
    DEFAULT_BASE_URLS,
    MODEL_CATALOG,
    PROVIDER_LABELS,
    calculate_cost,
    find_max_output_tokens,
    find_rate,
)
from providers import BaseProvider, ProviderError, create_provider
from providers.openrouter_admin import OpenRouterAdminClient, OpenRouterAdminError

STATIC_DIR = Path(__file__).with_name("static")
ProviderName = Literal[
    "openai", "openrouter", "routerplus", "anthropic", "gemini", "custom", "nvidia"
]


def _ensure_schema() -> None:
    """기존 SQLite DB에 새 컬럼(ApiKey.model)을 추가한다."""
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as conn:
        columns = {
            row[1] for row in conn.exec_driver_sql("PRAGMA table_info(apikey)")
        }
        if columns and "model" not in columns:
            conn.exec_driver_sql("ALTER TABLE apikey ADD COLUMN model VARCHAR")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    SQLModel.metadata.create_all(engine)
    _ensure_schema()
    yield


app = FastAPI(title="AI API 검증 도구", version="1.0.0", lifespan=lifespan)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --------------------------------------------------------------------------
# 요청 스키마
# --------------------------------------------------------------------------
class ApiKeyCreate(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    provider: ProviderName
    api_key: str = Field(min_length=8, max_length=512)
    base_url: Optional[str] = None
    model: Optional[str] = Field(default=None, max_length=200)
    is_default: bool = False

    @model_validator(mode="after")
    def _normalize(self) -> "ApiKeyCreate":
        self.label = self.label.strip()
        self.api_key = self.api_key.strip()
        if not self.label:
            raise ValueError("라벨을 입력하세요.")
        if self.base_url:
            self.base_url = self.base_url.strip().rstrip("/")
            if not self.base_url.startswith(("http://", "https://")):
                raise ValueError("base_url 은 http:// 또는 https:// 로 시작해야 합니다.")
        if self.model is not None:
            self.model = self.model.strip() or None
        if self.provider == "custom" and not self.base_url:
            raise ValueError("custom 제공자는 base_url 이 필요합니다.")
        return self


class ApiKeyUpdate(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=100)
    base_url: Optional[str] = None
    model: Optional[str] = Field(default=None, max_length=200)
    is_default: Optional[bool] = None

    @model_validator(mode="after")
    def _normalize(self) -> "ApiKeyUpdate":
        if self.label is not None:
            self.label = self.label.strip()
            if not self.label:
                raise ValueError("라벨을 입력하세요.")
        if self.model is not None:
            self.model = self.model.strip()
        if self.base_url is not None:
            self.base_url = self.base_url.strip().rstrip("/")
            if self.base_url and not self.base_url.startswith(
                ("http://", "https://")
            ):
                raise ValueError("base_url 은 http:// 또는 https:// 로 시작해야 합니다.")
        return self


class TestRequest(BaseModel):
    key_id: int
    prompt: str = Field(min_length=1, max_length=20000)
    model: str = Field(min_length=1, max_length=200)
    max_tokens: int = Field(default=512, ge=16, le=8192)


class TestSettings(BaseModel):
    key_id: Optional[int] = None
    models: list[str] = Field(default_factory=list)
    max_tokens: int = Field(default=512, ge=16, le=8192)
    prompt: str = Field(default="한 문장으로 자기소개 해줘.", max_length=20000)
    stream: bool = False

    @model_validator(mode="after")
    def _normalize(self) -> "TestSettings":
        cleaned: list[str] = []
        for model in self.models:
            name = model.strip()[:200]
            if name and name not in cleaned:
                cleaned.append(name)
        self.models = cleaned[:100]
        return self


class KeyFormSettings(BaseModel):
    label: str = Field(default="", max_length=100)
    provider: ProviderName = "openai"
    base_url: Optional[str] = Field(default=None, max_length=500)
    model: Optional[str] = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _normalize(self) -> "KeyFormSettings":
        self.label = self.label.strip()
        if self.base_url is not None:
            self.base_url = self.base_url.strip().rstrip("/")
            if self.base_url and not self.base_url.startswith(
                ("http://", "https://")
            ):
                raise ValueError("base_url 은 http:// 또는 https:// 로 시작해야 합니다.")
            self.base_url = self.base_url or None
        if self.model is not None:
            self.model = self.model.strip() or None
        return self


class UISettings(BaseModel):
    active_tab: Literal["keys", "test", "history", "admin"] = "keys"
    test: TestSettings = Field(default_factory=TestSettings)
    key_form: KeyFormSettings = Field(default_factory=KeyFormSettings)


class AdminKeySave(BaseModel):
    label: str = Field(default="OpenRouter 관리자 키", max_length=100)
    api_key: str = Field(min_length=8, max_length=512)

    @model_validator(mode="after")
    def _normalize(self) -> "AdminKeySave":
        self.label = self.label.strip() or "OpenRouter 관리자 키"
        self.api_key = self.api_key.strip()
        if len(self.api_key) < 8:
            raise ValueError("관리자 키를 입력하세요.")
        return self


class AdminKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    limit: Optional[float] = Field(default=None, ge=0, lt=1000000)
    limit_reset: Optional[Literal["daily", "weekly", "monthly"]] = None
    expires_at: Optional[str] = Field(default=None, max_length=40)
    model: Optional[str] = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _normalize(self) -> "AdminKeyCreate":
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("키 이름을 입력하세요.")
        if self.expires_at is not None:
            self.expires_at = self.expires_at.strip() or None
        if self.expires_at:
            try:
                parsed = datetime.fromisoformat(
                    self.expires_at.replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise ValueError(
                    "expires_at 은 ISO 8601 형식이어야 합니다. 예: 2027-12-31T23:59:59Z"
                ) from exc
            if parsed.tzinfo is None:
                raise ValueError("expires_at 에 시간대(Z 또는 +00:00)를 포함하세요.")
        if self.model is not None:
            self.model = self.model.strip() or None
        return self


_SETTINGS_KEY = "ui"

_OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
_FREE_MODELS_CACHE: list[dict] = []
_FREE_MODELS_EXPIRES: float = 0.0
_FREE_MODELS_TTL = 600.0


# --------------------------------------------------------------------------
# 헬퍼
# --------------------------------------------------------------------------
def _masked_key(row: ApiKey) -> str:
    try:
        return mask_key(decrypt_key(row.encrypted_key))
    except KeyDecryptionError:
        return "복호화 실패"


def _iso_utc(value: datetime) -> str:
    """SQLite는 tzinfo를 보관하지 않으므로 naive 값은 UTC로 간주해 오프셋을 붙인다."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _key_out(row: ApiKey) -> dict:
    return {
        "id": row.id,
        "label": row.label,
        "provider": row.provider,
        "provider_label": PROVIDER_LABELS.get(row.provider, row.provider),
        "base_url": row.base_url,
        "model": row.model,
        "is_default": row.is_default,
        "masked_key": _masked_key(row),
        "created_at": _iso_utc(row.created_at),
    }


def _get_key(session: Session, key_id: int) -> ApiKey:
    record = session.get(ApiKey, key_id)
    if record is None:
        raise HTTPException(status_code=404, detail="등록된 키를 찾을 수 없습니다.")
    return record


def _provider_for(record: ApiKey) -> BaseProvider:
    try:
        raw_key = decrypt_key(record.encrypted_key)
    except KeyDecryptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        return create_provider(record.provider, raw_key, record.base_url)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _log(
    session: Session,
    *,
    key_id: Optional[int],
    key_label: Optional[str],
    provider: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    success: bool = True,
    error: Optional[str] = None,
) -> None:
    session.add(
        CallLog(
            key_id=key_id,
            key_label=key_label,
            provider=provider,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            success=success,
            error=error[:500] if error else None,
        )
    )
    session.commit()


def _admin_row(session: Session) -> Optional[ManagementKey]:
    return session.get(ManagementKey, 1)


def _admin_status(row: Optional[ManagementKey]) -> dict:
    if row is None:
        return {
            "configured": False,
            "label": None,
            "masked_key": None,
            "created_at": None,
        }
    try:
        masked = mask_key(decrypt_key(row.encrypted_key))
    except KeyDecryptionError:
        masked = "복호화 실패"
    return {
        "configured": True,
        "label": row.label,
        "masked_key": masked,
        "created_at": _iso_utc(row.created_at),
    }


def _admin_client(session: Session) -> OpenRouterAdminClient:
    row = _admin_row(session)
    if row is None:
        raise HTTPException(
            status_code=400, detail="OpenRouter 관리자 키가 등록되지 않았습니다."
        )
    try:
        raw_key = decrypt_key(row.encrypted_key)
    except KeyDecryptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return OpenRouterAdminClient(raw_key)


def _admin_http_error(exc: OpenRouterAdminError) -> HTTPException:
    code = exc.status_code if exc.status_code in (400, 401, 403, 404, 429) else 400
    return HTTPException(status_code=code, detail=str(exc))


def _admin_key_out(item: dict) -> dict:
    return {
        "hash": item.get("hash"),
        "name": item.get("name") or item.get("label"),
        "label": item.get("label"),
        "disabled": bool(item.get("disabled")),
        "limit": item.get("limit"),
        "limit_remaining": item.get("limit_remaining"),
        "limit_reset": item.get("limit_reset"),
        "usage": item.get("usage") or 0.0,
        "usage_daily": item.get("usage_daily") or 0.0,
        "usage_monthly": item.get("usage_monthly") or 0.0,
        "created_at": item.get("created_at"),
        "last_used_at": item.get("last_used_at"),
        "expires_at": item.get("expires_at"),
    }


def _clear_other_defaults(session: Session, keep_id: Optional[int]) -> None:
    rows = session.exec(select(ApiKey).where(ApiKey.is_default == True)).all()  # noqa: E712
    for row in rows:
        if row.id != keep_id:
            row.is_default = False
            session.add(row)


# --------------------------------------------------------------------------
# UI / 메타
# --------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/meta")
def meta() -> dict:
    return {
        "labels": PROVIDER_LABELS,
        "models": MODEL_CATALOG,
        "default_base_urls": DEFAULT_BASE_URLS,
    }


@app.get("/settings")
def get_settings(session: Session = Depends(get_session)) -> UISettings:
    row = session.get(AppSetting, _SETTINGS_KEY)
    if row is None:
        return UISettings()
    try:
        return UISettings.model_validate_json(row.value)
    except ValueError:
        # 형식이 깨진 설정은 기본값으로 대체한다.
        return UISettings()


@app.put("/settings")
def put_settings(
    body: UISettings, session: Session = Depends(get_session)
) -> UISettings:
    row = session.get(AppSetting, _SETTINGS_KEY)
    payload = body.model_dump_json()
    if row is None:
        row = AppSetting(key=_SETTINGS_KEY, value=payload)
    else:
        row.value = payload
        row.updated_at = utcnow()
    session.add(row)
    session.commit()
    return body


# --------------------------------------------------------------------------
# OpenRouter 관리자(Management API) 연동
# --------------------------------------------------------------------------
async def _load_openrouter_free_models() -> list[dict]:
    """OpenRouter 공개 모델 목록에서 무료 모델만 골라 반환한다(10분 캐시)."""
    global _FREE_MODELS_CACHE, _FREE_MODELS_EXPIRES
    now = time.monotonic()
    if _FREE_MODELS_CACHE and now < _FREE_MODELS_EXPIRES:
        return _FREE_MODELS_CACHE
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                _OPENROUTER_MODELS_URL,
                headers={"User-Agent": "ai-api-verifier/1.0"},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"OpenRouter 모델 목록 연결 실패: {exc}"
        ) from exc
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"OpenRouter 모델 목록 오류: HTTP {response.status_code}",
        )
    try:
        items = response.json().get("data") or []
    except ValueError as exc:
        raise HTTPException(
            status_code=502, detail="OpenRouter 모델 목록 응답을 해석하지 못했습니다."
        ) from exc
    free: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "")
        if not model_id:
            continue
        pricing = item.get("pricing") or {}
        try:
            prompt_price = float(pricing.get("prompt", 1) or 0)
            completion_price = float(pricing.get("completion", 1) or 0)
        except (TypeError, ValueError):
            continue
        if model_id.endswith(":free") or (
            prompt_price == 0 and completion_price == 0
        ):
            arch = item.get("architecture") or {}
            output_modalities = arch.get("output_modalities") or []
            # 음악·이미지 등 텍스트 외 출력 모델은 일반 채팅 호출 테스트에서 제외한다.
            if output_modalities and any(m != "text" for m in output_modalities):
                continue
            supported = item.get("supported_parameters") or []
            # tools 전용 등 일반 텍스트 생성을 지원하지 않는 모델은 제외한다.
            if supported and "max_tokens" not in supported:
                continue
            arch_name = item.get("name") or model_id
            tags = _model_tags(
                model_id,
                arch_name,
                arch.get("input_modalities"),
                output_modalities,
                str(item.get("description") or ""),
            )
            free.append(
                {
                    "id": model_id,
                    "name": arch_name,
                    "context_length": item.get("context_length"),
                    "output_modalities": output_modalities,
                    "tags": tags,
                    "coding": "코딩" in tags,
                }
            )
    # 코딩 모델을 먼저, 나머지는 이름순으로 정렬한다.
    free.sort(key=lambda m: (not m["coding"], m["id"]))
    _FREE_MODELS_CACHE = free
    _FREE_MODELS_EXPIRES = now + _FREE_MODELS_TTL
    return free


@app.get("/openrouter/free-models")
async def openrouter_free_models() -> dict:
    models = await _load_openrouter_free_models()
    return {"models": models, "count": len(models)}


@app.get("/openrouter/coding-models")
async def openrouter_coding_models() -> dict:
    """OpenRouter 무료 모델 중 코딩 모델만 골라 반환한다."""
    models = [m for m in await _load_openrouter_free_models() if m.get("coding")]
    return {"models": models, "count": len(models)}


_OR_MODEL_META_CACHE: dict[str, dict] = {}
_OR_MODEL_META_EXPIRES: float = 0.0

_CODING_TOKENS = (
    "code", "coder", "codestral", "codellama", "starcoder", "devstral",
    "programming", "poolside",
)
_MEDIA_TOKENS = (
    "lyria", "clip", "video", "image", "dall-e", "sora", "veo", "whisper",
    "audio", "music", "diffusion", "flux", "stable-diffusion", "tts", "speech",
)


_CODING_PHRASES = (
    "coding", "software engineering", "programmer", "code generation",
    "agentic coding", "code assistant", "for developers",
)


def _model_tags(
    model_id: str,
    name: str = "",
    input_modalities: Optional[list] = None,
    output_modalities: Optional[list] = None,
    description: str = "",
) -> list[str]:
    """모델 종류 태그(텍스트/언어/영상/코딩)를 추정한다."""
    low = f"{model_id} {name}".lower()
    desc_low = (description or "").lower()
    ins = [str(m).lower() for m in (input_modalities or [])]
    outs = [str(m).lower() for m in (output_modalities or [])]
    tags: list[str] = []
    if not ins or "text" in ins:
        tags.append("텍스트")
    if not outs or "text" in outs:
        tags.append("언어")
    if any(m in ("image", "video", "audio") for m in outs):
        tags.append("영상")
    elif any(tok in low for tok in _MEDIA_TOKENS):
        tags.append("영상")
    if any(tok in low for tok in _CODING_TOKENS) or any(
        phrase in desc_low for phrase in _CODING_PHRASES
    ):
        tags.append("코딩")
    out: list[str] = []
    for tag in tags:
        if tag not in out:
            out.append(tag)
    return out


async def _load_openrouter_model_meta() -> dict[str, dict]:
    """OpenRouter 공개 모델 목록에서 모델별 한도와 종류(10분 캐시)를 모은다."""
    global _OR_MODEL_META_CACHE, _OR_MODEL_META_EXPIRES
    now = time.monotonic()
    if _OR_MODEL_META_CACHE and now < _OR_MODEL_META_EXPIRES:
        return _OR_MODEL_META_CACHE
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            _OPENROUTER_MODELS_URL,
            headers={"User-Agent": "ai-api-verifier/1.0"},
        )
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"OpenRouter 모델 목록 오류: HTTP {response.status_code}",
        )
    meta: dict[str, dict] = {}
    for item in response.json().get("data") or []:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "")
        if not model_id:
            continue
        top = item.get("top_provider") or {}
        arch = item.get("architecture") or {}
        max_output = top.get("max_completion_tokens")
        if not isinstance(max_output, (int, float)) or max_output <= 0:
            max_output = None
        context = item.get("context_length") or top.get("context_length")
        if not isinstance(context, (int, float)) or context <= 0:
            context = None
        max_input = None
        if context:
            max_input = int(max(0, context - max_output)) if max_output else int(context)
        meta[model_id] = {
            "max_output_tokens": int(max_output) if max_output else None,
            "context_length": int(context) if context else None,
            "max_input_tokens": max_input,
            "tags": _model_tags(
                model_id,
                str(item.get("name") or ""),
                arch.get("input_modalities"),
                arch.get("output_modalities"),
                str(item.get("description") or ""),
            ),
        }
    _OR_MODEL_META_CACHE = meta
    _OR_MODEL_META_EXPIRES = now + _FREE_MODELS_TTL
    return meta


_TOOL_MAX_OUTPUT_CAP = 8192  # UI·서버가 받는 max_tokens 상한


def _norm_model_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _find_matched_openrouter_meta(catalog: dict[str, dict], model: str) -> Optional[dict]:
    """다른 제공자의 모델명을 OpenRouter 목록의 같은 모델과 맞춰 본다."""
    norm_full = _norm_model_name(model)
    short = _norm_model_name(model.rsplit("/", 1)[-1].replace(":free", ""))
    if not short:
        return None
    short_match: Optional[dict] = None
    for mid, meta in catalog.items():
        if _norm_model_name(mid) == norm_full and meta.get("max_output_tokens"):
            return meta
        base = _norm_model_name(mid.rsplit("/", 1)[-1].replace(":free", ""))
        if base == short and meta.get("max_output_tokens") and short_match is None:
            short_match = meta
    return short_match


@app.get("/model-limit")
async def model_limit(
    key_id: int = Query(..., ge=1),
    model: str = Query(..., min_length=1, max_length=200),
    session: Session = Depends(get_session),
) -> dict:
    """선택한 모델의 한도(입력/출력/컨텍스트)와 종류를 찾는다. UI가 모델 표를 채운다."""
    record = _get_key(session, key_id)
    model = model.strip()
    limit: Optional[int] = None
    context_length: Optional[int] = None
    max_input: Optional[int] = None
    tags: Optional[list] = None
    source: Optional[str] = None
    if record.provider == "openrouter":
        try:
            catalog = await _load_openrouter_model_meta()
            meta = catalog.get(model)
            if meta:
                limit = meta.get("max_output_tokens")
                context_length = meta.get("context_length")
                max_input = meta.get("max_input_tokens")
                tags = meta.get("tags")
                if limit or context_length:
                    source = "provider_api"
        except (HTTPException, httpx.HTTPError, ValueError):
            limit = None
    elif record.provider == "gemini":
        try:
            raw_key = decrypt_key(record.encrypted_key)
        except KeyDecryptionError:
            raw_key = ""
        if raw_key:
            base_url = (
                record.base_url
                or DEFAULT_BASE_URLS.get("gemini")
                or "https://generativelanguage.googleapis.com/v1beta"
            ).rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    response = await client.get(
                        f"{base_url}/models/{model}",
                        headers={"x-goog-api-key": raw_key},
                    )
                if response.status_code < 400:
                    info = response.json()
                    value = info.get("outputTokenLimit")
                    if isinstance(value, (int, float)) and value > 0:
                        limit = int(value)
                    input_value = info.get("inputTokenLimit")
                    if isinstance(input_value, (int, float)) and input_value > 0:
                        max_input = int(input_value)
                        context_length = int(input_value)
                    if limit or max_input:
                        source = "provider_api"
            except (httpx.HTTPError, ValueError, UnicodeEncodeError):
                limit = None
    if not limit:
        limit = find_max_output_tokens(record.provider, model)
        if limit and not source:
            source = "static"
    # OpenRouter가 아닌 제공자(NVIDIA 등)도 OpenRouter 목록에 같은 모델이 있으면 한도를 가져온다.
    if (not limit or context_length is None) and record.provider != "openrouter":
        try:
            catalog = await _load_openrouter_model_meta()
            matched = _find_matched_openrouter_meta(catalog, model)
            if matched:
                if not limit and matched.get("max_output_tokens"):
                    limit = matched["max_output_tokens"]
                if context_length is None:
                    context_length = matched.get("context_length")
                    max_input = matched.get("max_input_tokens")
                if not tags and matched.get("tags"):
                    tags = matched["tags"]
                source = source or "openrouter_match"
        except (HTTPException, httpx.HTTPError, ValueError):
            pass
    if not tags:
        tags = _model_tags(model)
    return {
        "model": model,
        "max_output_tokens": limit,
        "applied": min(limit, _TOOL_MAX_OUTPUT_CAP) if limit else None,
        "cap": _TOOL_MAX_OUTPUT_CAP,
        "max_input_tokens": max_input,
        "context_length": context_length,
        "tags": tags,
        "source": source,
    }


async def _nvidia_chat_models(base_url: str, api_key: str) -> list[str]:
    """NVIDIA 모델 목록 중 실제 채팅 호출이 되는 모델만 골라 반환한다."""
    _NON_CHAT = (
        "embed", "clip", "detector", "guard", "safety", "translate",
        "calibration", "pii", "gliner", "arctic", "starcoder", "embedqa",
        "nvclip", "riva", "cosmos", "vqa", "retriever",
    )
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except (httpx.HTTPError, UnicodeEncodeError):
        return []
    if response.status_code >= 400:
        return []
    try:
        items = response.json().get("data") or []
    except ValueError:
        return []
    candidates: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id or model_id in candidates:
            continue
        low = model_id.lower()
        if any(tok in low for tok in _NON_CHAT):
            continue
        candidates.append(model_id)
    # 실제 채팅 호출이 되는 모델만 남긴다 (동시 4개).
    import asyncio as _asyncio
    sem = _asyncio.Semaphore(4)

    async def _probe(model_id: str) -> bool:
        async with sem:
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    probe = await client.post(
                        f"{base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={
                            "model": model_id,
                            "messages": [{"role": "user", "content": "hi"}],
                            "max_tokens": 8,
                        },
                    )
                return probe.status_code == 200
            except (httpx.HTTPError, UnicodeEncodeError):
                return False

    results = await _asyncio.gather(*[_probe(m) for m in candidates])
    working = [m for m, ok in zip(candidates, results) if ok]
    working.sort()
    return working


@app.get("/nvidia/models")
async def nvidia_models(
    key_id: int = Query(..., ge=1), session: Session = Depends(get_session)
) -> dict:
    """선택한 NVIDIA 키로 사용 가능한 모델 목록을 조회한다(모두 무료 프로토타이핑)."""
    record = _get_key(session, key_id)
    if record.provider != "nvidia":
        raise HTTPException(
            status_code=400, detail="NVIDIA 키에서만 모델 목록을 볼 수 있습니다."
        )
    try:
        raw_key = decrypt_key(record.encrypted_key)
    except KeyDecryptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    base_url = (
        record.base_url
        or DEFAULT_BASE_URLS.get("nvidia")
        or "https://integrate.api.nvidia.com/v1"
    ).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {raw_key}"},
            )
    except UnicodeEncodeError as exc:
        raise HTTPException(
            status_code=400, detail="API 키에 사용할 수 없는 문자가 포함되어 있습니다."
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"NVIDIA 연결 실패: {exc}"
        ) from exc
    if response.status_code >= 400:
        raise HTTPException(
            status_code=400,
            detail=f"NVIDIA 모델 목록 조회 실패: HTTP {response.status_code}",
        )
    try:
        response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=502, detail="NVIDIA 모델 목록 응답을 해석하지 못했습니다."
        ) from exc
    models = await _nvidia_chat_models(base_url, raw_key)
    return {"models": models, "count": len(models)}


class NvidiaModelsPreview(BaseModel):
    api_key: str = Field(min_length=8, max_length=512)
    base_url: Optional[str] = None

    @model_validator(mode="after")
    def _normalize(self) -> "NvidiaModelsPreview":
        self.api_key = self.api_key.strip()
        if self.base_url is not None:
            self.base_url = self.base_url.strip().rstrip("/")
        return self


@app.post("/nvidia/models/preview")
async def nvidia_models_preview(body: NvidiaModelsPreview) -> dict:
    """등록 전 NVIDIA 키로 사용 가능한 모델 목록을 조회한다(프리뷰)."""
    base_url = (
        body.base_url
        or DEFAULT_BASE_URLS.get("nvidia")
        or "https://integrate.api.nvidia.com/v1"
    ).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {body.api_key}"},
            )
    except UnicodeEncodeError as exc:
        raise HTTPException(
            status_code=400, detail="API 키에 사용할 수 없는 문자가 포함되어 있습니다."
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"NVIDIA 연결 실패: {exc}"
        ) from exc
    if response.status_code >= 400:
        raise HTTPException(
            status_code=400,
            detail=f"NVIDIA 모델 목록 조회 실패: HTTP {response.status_code}",
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=502, detail="NVIDIA 모델 목록 응답을 해석하지 못했습니다."
        ) from exc
    _NON_CHAT = (
        "embed", "clip", "detector", "guard", "safety", "translate",
        "calibration", "pii", "gliner", "arctic", "starcoder", "embedqa",
        "nvclip", "riva", "cosmos", "vqa", "retriever",
    )
    models = []
    for item in (data.get("data") or []):
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or mid in models:
            continue
        low = mid.lower()
        if any(tok in low for tok in _NON_CHAT):
            continue
        models.append(mid)
    models.sort()
    return {"models": models, "count": len(models)}


@app.get("/openrouter/free-limit")
async def openrouter_free_limit(
    key_id: int = Query(..., ge=1), session: Session = Depends(get_session)
) -> dict:
    """선택한 OpenRouter 키의 오늘 무료 모델 사용량/한도/남은 횟수를 조회한다."""
    record = _get_key(session, key_id)
    if record.provider != "openrouter":
        raise HTTPException(
            status_code=400, detail="OpenRouter 키에서만 무료 한도를 볼 수 있습니다."
        )
    try:
        raw_key = decrypt_key(record.encrypted_key)
    except KeyDecryptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    base_url = (
        record.base_url
        or DEFAULT_BASE_URLS.get("openrouter")
        or "https://openrouter.ai/api/v1"
    ).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                f"{base_url}/key",
                headers={"Authorization": f"Bearer {raw_key}"},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"OpenRouter 연결 실패: {exc}"
        ) from exc
    if response.status_code >= 400:
        raise HTTPException(
            status_code=400,
            detail=f"무료 한도 조회 실패: HTTP {response.status_code}",
        )
    try:
        data = response.json().get("data") or {}
    except ValueError as exc:
        raise HTTPException(
            status_code=502, detail="무료 한도 응답을 해석하지 못했습니다."
        ) from exc
    quota = data.get("free_model_daily_requests") or {}
    return {
        "used": int(quota.get("used") or 0),
        "limit": int(quota.get("limit") or 0),
        "remaining": int(quota.get("remaining") or 0),
        "is_free_tier": bool(data.get("is_free_tier")),
        "resets": "매일 00:00 UTC (한국 시간 09:00)",
        "key_label": record.label,
    }


@app.get("/openrouter/admin/status")
def openrouter_admin_status(session: Session = Depends(get_session)) -> dict:
    return _admin_status(_admin_row(session))


@app.put("/openrouter/admin/key")
async def save_openrouter_admin_key(
    body: AdminKeySave, session: Session = Depends(get_session)
) -> dict:
    client = OpenRouterAdminClient(body.api_key)
    try:
        await client.verify()
    except OpenRouterAdminError as exc:
        raise _admin_http_error(exc) from exc
    row = _admin_row(session)
    if row is None:
        row = ManagementKey(
            id=1, label=body.label, encrypted_key=encrypt_key(body.api_key)
        )
    else:
        row.label = body.label
        row.encrypted_key = encrypt_key(body.api_key)
        row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _admin_status(row)


@app.delete("/openrouter/admin/key")
def delete_openrouter_admin_key(session: Session = Depends(get_session)) -> dict:
    row = _admin_row(session)
    if row is not None:
        session.delete(row)
        session.commit()
    return {"ok": True}


@app.get("/openrouter/admin/credits")
async def openrouter_admin_credits(session: Session = Depends(get_session)) -> dict:
    client = _admin_client(session)
    try:
        info = await client.credits()
    except OpenRouterAdminError as exc:
        raise _admin_http_error(exc) from exc
    total = info["total_credits"]
    usage = info["total_usage"]
    return {
        "total_credits": total,
        "total_usage": usage,
        "remaining": round(total - usage, 6),
    }


@app.get("/openrouter/admin/keys")
async def openrouter_admin_keys(
    include_disabled: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> dict:
    client = _admin_client(session)
    try:
        items = await client.list_keys(
            include_disabled=include_disabled, include_expired=True, offset=offset
        )
    except OpenRouterAdminError as exc:
        raise _admin_http_error(exc) from exc
    return {"keys": [_admin_key_out(item) for item in items], "offset": offset}


@app.post("/openrouter/admin/keys", status_code=201)
async def create_openrouter_admin_key(
    body: AdminKeyCreate, session: Session = Depends(get_session)
) -> dict:
    client = _admin_client(session)
    try:
        created = await client.create_key(
            name=body.name,
            limit=body.limit,
            limit_reset=body.limit_reset,
            expires_at=body.expires_at,
        )
    except OpenRouterAdminError as exc:
        raise _admin_http_error(exc) from exc
    plain_key = created.get("key")
    data = created.get("data") if isinstance(created.get("data"), dict) else {}
    if not isinstance(plain_key, str) or not plain_key:
        raise HTTPException(
            status_code=502, detail="OpenRouter 응답에 생성된 키가 없습니다."
        )
    record = ApiKey(
        label=body.name,
        provider="openrouter",
        base_url=None,
        model=body.model,
        encrypted_key=encrypt_key(plain_key),
        is_default=False,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return {"created": _admin_key_out(data), "app_key": _key_out(record)}


@app.delete("/openrouter/admin/keys/{key_hash}")
async def delete_openrouter_admin_key(
    key_hash: str, session: Session = Depends(get_session)
) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", key_hash):
        raise HTTPException(status_code=422, detail="올바르지 않은 키 해시입니다.")
    client = _admin_client(session)
    try:
        result = await client.delete_key(key_hash)
    except OpenRouterAdminError as exc:
        raise _admin_http_error(exc) from exc
    return {
        "deleted": bool(result.get("deleted", True)),
        "propagation_seconds": result.get("propagation_seconds"),
    }


# --------------------------------------------------------------------------
# 키 관리 CRUD
# --------------------------------------------------------------------------
@app.get("/keys")
def list_keys(session: Session = Depends(get_session)) -> list[dict]:
    rows = session.exec(select(ApiKey).order_by(ApiKey.created_at.asc())).all()
    return [_key_out(row) for row in rows]


@app.post("/keys", status_code=201)
def create_key(body: ApiKeyCreate, session: Session = Depends(get_session)) -> dict:
    if body.is_default:
        _clear_other_defaults(session, None)
    record = ApiKey(
        label=body.label,
        provider=body.provider,
        base_url=body.base_url,
        model=body.model,
        encrypted_key=encrypt_key(body.api_key),
        is_default=body.is_default,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    out = _key_out(record)
    out["masked_key"] = mask_key(body.api_key)
    return out


@app.patch("/keys/{key_id}")
def update_key(
    key_id: int, body: ApiKeyUpdate, session: Session = Depends(get_session)
) -> dict:
    record = _get_key(session, key_id)
    if body.label is not None:
        record.label = body.label
    if body.model is not None:
        record.model = body.model or None
    if body.base_url is not None:
        if record.provider == "custom" and not body.base_url:
            raise HTTPException(
                status_code=422, detail="custom 제공자는 base_url 이 필요합니다."
            )
        record.base_url = body.base_url or None
    if body.is_default is not None:
        record.is_default = body.is_default
    if body.is_default:
        _clear_other_defaults(session, record.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return _key_out(record)


@app.delete("/keys/{key_id}")
def delete_key(key_id: int, session: Session = Depends(get_session)) -> dict:
    record = _get_key(session, key_id)
    session.delete(record)
    session.commit()
    return {"ok": True, "deleted_id": key_id}


# --------------------------------------------------------------------------
# 검증 / 호출 / 스트리밍 / 이력
# --------------------------------------------------------------------------
@app.get("/keys/{key_id}/secret")
def get_key_secret(key_id: int, session: Session = Depends(get_session)) -> dict:
    record = _get_key(session, key_id)
    try:
        raw = decrypt_key(record.encrypted_key)
    except KeyDecryptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"api_key": raw}


@app.post("/keys/{key_id}/verify")
async def verify_saved_key(
    key_id: int, session: Session = Depends(get_session)
) -> dict:
    record = _get_key(session, key_id)
    provider = _provider_for(record)
    valid, message = await provider.validate()
    return {
        "valid": valid,
        "message": message,
        "provider": record.provider,
        "label": record.label,
    }


_FREE_DAILY_LIMIT_HINT = (
    "OpenRouter 무료 모델 일일 한도를 다 썼습니다. "
    "한도는 매일 00:00 UTC(한국 시간 09:00)에 초기화됩니다. "
    "5크레딧 이상 충전하면 하루 1000회로 늘어납니다: https://openrouter.ai/settings/credits"
)

_UPSTREAM_LIMIT_HINT = (
    "지금 이 모델을 서비스하는 업체(provider)가 잠시 요청을 막았습니다. "
    "내 일일 한도와는 상관이 없습니다. 잠시 뒤 다시 실행하거나 다른 모델을 쓰세요. "
    "OpenRouter 설정에서 내 provider 키(BYOK)를 넣으면 내 한도로 쓸 수 있습니다: "
    "https://openrouter.ai/workspaces/default/byok"
)


async def _call_with_retry(
    provider: BaseProvider, prompt: str, model: str, max_tokens: int
):
    """일시적 429/502/503과 추론 모델의 빈 응답을 한 번씩 재시도한다."""
    rate_delays = (3.0, 8.0, 15.0)
    rate_attempts = 0
    empty_retries = 0
    while True:
        try:
            result = await provider.call(prompt, model, max_tokens=max_tokens)
        except ProviderError as exc:
            message = str(exc).lower()
            daily_limit = (
                "free-models-per-day" in message
                or "free model requests per day" in message
            )
            # 일일 무료 한도 초과는 기다려도 그날 안에는 풀리지 않으므로 재시도하지 않는다.
            if daily_limit:
                raise ProviderError(
                    f"{_FREE_DAILY_LIMIT_HINT} [원문] {exc}", exc.status_code
                ) from exc
            if exc.status_code in (429, 502, 503) and rate_attempts < len(rate_delays):
                await asyncio.sleep(rate_delays[rate_attempts])
                rate_attempts += 1
                continue
            if exc.status_code == 429:
                upstream = (
                    "rate-limited upstream" in message
                    or "provider returned error" in message
                )
                hint = _UPSTREAM_LIMIT_HINT if upstream else (
                    "요청이 너무 많아 잠시 막혔습니다. 잠시 뒤 다시 실행하세요."
                )
                raise ProviderError(f"{hint} [원문] {exc}", exc.status_code) from exc
            raise
        # 추론 모델이 토큰 한도를 모두 추론에 쓰면 본문이 비어 돌아온다 → 한도를 2배로 늘려 1회 재시도
        if (
            not (result.text or "").strip()
            and result.usage.completion_tokens >= max_tokens
            and max_tokens < 8192
            and empty_retries < 2
        ):
            empty_retries += 1
            max_tokens = min(8192, max_tokens * 2)
            continue
        return result


@app.post("/test")
async def test_call(
    body: TestRequest, session: Session = Depends(get_session)
) -> dict:
    record = _get_key(session, body.key_id)
    provider = _provider_for(record)
    started = time.perf_counter()

    try:
        result = await _call_with_retry(
            provider, body.prompt, body.model, body.max_tokens
        )
    except ProviderError as exc:
        latency = (time.perf_counter() - started) * 1000
        _log(
            session,
            key_id=record.id,
            key_label=record.label,
            provider=record.provider,
            model=body.model,
            latency_ms=latency,
            success=False,
            error=str(exc),
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 예기치 못한 오류도 이력에 남긴다
        latency = (time.perf_counter() - started) * 1000
        _log(
            session,
            key_id=record.id,
            key_label=record.label,
            provider=record.provider,
            model=body.model,
            latency_ms=latency,
            success=False,
            error=str(exc),
        )
        raise HTTPException(
            status_code=400, detail=f"호출 실패: {exc}"
        ) from exc

    latency_ms = (time.perf_counter() - started) * 1000
    cost = calculate_cost(
        record.provider,
        result.usage.model,
        result.usage.prompt_tokens,
        result.usage.completion_tokens,
    )
    _log(
        session,
        key_id=record.id,
        key_label=record.label,
        provider=record.provider,
        model=result.usage.model,
        prompt_tokens=result.usage.prompt_tokens,
        completion_tokens=result.usage.completion_tokens,
        cost_usd=cost,
        latency_ms=latency_ms,
    )
    return {
        "text": result.text,
        "provider": record.provider,
        "label": record.label,
        "usage": {
            "model": result.usage.model,
            "prompt_tokens": result.usage.prompt_tokens,
            "completion_tokens": result.usage.completion_tokens,
        },
        "latency_ms": round(latency_ms, 2),
        "cost_usd": round(cost, 8),
        "priced": find_rate(record.provider, result.usage.model) is not None,
    }


@app.post("/test/stream")
async def test_stream(
    body: TestRequest, session: Session = Depends(get_session)
) -> StreamingResponse:
    record = _get_key(session, body.key_id)
    provider = _provider_for(record)

    # 스트리밍은 응답 후 실행되므로 세션에 묶인 ORM 객체 대신 값만 넘긴다.
    key_id = record.id
    key_label = record.label
    provider_name = record.provider
    prompt = body.prompt
    model = body.model
    max_tokens = body.max_tokens
    started = time.perf_counter()

    def write_log(
        success: bool,
        latency_ms: float,
        error: Optional[str] = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        log_model = model
        usage_model = None
        if success and getattr(provider, "last_usage", None) is not None:
            try:
                prompt_tokens = provider.last_usage.prompt_tokens
                completion_tokens = provider.last_usage.completion_tokens
                if provider.last_usage.model:
                    log_model = provider.last_usage.model
            except Exception:  # noqa: BLE001 - 사용량 파싱 실패는 무시
                pass
        cost = calculate_cost(
            provider_name, log_model, prompt_tokens, completion_tokens
        ) if success else 0.0
        with Session(engine) as log_session:
            _log(
                log_session,
                key_id=key_id,
                key_label=key_label,
                provider=provider_name,
                model=log_model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost,
                latency_ms=latency_ms,
                success=success,
                error=error,
            )

    async def events() -> AsyncIterator[str]:
        chars = 0
        logged = False
        stream_iter = provider.stream(prompt, model, max_tokens=max_tokens)
        try:
            async for token in stream_iter:
                chars += len(token)
                yield f"data: {json.dumps({'token': token}, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            # 클라이언트가 연결을 끊으면 스트림을 취소하고 이력에 남긴다.
            if not logged:
                logged = True
                write_log(
                    False,
                    (time.perf_counter() - started) * 1000,
                    "클라이언트 연결 해제로 스트리밍이 중단되었습니다.",
                )
            raise
        except Exception as exc:  # noqa: BLE001
            logged = True
            write_log(False, (time.perf_counter() - started) * 1000, str(exc))
            yield f"data: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"
            return
        finally:
            aclose = getattr(stream_iter, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception:  # noqa: BLE001 - 정리 실패는 무시
                    pass

        latency = (time.perf_counter() - started) * 1000
        usage = getattr(provider, "last_usage", None)
        pt = usage.prompt_tokens if usage else 0
        ct = usage.completion_tokens if usage else 0
        umodel = (usage.model if usage and usage.model else model)
        cost = calculate_cost(provider_name, umodel, pt, ct)
        write_log(True, latency, prompt_tokens=pt, completion_tokens=ct)
        logged = True
        yield (
            "data: "
            + json.dumps(
                {
                    "done": True,
                    "latency_ms": round(latency, 2),
                    "chars": chars,
                    "provider": provider_name,
                    "usage": {
                        "model": umodel,
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                    },
                    "cost_usd": round(cost, 8),
                },
                ensure_ascii=False,
            )
            + "\n\n"
        )

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/history")
def history(
    limit: int = Query(default=50, ge=1, le=500),
    session: Session = Depends(get_session),
) -> list[dict]:
    rows = session.exec(
        select(CallLog).order_by(CallLog.created_at.desc()).limit(limit)
    ).all()
    return [
        {
            "id": row.id,
            "key_label": row.key_label,
            "provider": row.provider,
            "model": row.model,
            "prompt_tokens": row.prompt_tokens,
            "completion_tokens": row.completion_tokens,
            "cost_usd": row.cost_usd,
            "latency_ms": row.latency_ms,
            "success": row.success,
            "error": row.error,
            "priced": find_rate(row.provider, row.model) is not None,
            "created_at": _iso_utc(row.created_at),
        }
        for row in rows
    ]
