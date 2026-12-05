"""SQLite 引擎、会话与建表。"""
from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# 容器里默认 /data/kanhe.db；本地直接跑默认 ./.data/kanhe.db
DB_PATH = os.environ.get("KANHE_DB_PATH", "./.data/kanhe.db")
DB_URL = os.environ.get("KANHE_DB_URL", f"sqlite:///{DB_PATH}")

# check_same_thread=False 才能配合 FastAPI 的线程池；SQLite 写入用短事务串行即可
engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    if DB_URL.startswith("sqlite"):
        os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    # 触发模型注册
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
