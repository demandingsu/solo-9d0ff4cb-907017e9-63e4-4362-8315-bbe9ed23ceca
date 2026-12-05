"""HTTP 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import services
from app.database import get_db
from app.schemas import (
    IssueBrief,
    IssueIn,
    IssueOut,
    IssuePatch,
    ManuscriptIn,
    ManuscriptOut,
)

router = APIRouter()


# ---------- 原稿 ----------
@router.post("/manuscripts", response_model=ManuscriptOut, tags=["原稿"], status_code=201)
def submit_manuscript(payload: ManuscriptIn, db: Session = Depends(get_db)):
    """提交原稿（带编号段落与脚注）；带 id 即整篇照改，revision +1。"""
    return services.upsert_manuscript(db, payload)


@router.get("/manuscripts", response_model=list[ManuscriptOut], tags=["原稿"])
def list_manuscripts(db: Session = Depends(get_db)):
    return services.list_manuscripts(db)


@router.get("/manuscripts/{ms_id}", response_model=ManuscriptOut, tags=["原稿"])
def get_manuscript(ms_id: int, db: Session = Depends(get_db)):
    return services.get_manuscript(db, ms_id)


@router.put("/manuscripts", response_model=ManuscriptOut, tags=["原稿"])
def update_manuscript(payload: ManuscriptIn, db: Session = Depends(get_db)):
    """原稿照改（要求提供已存在的 id）。"""
    return services.upsert_manuscript(db, payload)


# ---------- 合稿单 ----------
@router.post("/issues", response_model=IssueOut, tags=["合稿"], status_code=201)
def create_issue(payload: IssueIn, db: Session = Depends(get_db)):
    """建合稿单并立即排稿；有缺注时 201 返回，但 preview 为空、last_error 给出缺注链。"""
    issue, _ = services.create_issue(db, payload)
    return services.build_issue_out(db, issue)


@router.get("/issues", response_model=list[IssueBrief], tags=["合稿"])
def list_issues(db: Session = Depends(get_db)):
    return services.list_issues(db)


@router.get("/issues/{issue_id}", response_model=IssueOut, tags=["合稿"])
def get_issue(issue_id: int, db: Session = Depends(get_db)):
    issue = services.get_issue(db, issue_id)
    return services.build_issue_out(db, issue)


@router.patch("/issues/{issue_id}", response_model=IssueOut, tags=["合稿"])
def patch_issue(issue_id: int, payload: IssuePatch, db: Session = Depends(get_db)):
    """调整选段/标题，按最新原稿重新排稿。"""
    issue, _ = services.update_issue(db, issue_id, payload)
    return services.build_issue_out(db, issue)


@router.post("/issues/{issue_id}/recompile", response_model=IssueOut, tags=["合稿"])
def recompile_issue(issue_id: int, db: Session = Depends(get_db)):
    """手动按最新原稿重排（排稿中补注后调用）。"""
    issue = services.get_issue(db, issue_id)
    services._ensure_editable(issue)
    services.recompile_issue(db, issue)
    return services.build_issue_out(db, issue)


@router.post("/issues/{issue_id}/issue", response_model=IssueOut, tags=["合稿"])
def issue_issue(
    issue_id: int,
    issue_no: str | None = Query(default=None, description="刊号，留空自动生成 KH-合稿单号"),
    db: Session = Depends(get_db),
):
    """签发：先按最新原稿重排，仍有缺注则 422 拒绝；成功后固化快照。"""
    issue = services.issue_issue(db, issue_id, issue_no)
    return services.build_issue_out(db, issue)


@router.post("/issues/{issue_id}/return", response_model=IssueOut, tags=["合稿"])
def return_issue(issue_id: int, db: Session = Depends(get_db)):
    """退回本次合稿（重排后的缺注链保存在 last_error 中）。已签发稿不可退回。"""
    issue = services.return_issue(db, issue_id)
    return services.build_issue_out(db, issue)


# ---------- 已签发稿查询 ----------
@router.get("/issued/{issue_no}", tags=["签发查询"])
def get_issued(issue_no: str, db: Session = Depends(get_db)):
    """凭刊号查签发时的正文和脚注（快照，不受后续原稿修改影响）。"""
    issue = services.get_issued(db, issue_no)
    return {
        "issue_no": issue.issue_no,
        "title": issue.title,
        "issued_at": issue.issued_at,
        "snapshot": issue.issued_snapshot,
    }
