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
