"""SQLAlchemy 模型：原稿、合刊（合稿单）。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Integer, String, Text, UniqueConstraint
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


class RoyaltyOrder(Base):
    """稿酬待付单（一批已签发刊号 → 按签发正文的稿号/段号核算）。

    流程：编辑选刊号并填每段整数分单价 → 开单（status=pending，只核算不记账）
    → 出纳凭单号整批核准（status=approved，逐段写入 RoyaltyPayment 台账）。
    核准时刻若有段落已被其他单核准，整单退回（status=rejected）并把冲突段与
    原单号存入 conflicts；重开新单时这些段会出现在 already_paid 中被扣除。

    lines：开单时固化的应付段明细（归属刊号、单价、金额、跨刊出现刊号）；
    already_paid：开单时本批中已报支的段及原单号（只列示、不计费）；
    receipt：核准回执快照，重复核准/按单号查询时原样返回“当时的明细”。
    """

    __tablename__ = "royalty_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    # 客户端重传去重键（可选）：同一 key 的开单请求返回原单
    idempotency_key: Mapped[str | None] = mapped_column(
        String(128), unique=True, nullable=True
    )
    # pending（待付）/ approved（已核准=已报支）/ rejected（冲突整单退回，终态）
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)

    issue_nos: Mapped[list] = mapped_column(JSON, default=list)
    lines: Mapped[list] = mapped_column(JSON, default=list)
    already_paid: Mapped[list] = mapped_column(JSON, default=list)
    conflicts: Mapped[list] = mapped_column(JSON, default=list)
    total_fen: Mapped[int] = mapped_column(Integer, default=0)
    receipt: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RoyaltyPayment(Base):
    """稿酬报支台账：每个（稿号, 段号）最多一条。

    唯一约束是“同一段原稿登了几期，稿酬只报支一次”的最终防线，
    并发核准下也不会出现同段两条报支记录。
    """

    __tablename__ = "royalty_payments"
    __table_args__ = (
        UniqueConstraint(
            "manuscript_id", "paragraph_seq", name="uq_royalty_payment_segment"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_no: Mapped[str] = mapped_column(String(32), index=True)
    manuscript_id: Mapped[int] = mapped_column(Integer, index=True)
    paragraph_seq: Mapped[int] = mapped_column(Integer)
    # 该段在本批中归属的最早签发刊号
    attributed_issue_no: Mapped[str] = mapped_column(String(64))
    unit_price_fen: Mapped[int] = mapped_column(Integer)
    amount_fen: Mapped[int] = mapped_column(Integer)
    approved_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
