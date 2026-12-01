"""제공자 공통 인터페이스."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator, Optional, Tuple


class ProviderError(Exception):
    """제공자 API 호출 실패(인증·쿼터·네트워크 등)."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class Usage:
    prompt_tokens: int
    completion_tokens: int
    model: str


@dataclass
class CallResult:
    text: str
    usage: Usage
    latency_ms: float


class BaseProvider(ABC):
    name = "base"

    def __init__(self, api_key: str, base_url: Optional[str] = None) -> None:
        self.api_key = api_key
        self.base_url = (base_url or "").strip() or None

    @abstractmethod
    async def validate(self) -> Tuple[bool, str]:
        """키 유효성과 모델 접근 권한을 검증한다."""

    @abstractmethod
    async def call(self, prompt: str, model: str, max_tokens: int = 512) -> CallResult:
        """비스트리밍 호출."""

    async def stream(
        self, prompt: str, model: str, max_tokens: int = 512
    ) -> AsyncIterator[str]:
        """토큰 단위 스트리밍(SSE). 하위 클래스에서 구현한다."""
        raise NotImplementedError
        yield ""  # pragma: no cover - 제너레이터 타입 유지용
