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

import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from sqlmodel import Session, SQLModel, select

from crypto import KeyDecryptionError, decrypt_key, encrypt_key, mask_key
from database import engine, get_session
from models import ApiKey, CallLog
from pricing import (
    DEFAULT_BASE_URLS,
    MODEL_CATALOG,
    PROVIDER_LABELS,
    calculate_cost,
    find_rate,
)
from providers import BaseProvider, ProviderError, create_provider

STATIC_DIR = Path(__file__).with_name("static")
ProviderName = Literal["openai", "anthropic", "gemini", "custom"]


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    SQLModel.metadata.create_all(engine)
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
        if self.provider == "custom" and not self.base_url:
            raise ValueError("custom 제공자는 base_url 이 필요합니다.")
        return self


class ApiKeyUpdate(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=100)
    base_url: Optional[str] = None
    is_default: Optional[bool] = None


class TestRequest(BaseModel):
    key_id: int
    prompt: str = Field(min_length=1, max_length=20000)
    model: str = Field(min_length=1, max_length=200)
    max_tokens: int = Field(default=512, ge=16, le=8192)


# --------------------------------------------------------------------------
# 헬퍼
# --------------------------------------------------------------------------
def _masked_key(row: ApiKey) -> str:
    try:
        return mask_key(decrypt_key(row.encrypted_key))
    except KeyDecryptionError:
        return "복호화 실패"


def _key_out(row: ApiKey) -> dict:
    return {
        "id": row.id,
        "label": row.label,
        "provider": row.provider,
        "provider_label": PROVIDER_LABELS.get(row.provider, row.provider),
        "base_url": row.base_url,
        "is_default": row.is_default,
        "masked_key": _masked_key(row),
        "created_at": row.created_at.isoformat(),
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
    return create_provider(record.provider, raw_key, record.base_url)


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


# --------------------------------------------------------------------------
# 키 관리 CRUD
# --------------------------------------------------------------------------
@app.get("/keys")
def list_keys(session: Session = Depends(get_session)) -> list[dict]:
    rows = session.exec(select(ApiKey).order_by(ApiKey.created_at.asc())).all()
    return [_key_out(row) for row in rows]


@app.post("/keys", status_code=201)
def create_key(body: ApiKeyCreate, session: Session = Depends(get_session)) -> dict:
    record = ApiKey(
        label=body.label,
        provider=body.provider,
        base_url=body.base_url,
        encrypted_key=encrypt_key(body.api_key),
        is_default=body.is_default,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    if record.is_default:
        _clear_other_defaults(session, record.id)
        session.commit()
    out = _key_out(record)
    out["masked_key"] = mask_key(body.api_key)
    return out


@app.patch("/keys/{key_id}")
def update_key(
    key_id: int, body: ApiKeyUpdate, session: Session = Depends(get_session)
) -> dict:
    record = _get_key(session, key_id)
    if body.label is not None:
        record.label = body.label.strip() or record.label
    if body.base_url is not None:
        base_url = body.base_url.strip().rstrip("/")
        if base_url and not base_url.startswith(("http://", "https://")):
            raise HTTPException(
                status_code=422, detail="base_url 은 http(s):// 로 시작해야 합니다."
            )
        record.base_url = base_url or None
    if body.is_default is not None:
        record.is_default = body.is_default
    session.add(record)
    session.commit()
    session.refresh(record)
    if record.is_default:
        _clear_other_defaults(session, record.id)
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


@app.post("/test")
async def test_call(
    body: TestRequest, session: Session = Depends(get_session)
) -> dict:
    record = _get_key(session, body.key_id)
    provider = _provider_for(record)
    started = time.perf_counter()

    try:
        result = await provider.call(body.prompt, body.model, max_tokens=body.max_tokens)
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
        latency_ms=result.latency_ms,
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
        "latency_ms": round(result.latency_ms, 2),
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
    started = time.perf_counter()

    async def events() -> AsyncIterator[str]:
        chars = 0
        try:
            async for token in provider.stream(
                body.prompt, body.model, max_tokens=body.max_tokens
            ):
                chars += len(token)
                yield f"data: {json.dumps({'token': token}, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            latency = (time.perf_counter() - started) * 1000
            with Session(engine) as log_session:
                _log(
                    log_session,
                    key_id=key_id,
                    key_label=key_label,
                    provider=provider_name,
                    model=body.model,
                    latency_ms=latency,
                    success=False,
                    error=str(exc),
                )
            yield f"data: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"
            return

        latency = (time.perf_counter() - started) * 1000
        with Session(engine) as log_session:
            _log(
                log_session,
                key_id=key_id,
                key_label=key_label,
                provider=provider_name,
                model=body.model,
                latency_ms=latency,
            )
        yield (
            "data: "
            + json.dumps(
                {
                    "done": True,
                    "latency_ms": round(latency, 2),
                    "chars": chars,
                    "provider": provider_name,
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
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]
