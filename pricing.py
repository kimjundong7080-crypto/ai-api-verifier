"""제공자·모델별 단가(1M 토큰당 USD)와 비용 계산."""

from __future__ import annotations

from typing import Optional

PROVIDER_LABELS: dict[str, str] = {
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "routerplus": "RouterPlus",
    "anthropic": "Anthropic",
    "gemini": "Gemini",
    "custom": "OpenAI 호환 (커스텀)",
    "nvidia": "NVIDIA (NIM)",
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "routerplus": "https://api.routerplus.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "custom": "",
    "nvidia": "https://integrate.api.nvidia.com/v1",
}

# 1M 토큰당 USD. 단가는 자주 바뀌므로 각 제공자 가격 페이지에서 주기적으로 확인할 것.
PRICING: dict[str, dict[str, dict[str, float]]] = {
    "openai": {
        "gpt-4o-mini": {"in": 0.15, "out": 0.60},
        "gpt-4o": {"in": 2.50, "out": 10.00},
        "gpt-4.1": {"in": 2.00, "out": 8.00},
        "gpt-4.1-mini": {"in": 0.40, "out": 1.60},
        "gpt-4.1-nano": {"in": 0.10, "out": 0.40},
        "o4-mini": {"in": 1.10, "out": 4.40},
    },
    "anthropic": {
        "claude-sonnet-4-20250514": {"in": 3.00, "out": 15.00},
        "claude-opus-4-20250514": {"in": 15.00, "out": 75.00},
        "claude-3-5-haiku-20241022": {"in": 0.80, "out": 4.00},
    },
    "gemini": {
        "gemini-2.5-flash": {"in": 0.30, "out": 2.50},
        "gemini-2.5-pro": {"in": 1.25, "out": 10.00},
        "gemini-2.0-flash": {"in": 0.10, "out": 0.40},
    },
}

# 모델별 최대 출력 토큰(정적 보조표). 제공자 API가 알려주지 않을 때만 쓴다.
MAX_OUTPUT_TOKENS: dict[str, int] = {
    "gpt-4o": 16384,
    "gpt-4o-mini": 16384,
    "gpt-4.1": 32768,
    "gpt-4.1-mini": 32768,
    "gpt-4.1-nano": 32768,
    "o4-mini": 100000,
    "claude-sonnet-4-20250514": 64000,
    "claude-opus-4-20250514": 32000,
    "claude-3-5-haiku-20241022": 8192,
    "gemini-2.5-flash": 65536,
    "gemini-2.5-pro": 65536,
    "gemini-2.0-flash": 8192,
    "deepseek-chat": 8192,
    "deepseek-v4.1-flash": 8192,
    "llama-3.3-70b-instruct": 8192,
}


MODEL_CATALOG: dict[str, list[str]] = {
    provider: list(models.keys()) for provider, models in PRICING.items()
}
MODEL_CATALOG["custom"] = []
MODEL_CATALOG["nvidia"] = []
# OpenRouter 무료 모델 (2026-12-17 openrouter.ai/api/v1/models 무료 단가 + models?variant=free 기준)
OPENROUTER_FREE_MODELS: list[str] = [
    "google/gemma-4-26b-a4b-it:free",
    "google/gemma-4-31b-it:free",
    "google/lyria-3-clip-preview",
    "google/lyria-3-pro-preview",
    "google/lyria-4",
    "langchain/raven-1:free",
    "liquid/lfm-3-1.7b:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3.5-decision-8b:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "openrouter/free",
    "recursive/flint-v1.1:free",
    "scaledown/toolcall-fast:free",
    "scaledown/toolcall:free",
    "z-ai/glm-5.3:free",
    "~recursive/flint-latest:free",
    "~z-ai/glm-latest:free",
]

# 무료(단가 0)지만 :free 접미사가 없는 OpenRouter 모델
_OPENROUTER_ZERO_PRICE_MODELS = {
    "google/lyria-4",
    "google/lyria-3-clip-preview",
    "google/lyria-3-pro-preview",
}

