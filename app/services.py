"""业务编排：原稿存取、合稿单排稿/签发/退回。"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import compiler
from app.models import Issue, Manuscript
from app.schemas import IssueIn, IssuePatch, ManuscriptIn


# ---------- 原稿 ----------
def upsert_manuscript(db: Session, payload: ManuscriptIn) -> Manuscript:
    if payload.id is None:
        ms = Manuscript(
            title=payload.title,
            paragraphs=[p.model_dump() for p in payload.paragraphs],
            footnotes=[f.model_dump() for f in payload.footnotes],
        )
        db.add(ms)
        db.commit()
        db.refresh(ms)
        return ms

    ms = db.get(Manuscript, payload.id)
    if ms is None:
        raise HTTPException(status_code=404, detail=f"原稿 {payload.id} 不存在，更新需提供已存在的稿号")
    ms.title = payload.title
    ms.paragraphs = [p.model_dump() for p in payload.paragraphs]
    ms.footnotes = [f.model_dump() for f in payload.footnotes]
    ms.revision += 1  # 原稿照改：留下修订痕迹，供“需重排”判断
    db.commit()
    db.refresh(ms)
    return ms


def get_manuscript(db: Session, ms_id: int) -> Manuscript:
    ms = db.get(Manuscript, ms_id)
    if ms is None:
        raise HTTPException(status_code=404, detail=f"原稿 {ms_id} 不存在")
    return ms


def list_manuscripts(db: Session) -> list[Manuscript]:
    return list(db.scalars(select(Manuscript).order_by(Manuscript.id)).all())


# ---------- 合稿单 ----------
def _validate_selections(db: Session, selections: list[dict]) -> None:
    """排稿前确认选段指向的原稿与段落都存在。"""
    ms_ids = {s["manuscript_id"] for s in selections}
    found = {
        ms.id: ms
        for ms in db.scalars(select(Manuscript).where(Manuscript.id.in_(ms_ids))).all()
    }
    problems = []
    for idx, sel in enumerate(selections, start=1):
        ms = found.get(sel["manuscript_id"])
        if ms is None:
            problems.append(f"第 {idx} 段：原稿 {sel['manuscript_id']} 不存在")
            continue
        para_seqs = {int(p["seq"]) for p in (ms.paragraphs or [])}
        if sel["paragraph_seq"] not in para_seqs:
            problems.append(
                f"第 {idx} 段：原稿 {sel['manuscript_id']} 无段落 {sel['paragraph_seq']}"
            )
    if problems:
        raise HTTPException(status_code=422, detail={"errors": problems})


def _ensure_editable(issue: Issue) -> None:
    if issue.status == "issued":
        raise HTTPException(status_code=409, detail=f"合稿单 {issue.id} 已签发，只读")
    if issue.status == "returned":
        raise HTTPException(status_code=409, detail=f"合稿单 {issue.id} 已退回，不可再改")


def _run_compile(db: Session, issue: Issue) -> compiler.CompileResult:
    """按当前选段与最新原稿重排，并把结果写回 issue。"""
    result = compiler.compile_issue(db, issue.selections)
    issue.last_fingerprint = result.fingerprint
    if result.ok:
        issue.preview = {
            "body": result.body,
            "footnotes": result.footnotes,
            "footnote_mapping": result.footnote_mapping,
            "sources": result.sources,
            "fingerprint": result.fingerprint,
        }
        issue.last_error = None
    else:
        # 缺注：上次可能有成功结果，但本次合稿失败，清掉过期 preview，强制退回
        issue.preview = None
        issue.last_error = {"missing": result.missing}
    return result


def create_issue(db: Session, payload: IssueIn) -> tuple[Issue, compiler.CompileResult]:
    selections = [s.model_dump() for s in payload.selections]
    _validate_selections(db, selections)
    issue = Issue(title=payload.title, selections=selections, status="draft")
    db.add(issue)
    db.flush()
    result = _run_compile(db, issue)
    db.commit()
    db.refresh(issue)
    return issue, result


def update_issue(db: Session, issue_id: int, payload: IssuePatch) -> tuple[Issue, compiler.CompileResult]:
    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"合稿单 {issue_id} 不存在")
    _ensure_editable(issue)
    if payload.title is not None:
        issue.title = payload.title
    if payload.selections is not None:
        selections = [s.model_dump() for s in payload.selections]
        _validate_selections(db, selections)
        issue.selections = selections
    result = _run_compile(db, issue)
    db.commit()
    db.refresh(issue)
    return issue, result


def recompile_issue(db: Session, issue: Issue) -> compiler.CompileResult:
    """签发/退回前的重排入口（选段、脚注改动或补齐缺注后按最新原稿重排）。"""
    result = _run_compile(db, issue)
    db.commit()
    db.refresh(issue)
    return result


def issue_issue(db: Session, issue_id: int, issue_no: str | None) -> Issue:
    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"合稿单 {issue_id} 不存在")
    _ensure_editable(issue)

    # 签发前按最新原稿重排；有缺注则 422，拒绝签发
    result = recompile_issue(db, issue)
    if not result.ok:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "存在缺注，不能签发，请补齐后重试",
                "missing": result.missing,
            },
        )

    final_no = issue_no or f"KH-{issue.id:04d}"
    if db.scalar(select(Issue).where(Issue.issue_no == final_no).limit(1)) is not None:
        raise HTTPException(status_code=409, detail=f"刊号 {final_no} 已被占用")

    issue.status = "issued"
    issue.issue_no = final_no
    issue.issued_at = datetime.now(timezone.utc)
    # 固化快照：此后原稿再改也不影响已签发稿
    issue.issued_snapshot = {
        "issue_no": final_no,
        "title": issue.title,
        "body": result.body,
        "footnotes": result.footnotes,
        "footnote_mapping": result.footnote_mapping,
        "sources": result.sources,
        "issued_at": issue.issued_at.isoformat(),
    }
    db.commit()
    db.refresh(issue)
    return issue


def return_issue(db: Session, issue_id: int) -> Issue:
    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"合稿单 {issue_id} 不存在")
    if issue.status == "issued":
        raise HTTPException(status_code=409, detail="已签发的稿件不能退回，照常可查")
    if issue.status == "returned":
        raise HTTPException(status_code=409, detail=f"合稿单 {issue_id} 已是退回状态")

    # 退回前同样按最新原稿重排，留下当前缺注链作为退回依据
    result = recompile_issue(db, issue)
    issue.status = "returned"
    db.commit()
    db.refresh(issue)
    return issue


def get_issue(db: Session, issue_id: int) -> Issue:
    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail=f"合稿单 {issue_id} 不存在")
    return issue


def list_issues(db: Session) -> list[Issue]:
    return list(db.scalars(select(Issue).order_by(Issue.id)).all())


def get_issued(db: Session, issue_no: str) -> Issue:
    """凭刊号查签发时的正文和脚注。"""
    issue = db.scalar(select(Issue).where(Issue.issue_no == issue_no).limit(1))
    if issue is None or issue.status != "issued":
        raise HTTPException(status_code=404, detail=f"未找到刊号 {issue_no} 的已签发稿件")
    return issue


def build_issue_out(db: Session, issue: Issue) -> dict:
    """组装响应：附带 stale 标记与原因。"""
    stale, reasons = False, []
    if issue.status == "draft" and issue.last_fingerprint:
        # 重算范围与上次编译一致：优先用 preview/sources 记录的全部触及稿
        if issue.preview and issue.preview.get("sources"):
            ms_ids = {int(k) for k in issue.preview["sources"].keys()}
        else:
            ms_ids = {s["manuscript_id"] for s in issue.selections}
        current = {
            ms.id: ms
            for ms in db.scalars(
                select(Manuscript).where(Manuscript.id.in_(ms_ids))
            ).all()
        }
        current_fp = compiler.fingerprint(issue.selections, current)
        if current_fp != issue.last_fingerprint:
            stale = True
            sources = (issue.preview or {}).get("sources") or {}
            reasons = compiler.stale_reasons(issue.selections, sources, current)
            if not reasons:
                reasons = ["原稿内容自上次排稿后已变化，需重新排稿"]
    return {
        "id": issue.id,
        "title": issue.title,
        "status": issue.status,
        "selections": issue.selections,
        "preview": issue.preview,
        "last_error": issue.last_error,
        "stale": stale,
        "stale_reasons": reasons,
        "issue_no": issue.issue_no,
        "issued_snapshot": issue.issued_snapshot,
        "issued_at": issue.issued_at,
        "created_at": issue.created_at,
        "updated_at": issue.updated_at,
    }
