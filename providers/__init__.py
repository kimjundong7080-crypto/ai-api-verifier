"""제공자 레지스트리."""

from __future__ import annotations

from typing import Optional

from .anthropic_provider import AnthropicProvider
from .base import BaseProvider, CallResult, ProviderError, Usage
from .gemini_provider import GeminiProvider
from .openai_provider import OpenAIProvider

PROVIDER_CLASSES: dict[str, type[BaseProvider]] = {
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
    "gemini": GeminiProvider,
    "custom": OpenAIProvider,  # 커스텀은 OpenAI 호환으로 처리
}

__all__ = [
    "BaseProvider",
    "CallResult",
    "ProviderError",
    "Usage",
    "PROVIDER_CLASSES",
    "create_provider",
]


def create_provider(
    provider: str, api_key: str, base_url: Optional[str] = None
) -> BaseProvider:
    cls = PROVIDER_CLASSES.get(provider)
    if cls is None:
        raise ProviderError(f"지원하지 않는 제공자: {provider}")
    return cls(api_key, base_url)
