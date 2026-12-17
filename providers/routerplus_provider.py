"""RouterPlus 게이트웨이 제공자 (OpenAI 호환).

- Base URL: https://api.routerplus.com/v1 (POST /v1/chat/completions)
- API 키: 환경변수 ROUTERPLUS_API_KEY 에서 읽는다. 저장소나 로그에 남기지 않는다.
- 문서: https://app.routerplus.com/docs/agent-integration
- 크레딧: 테스트 전에 https://app.routerplus.com/console/billing 에서 최소 $25 를 직접 충전한다.
  429 insufficient_quota 는 재시도하지 않고 충전 안내로 처리한다.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import httpx

from .base import ProviderError
from .openai_provider import OpenAIProvider

ROUTERPLUS_BASE_URL = "https://api.routerplus.com/v1"
ROUTERPLUS_API_KEY_ENV = "ROUTERPLUS_API_KEY"
ROUTERPLUS_BILLING_URL = "https://app.routerplus.com/console/billing"
ROUTERPLUS_MIN_CREDIT_USD = 25

CREDIT_NOTICE = (
    f"RouterPlus 를 테스트하기 전에 {ROUTERPLUS_BILLING_URL} 에서 "
    f"최소 ${ROUTERPLUS_MIN_CREDIT_USD} 를 직접 충전하세요. "
    "RouterPlus 가 첫 $100 까지 같은 금액을 지원합니다."
)

INSUFFICIENT_QUOTA_MESSAGE = (
    "RouterPlus 크레딧이 부족합니다(insufficient_quota). 다시 시도해도 해결되지 않습니다. "
    f"{ROUTERPLUS_BILLING_URL} 에서 최소 ${ROUTERPLUS_MIN_CREDIT_USD} 를 충전하거나 지출 한도를 올리세요."
)


def routerplus_api_key() -> Optional[str]:
    """환경변수 ROUTERPLUS_API_KEY 를 읽는다. 비어 있으면 None 을 돌려준다."""
    value = os.environ.get(ROUTERPLUS_API_KEY_ENV, "").strip()
    return value or None


def _error_type(response: httpx.Response, data: Any) -> Optional[str]:
    header = response.headers.get("x-tm-error-code")
    if header:
        return header
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        metadata = error.get("metadata")
        if isinstance(metadata, dict) and metadata.get("error_type"):
            return str(metadata["error_type"])
        if error.get("error_type"):
            return str(error["error_type"])
    return None


class RouterPlusProvider(OpenAIProvider):
    """RouterPlus 게이트웨이 클라이언트. OpenAI 호환 표면을 사용한다."""

    name = "routerplus"

    def __init__(self, api_key: str, base_url: Optional[str] = None) -> None:
        super().__init__(api_key, base_url or ROUTERPLUS_BASE_URL)

    @classmethod
    def from_env(cls) -> "RouterPlusProvider":
        api_key = routerplus_api_key()
        if api_key is None:
            raise ProviderError(f"{ROUTERPLUS_API_KEY_ENV} 환경변수가 설정되지 않았습니다.")
        return cls(api_key)

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        request_id = response.headers.get("x-request-id")
        try:
            data: Any = response.json()
        except ValueError:
            data = None
        if response.status_code == 429 and _error_type(response, data) == "insufficient_quota":
            message = INSUFFICIENT_QUOTA_MESSAGE
            if request_id:
                message += f" (x-request-id: {request_id})"
            return message
        detail = OpenAIProvider._error_detail(response)
        if request_id:
            detail += f" (x-request-id: {request_id})"
        return detail