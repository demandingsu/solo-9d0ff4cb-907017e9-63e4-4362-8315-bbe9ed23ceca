"""Pydantic 请求/响应模型。"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


# ---------- 原稿 ----------
class ParagraphIn(BaseModel):
    seq: int = Field(gt=0, description="原稿内段落编号，从 1 起")
    text: str = Field(min_length=1)


class FootnoteIn(BaseModel):
    seq: int = Field(gt=0, description="原稿内脚注号，从 1 起")
    text: str = Field(min_length=1)


class ManuscriptIn(BaseModel):
    id: int | None = Field(default=None, gt=0, description="新建留空；更新时给出稿号")
    title: str = ""
    paragraphs: list[ParagraphIn] = Field(default_factory=list)
    footnotes: list[FootnoteIn] = Field(default_factory=list)

    @field_validator("paragraphs", "footnotes")
    @classmethod
    def _unique_seq(cls, v: list[ParagraphIn | FootnoteIn]) -> list:
        seqs = [item.seq for item in v]
        if len(seqs) != len(set(seqs)):
            raise ValueError("同一原稿内段落/脚注编号不得重复")
        return v


class ManuscriptOut(BaseModel):
    id: int
    title: str
    paragraphs: list[dict]
    footnotes: list[dict]
    revision: int
    created_at: datetime
    updated_at: datetime


# ---------- 合稿单 ----------
class SelectionIn(BaseModel):
    manuscript_id: int = Field(gt=0)
    paragraph_seq: int = Field(gt=0)


class IssueIn(BaseModel):
    title: str = ""
    selections: list[SelectionIn] = Field(min_length=1)


class IssuePatch(BaseModel):
    title: str | None = None
    selections: list[SelectionIn] | None = Field(default=None, min_length=1)


class IssueOut(BaseModel):
    id: int
    title: str
    status: str
    selections: list[dict]
    preview: dict | None
    last_error: dict | None
    stale: bool
    stale_reasons: list[str]
    issue_no: str | None
    issued_snapshot: dict | None
    issued_at: datetime | None
    created_at: datetime
    updated_at: datetime


class IssueBrief(BaseModel):
    id: int
    title: str
    status: str
    issue_no: str | None
    updated_at: datetime


# ---------- 稿酬 ----------
class RoyaltyBatchIn(BaseModel):
    """选一批已签发刊号做稿酬核算。"""

    issue_nos: list[str] = Field(min_length=1, description="刊号列表，如 「KH-2026-01」「KH-2026-02」")

    @field_validator("issue_nos")
    @classmethod
    def _clean_nos(cls, v: list[str]) -> list[str]:
        cleaned = [n.strip() for n in v if isinstance(n, str) and n.strip()]
        if not cleaned:
            raise ValueError("issue_nos 至少需要一个有效刊号")
        # 去重并保持提交顺序（同一刊号重复选择不产生额外段）
        return list(dict.fromkeys(cleaned))


class RoyaltyPriceIn(BaseModel):
    """单段单价：按签发正文里的稿号 + 段号定位，金额单位为整数分。"""

    manuscript_id: int = Field(gt=0, description="稿号（原稿 id），取自签发正文")
    paragraph_seq: int = Field(gt=0, description="段号（原稿段落 seq），取自签发正文")
    unit_price_fen: int = Field(ge=0, description="每段单价，整数分（如 500 = 5.00 元）")


class RoyaltyOrderCreate(BaseModel):
    """开待付单：一批已签发刊号 + 每段单价。

    服务端按签发快照重新核算段集合，客户端提交的段只用于携带单价；
    prices 必须恰好覆盖本次待付（未报支）的各段。
    """

    issue_nos: list[str] = Field(min_length=1)
    prices: list[RoyaltyPriceIn] = Field(default_factory=list)
    idempotency_key: str | None = Field(
        default=None, max_length=128, description="可选重传去重键；同 key 重复开单返回原单"
    )

    @field_validator("issue_nos")
    @classmethod
    def _clean_nos(cls, v: list[str]) -> list[str]:
        cleaned = [n.strip() for n in v if isinstance(n, str) and n.strip()]
        if not cleaned:
            raise ValueError("issue_nos 至少需要一个有效刊号")
        return list(dict.fromkeys(cleaned))

    @field_validator("prices")
    @classmethod
    def _unique_segment_price(cls, v: list[RoyaltyPriceIn]) -> list[RoyaltyPriceIn]:
        keys = [(p.manuscript_id, p.paragraph_seq) for p in v]
        if len(keys) != len(set(keys)):
            raise ValueError("prices 中同一（稿号,段号）的单价不得重复")
        return v


class RoyaltySegmentOut(BaseModel):
    """核算出的一个去重段（脚注不在正文，不计稿酬）。"""

    manuscript_id: int
    paragraph_seq: int
    attributed_issue_no: str = Field(description="归属刊号：本批中最早签发、且正文含该段的一期")
    contained_in: list[str] = Field(description="本批中正文含该段的全部刊号")
    occurrence_count: int = Field(description="签发正文里该段的原始出现次数（同期重复选段也计入，但只算一次）")


class RoyaltyPaidSegmentOut(BaseModel):
    """本批中已报支的段：只列示并附原单号。"""

    manuscript_id: int
    paragraph_seq: int
    attributed_issue_no: str
    original_order_no: str = Field(description="已核准并支付该段的原稿酬单号")


class RoyaltyConflictOut(BaseModel):
    """核准冲突段及原单号。"""

    manuscript_id: int
    paragraph_seq: int
    original_order_no: str


class RoyaltyLineOut(BaseModel):
    """应付段一行：金额 = 单价 × 1（跨刊共用/重复选段都只计一次）。"""

    manuscript_id: int
    paragraph_seq: int
    attributed_issue_no: str
    unit_price_fen: int
    amount_fen: int
    contained_in: list[str]
    occurrence_count: int = 1


class RoyaltyReceiptOut(BaseModel):
    """核准回执（核准当时的明细快照，重复提交原样返回）。"""

    order_no: str
    status: str
    approved_at: datetime
    total_fen: int
    payment_count: int
    lines: list[RoyaltyLineOut]


class RoyaltyOrderOut(BaseModel):
    order_no: str
    idempotency_key: str | None
    status: str = Field(description="pending 待付 / approved 已核准报支 / rejected 冲突退回")
    issue_nos: list[str]
    lines: list[RoyaltyLineOut]
    already_paid: list[RoyaltyPaidSegmentOut]
    conflicts: list[RoyaltyConflictOut]
    total_fen: int
    receipt: RoyaltyReceiptOut | None
    created_at: datetime
    approved_at: datetime | None
    rejected_at: datetime | None


class RoyaltyOrderBrief(BaseModel):
    order_no: str
    status: str
    total_fen: int
    created_at: datetime
    approved_at: datetime | None


class RoyaltyPreviewOut(BaseModel):
    issue_nos: list[str]
    segments: list[RoyaltySegmentOut] = Field(description="本次待付的去重段（已扣除已报支段）")
    already_paid: list[RoyaltyPaidSegmentOut] = Field(description="本批中已报支的段及原单号")
    payable_count: int
    paid_count: int


class RoyaltyPaymentOut(BaseModel):
    """报支台账一行（SQLite 持久化的报支记录）。"""

    id: int
    order_no: str
    manuscript_id: int
    paragraph_seq: int
    attributed_issue_no: str
    unit_price_fen: int
    amount_fen: int
    approved_at: datetime
