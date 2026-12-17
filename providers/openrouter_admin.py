"""OpenRouter Management API 클라이언트.

관리자(Management) API 키로 계정의 API 키 목록·생성·삭제와 크레딧을 조회한다.
참고: https://openrouter.ai/docs/guides/overview/auth/management-api-keys
"""

from __future__ import annotations

from typing import Any, Optional

import httpx

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class OpenRouterAdminError(Exception):
    """OpenRouter Management API 호출 실패."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:300] or f"HTTP {response.status_code}"
    error = data.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error)[:300]
    if isinstance(error, str):
        return error[:300]
    return str(data.get("message") or response.text)[:300]


class OpenRouterAdminClient:
    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE_URL) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=self._headers(),
                    params=params,
                    json=json,
                )
        except httpx.HTTPError as exc:
            raise OpenRouterAdminError(f"연결 실패: {exc}") from exc
        if response.status_code >= 400:
            message = _error_message(response)
            if response.status_code == 401:
                message = f"관리자 키 인증 실패: {message}"
            elif response.status_code == 403:
                message = f"권한 없음: {message}"
            raise OpenRouterAdminError(message, response.status_code)
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    async def verify(self) -> None:
        """관리자 키가 유효한지 키 목록 조회로 확인한다."""
        await self.list_keys(offset=0)

    async def list_keys(
        self,
        *,
        include_disabled: bool = False,
        include_expired: bool = False,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            "/keys",
            params={
                "include_disabled": str(include_disabled).lower(),
                "include_expired": str(include_expired).lower(),
                "offset": offset,
            },
        )
        items = data.get("data")
        return items if isinstance(items, list) else []

    async def create_key(
        self,
        *,
        name: str,
        limit: Optional[float] = None,
        limit_reset: Optional[str] = None,
        expires_at: Optional[str] = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name}
        if limit is not None:
            payload["limit"] = limit
        if limit_reset:
            payload["limit_reset"] = limit_reset
        if expires_at:
            payload["expires_at"] = expires_at
        return await self._request("POST", "/keys", json=payload)

    async def delete_key(self, key_hash: str) -> dict[str, Any]:
        return await self._request("DELETE", f"/keys/{key_hash}")

    async def credits(self) -> dict[str, float]:
        data = await self._request("GET", "/credits")
        info = data.get("data") if isinstance(data.get("data"), dict) else {}
        return {
            "total_credits": float(info.get("total_credits") or 0),
            "total_usage": float(info.get("total_usage") or 0),
        }
