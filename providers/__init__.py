"""제공자 레지스트리."""

from __future__ import annotations

from typing import Optional

from .anthropic_provider import AnthropicProvider
from .base import BaseProvider, CallResult, ProviderError, Usage
from .gemini_provider import GeminiProvider
from .openai_provider import OpenAIProvider
from .routerplus_provider import ROUTERPLUS_BASE_URL, RouterPlusProvider

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"

PROVIDER_CLASSES: dict[str, type[BaseProvider]] = {
    "openai": OpenAIProvider,
    "openrouter": OpenAIProvider,  # OpenRouter는 OpenAI 호환
    "routerplus": RouterPlusProvider,  # RouterPlus 게이트웨이
    "anthropic": AnthropicProvider,
    "gemini": GeminiProvider,
    "custom": OpenAIProvider,  # 커스텀은 OpenAI 호환으로 처리
    "nvidia": OpenAIProvider,  # NVIDIA NIM (OpenAI 호환)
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
    if provider == "openrouter" and not base_url:
        base_url = OPENROUTER_BASE_URL
    if provider == "routerplus" and not base_url:
        base_url = ROUTERPLUS_BASE_URL
    if provider == "nvidia" and not base_url:
        base_url = NVIDIA_BASE_URL
    return cls(api_key, base_url)
