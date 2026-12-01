"""Google Gemini (Generative Language API) 제공자."""

from __future__ import annotations

import json
import time
from typing import Any, AsyncIterator, Optional, Tuple

import httpx

from .base import BaseProvider, CallResult, ProviderError, Usage

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider(BaseProvider):
    name = "gemini"

    def __init__(self, api_key: str, base_url: Optional[str] = None) -> None:
        super().__init__(api_key, base_url)
        self._root = (self.base_url or DEFAULT_BASE_URL).rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    @staticmethod
    def _model_path(model: str) -> str:
        name = model.strip()
        return name[len("models/"):] if name.startswith("models/") else name

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        try:
            data = response.json()
        except ValueError:
            return response.text[:300]
        error = data.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error)[:300]
        return str(data.get("message") or response.text)[:300]

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        texts: list[str] = []
        for candidate in data.get("candidates") or []:
            for part in (candidate.get("content") or {}).get("parts") or []:
                if part.get("text"):
                    texts.append(part["text"])
        return "".join(texts)

    async def validate(self) -> Tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.get(
                    f"{self._root}/models",
                    headers=self._headers(),
                    params={"pageSize": 20},
                )
        except httpx.HTTPError as exc:
            return False, f"연결 실패: {exc}"
        if response.status_code in (401, 403):
            return False, f"인증 실패 ({response.status_code})"
        if response.status_code >= 400:
            return False, f"HTTP {response.status_code}: {self._error_detail(response)}"
        try:
            names = [
                item.get("name", "").replace("models/", "")
                for item in response.json().get("models", [])
            ]
        except ValueError:
            names = []
        sample = ", ".join(names[:3])
        return True, "키 유효" + (f" · 모델 예시: {sample}" if sample else "")

    async def call(self, prompt: str, model: str, max_tokens: int = 512) -> CallResult:
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    f"{self._root}/models/{self._model_path(model)}:generateContent",
                    headers=self._headers(),
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise ProviderError(f"연결 실패: {exc}") from exc

        if response.status_code >= 400:
            raise ProviderError(
                f"HTTP {response.status_code}: {self._error_detail(response)}",
                response.status_code,
            )
        try:
            data = response.json()
            usage = data.get("usageMetadata") or {}
            text = self._extract_text(data)
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError(f"응답 해석 실패: {exc}") from exc

        return CallResult(
            text=text,
            usage=Usage(
                prompt_tokens=int(usage.get("promptTokenCount") or 0),
                completion_tokens=int(usage.get("candidatesTokenCount") or 0),
                model=model,
            ),
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    async def stream(
        self, prompt: str, model: str, max_tokens: int = 512
    ) -> AsyncIterator[str]:
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream(
                "POST",
                f"{self._root}/models/{self._model_path(model)}:streamGenerateContent",
                headers=self._headers(),
                params={"alt": "sse"},
                json=payload,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")
                    raise ProviderError(
                        f"HTTP {response.status_code}: {body[:300]}",
                        response.status_code,
                    )
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if not chunk:
                        continue
                    try:
                        obj = json.loads(chunk)
                    except ValueError:
                        continue
                    text = self._extract_text(obj)
                    if text:
                        yield text
