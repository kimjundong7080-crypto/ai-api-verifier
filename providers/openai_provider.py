"""OpenAI 및 OpenAI 호환(OpenRouter·vLLM·Ollama 등) 제공자."""

from __future__ import annotations

import json
import time
from typing import AsyncIterator, Optional, Tuple

import httpx

from .base import BaseProvider, CallResult, ProviderError, Usage

DEFAULT_BASE_URL = "https://api.openai.com/v1"


class OpenAIProvider(BaseProvider):
    name = "openai"

    def __init__(self, api_key: str, base_url: Optional[str] = None) -> None:
        super().__init__(api_key, base_url)
        self._root = (self.base_url or DEFAULT_BASE_URL).rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        try:
            data = response.json()
        except ValueError:
            return response.text[:300]
        error = data.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or error)
            raw = (error.get("metadata") or {}).get("raw")
            if isinstance(raw, str) and raw.strip() and raw.strip() != message:
                message = f"{message} ({raw.strip()})"
            return message[:300]
        if isinstance(error, str):
            return error[:300]
        return str(data.get("message") or response.text)[:300]

    async def validate(self) -> Tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.get(
                    f"{self._root}/models", headers=self._headers()
                )
        except httpx.HTTPError as exc:
            return False, f"연결 실패: {exc}"
        if response.status_code == 401:
            return False, "인증 실패 (401)"
        if response.status_code >= 400:
            return False, f"HTTP {response.status_code}: {self._error_detail(response)}"
        try:
            ids = [item.get("id", "") for item in response.json().get("data", [])]
        except ValueError:
            ids = []
        sample = ", ".join(ids[:3])
        return True, "키 유효" + (f" · 모델 예시: {sample}" if sample else "")

    async def call(self, prompt: str, model: str, max_tokens: int = 512) -> CallResult:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
        }
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    f"{self._root}/chat/completions",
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
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
            usage = data.get("usage") or {}
        except (ValueError, KeyError, IndexError) as exc:
            raise ProviderError(f"응답 해석 실패: {exc}") from exc

        return CallResult(
            text=text,
            usage=Usage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                model=data.get("model") or model,
            ),
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    async def stream(
        self, prompt: str, model: str, max_tokens: int = 512
    ) -> AsyncIterator[str]:
        base_payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "stream": True,
        }
        self.last_usage = None
        variants = [
            {**base_payload, "stream_options": {"include_usage": True}},
            base_payload,
        ]
        last_error = None
        streamed = False
        for variant in variants:
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream(
                    "POST",
                    f"{self._root}/chat/completions",
                    headers=self._headers(),
                    json=variant,
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        detail = self._error_detail(response)
                        # 일부 릴레이는 stream_options를 거부한다. 두 번째 시도로 폴백한다.
                        if variant is variants[0] and response.status_code == 400:
                            last_error = detail
                            continue
                        raise ProviderError(
                            f"HTTP {response.status_code}: {detail}",
                            response.status_code,
                        )
                    include_usage = "stream_options" in variant
                    streamed = True
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if not chunk or chunk == "[DONE]":
                            if chunk == "[DONE]":
                                break
                            continue
                        try:
                            obj = json.loads(chunk)
                        except ValueError:
                            continue
                        usage = obj.get("usage")
                        if isinstance(usage, dict):
                            self.last_usage = Usage(
                                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                                completion_tokens=int(usage.get("completion_tokens") or 0),
                                model=obj.get("model") or model,
                            )
                        for choice in obj.get("choices") or []:
                            delta = (choice.get("delta") or {}).get("content")
                            if delta:
                                yield delta
                    return
        if not streamed:
            raise ProviderError(
                f"HTTP 400: {last_error or '스트리밍 실패'}", 400
            )
