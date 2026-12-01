"""API 키 양방향 암호화(Fernet) 및 마스킹.

실제 LLM 호출 시 키를 복호화해야 하므로 해시가 아닌 Fernet 대칭키를 쓴다.
마스터 키는 환경변수 SECRET_KEY 에서 HKDF 로 유도한다.
SECRET_KEY 가 없으면 로컬 `.secret_key` 파일을 1회 생성해 재사용한다(개발 편의).
"""

from __future__ import annotations

import base64
import os
import secrets
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_KEY_FILE = Path(__file__).with_name(".secret_key")

__all__ = ["encrypt_key", "decrypt_key", "mask_key", "KeyDecryptionError"]


class KeyDecryptionError(Exception):
    """SECRET_KEY 변경 등으로 저장된 키를 복호화할 수 없을 때."""


def _master_secret() -> bytes:
    secret = os.environ.get("SECRET_KEY", "").strip()
    if secret:
        return secret.encode("utf-8")
    if _KEY_FILE.exists():
        return _KEY_FILE.read_text(encoding="utf-8").strip().encode("utf-8")
    generated = secrets.token_hex(32)
    _KEY_FILE.write_text(generated, encoding="utf-8")
    try:
        _KEY_FILE.chmod(0o600)
    except OSError:
        pass
    return generated.encode("utf-8")


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"ai-verifier",
        info=b"api-key",
    )
    return Fernet(base64.urlsafe_b64encode(hkdf.derive(_master_secret())))


def encrypt_key(raw: str) -> str:
    return _fernet().encrypt(raw.encode("utf-8")).decode("utf-8")


def decrypt_key(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise KeyDecryptionError(
            "저장된 키를 복호화하지 못했습니다. SECRET_KEY 가 바뀌지 않았는지 확인하세요."
        ) from exc


def mask_key(raw: str) -> str:
    """응답용 마스킹: sk-proj-...abcd 형태."""
    if not raw:
        return "***"
    if len(raw) <= 12:
        return "***"
    return f"{raw[:7]}...{raw[-4:]}"