# OpenRouter 모델명은 "제공자/모델" 형식이다. 단가 테이블과 맞는 이름을 우선 넣는다.
MODEL_CATALOG["openrouter"] = [
    # 유료 추천
    "openai/gpt-4o-mini",
    "openai/gpt-4.1-mini",
    "openai/gpt-4o",
    "anthropic/claude-3-5-haiku-20241022",
    "anthropic/claude-sonnet-4-20250514",
    "google/gemini-2.5-flash",
    "google/gemini-2.0-flash",
    "deepseek/deepseek-chat",
    "meta-llama/llama-3.3-70b-instruct",
    # 무료 모델 전체
    *OPENROUTER_FREE_MODELS,
]

# RouterPlus 게이트웨이 모델 (https://app.routerplus.com/api/models.json 의 텍스트 모델 중 주요 모델)
MODEL_CATALOG["routerplus"] = [
    "gpt-4o-mini",
    "gpt-4o",
    "gpt-4.1-mini",
    "gpt-5.6-luna",
    "claude-sonnet-5",
    "claude-haiku-4-5",
    "google/gemini-2.5-flash",
    "google/gemini-3.7-flash",
    "deepseek/deepseek-v4.1-flash",
    "x-ai/grok-4.6",
    "qwen/qwen3.8-max",
    "moonshotai/kimi-k3",
    "z-ai/glm-5.3",
]


def _match(table: dict[str, dict[str, float]], model: str) -> Optional[dict[str, float]]:
    short = model.rsplit("/", 1)[-1]
    candidates = (model, short) if short != model else (model,)
    # 1) 정확 일치 우선 (gpt-4.1-mini, openai/gpt-4.1-mini 등)
    for candidate in candidates:
        if candidate in table:
            return table[candidate]
    # 2) 날짜 접미사 대응 prefix 매칭은 가장 긴 이름을 고른다
    #    (gpt-4.1-mini-2025-04-14 → gpt-4.1-mini, gpt-4o-2024-08-06 → gpt-4o)
    for candidate in candidates:
        matches = [
            (name, rate) for name, rate in table.items() if candidate.startswith(name)
        ]
        if matches:
            return max(matches, key=lambda item: len(item[0]))[1]
    return None


def find_rate(provider: str, model: str) -> Optional[dict[str, float]]:
    if provider == "nvidia":
        return {"in": 0.0, "out": 0.0}
    if provider == "openrouter" and (
        model.endswith(":free")
        or model in _OPENROUTER_ZERO_PRICE_MODELS
        or model == "openrouter/free"
    ):
        return {"in": 0.0, "out": 0.0}
    if provider in PRICING:
        rate = _match(PRICING[provider], model)
        if rate:
            return rate
    if provider in ("custom", "openrouter", "routerplus", "nvidia"):
        # OpenRouter 등 "openai/gpt-4o" 처럼 접두사가 붙은 모델도 단가를 찾아준다.
        for table in PRICING.values():
            rate = _match(table, model)
            if rate:
                return rate
    return None


def find_max_output_tokens(provider: str, model: str) -> Optional[int]:
    """정적 표에서 모델의 최대 출력 토큰을 찾는다. 없으면 None."""
    short = model.rsplit("/", 1)[-1]
    candidates = (model, short) if short != model else (model,)
    for candidate in candidates:
        if candidate in MAX_OUTPUT_TOKENS:
            return MAX_OUTPUT_TOKENS[candidate]
    for candidate in candidates:
        matches = [
            (name, limit)
            for name, limit in MAX_OUTPUT_TOKENS.items()
            if candidate.startswith(name)
        ]
        if matches:
            return max(matches, key=lambda item: len(item[0]))[1]
    return None


def calculate_cost(
    provider: str, model: str, prompt_tokens: int, completion_tokens: int
) -> float:
    rate = find_rate(provider, model)
    if not rate:
        return 0.0
    return (prompt_tokens / 1_000_000) * rate["in"] + (
        completion_tokens / 1_000_000
    ) * rate["out"]
