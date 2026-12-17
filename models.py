"""영속화 모델: 등록된 API 키와 호출 이력."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ApiKey(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    label: str = Field(index=True)
    provider: str  # openai | anthropic | gemini | custom
    base_url: Optional[str] = None
    model: Optional[str] = None  # 키와 함께 저장하는 기본 모델
    encrypted_key: str
    is_default: bool = False
    created_at: datetime = Field(default_factory=utcnow)


class ManagementKey(SQLModel, table=True):
    """OpenRouter 관리자(Management API) 키. 한 계정만 저장한다(id=1)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    label: str = "OpenRouter 관리자 키"
    encrypted_key: str
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AppSetting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow)


class CallLog(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    key_id: Optional[int] = Field(default=None, foreign_key="apikey.id", index=True)
    # 키를 삭제해도 이력이 읽히도록 라벨을 함께 보관한다.
    key_label: Optional[str] = None
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    success: bool = True
    error: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
