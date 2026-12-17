"""데이터베이스 엔진 및 FastAPI 세션 의존성.

DATABASE_URL 이 있으면 그 DB(예: Vercel Neon Postgres)를 쓰고,
없으면 로컬 SQLite(verifier.db)를 쓴다.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

from sqlalchemy.pool import NullPool
from sqlmodel import Session, create_engine

DB_PATH = Path(__file__).with_name("verifier.db")


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{DB_PATH.as_posix()}"
    # Vercel/Neon 은 postgresql:// 형식을 주므로 psycopg 드라이버를 명시한다.
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


_URL = _database_url()

if _URL.startswith("sqlite"):
    engine = create_engine(_URL, connect_args={"check_same_thread": False})
else:
    # 서버리스에서는 인스턴스마다 연결을 오래 붙잡지 않도록 풀을 쓰지 않는다.
    engine = create_engine(_URL, poolclass=NullPool, pool_pre_ping=True)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
