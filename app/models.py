"""SQLAlchemy 模型：原稿、合刊（合稿单）。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Manuscript(Base):
    """原稿。

    paragraphs: [{"seq": 1, "text": "..."}]，seq 为原稿内段落编号
    footnotes:  [{"seq": 1, "text": "..."}]，seq 为原稿内脚注号
    正文/脚注文本中的引用写法：
      [#稿号-注号]  跨稿引用，如 [#2-3]
      [注号]        本稿引用，如 [4]（等价于 [#本稿号-4]）
    """

    __tablename__ = "manuscripts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(256), default="")
    paragraphs: Mapped[list] = mapped_column(JSON, default=list)
    footnotes: Mapped[list] = mapped_column(JSON, default=list)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )


class Issue(Base):
    """合稿单（一期校刊）。

    status: draft（未签发）/ issued（已签发）/ returned（已退回）
    selections: [{"manuscript_id": 1, "paragraph_seq": 2}, ...]，即排稿顺序
    排稿成功后缓存 preview（统一注号后的正文与脚注）及当时的内容指纹；
    签发时把 preview 固化为 issued_snapshot，此后原稿再改也不影响已签发稿。
    """

    __tablename__ = "issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(256), default="")
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    selections: Mapped[list] = mapped_column(JSON, default=list)

    # 最近一次成功合稿的结果与状态
    preview: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    last_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # 签发时固化的快照（签发后只读）
    issue_no: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    issued_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    issued_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )
