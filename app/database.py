"""SQLite 引擎、会话与建表。"""
from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# 容器里默认 /data/kanhe.db；本地直接跑默认 ./.data/kanhe.db
DB_PATH = os.environ.get("KANHE_DB_PATH", "./.data/kanhe.db")
DB_URL = os.environ.get("KANHE_DB_URL", f"sqlite:///{DB_PATH}")

# check_same_thread=False 才能配合 FastAPI 的线程池；SQLite 写入用短事务串行即可
engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {},
)


if DB_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        # 并发核准/写入时等锁最多 30s，避免偶发 database is locked；
        # WAL 让读写不互相阻塞（报支唯一约束仍是最终一致性防线）。
        # pragma 只是性能/并发增强，任何环境下失败都不应阻断建连。
        try:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA busy_timeout=30000")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
        except Exception:  # noqa: BLE001
            pass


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
