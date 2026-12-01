"""제공자·모델별 단가(1M 토큰당 USD)와 비용 계산."""

from __future__ import annotations

from typing import Optional

PROVIDER_LABELS: dict[str, str] = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Gemini",
    "custom": "OpenAI 호환 (커스텀)",
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "custom": "",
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

MODEL_CATALOG: dict[str, list[str]] = {
    provider: list(models.keys()) for provider, models in PRICING.items()
}
MODEL_CATALOG["custom"] = []


def _match(table: dict[str, dict[str, float]], model: str) -> Optional[dict[str, float]]:
    if model in table:
        return table[model]
    # 날짜 접미사/제공자 접두사 제거 후 prefix 매칭 (gpt-4o-2024-08-06 → gpt-4o)
    short = model.rsplit("/", 1)[-1]
    for candidate in (model, short):
        for name, rate in table.items():
            if candidate.startswith(name):
                return rate
    return None


def find_rate(provider: str, model: str) -> Optional[dict[str, float]]:
    if provider in PRICING:
        rate = _match(PRICING[provider], model)
        if rate:
            return rate
    if provider == "custom":
        # OpenRouter 등 "openai/gpt-4o" 처럼 접두사가 붙은 모델도 단가를 찾아준다.
        for table in PRICING.values():
            rate = _match(table, model)
            if rate:
                return rate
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
