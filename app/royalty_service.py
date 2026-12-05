"""稿酬业务：批次核算、待付单、出纳整批核准与报支台账。

核心口径（对应需求）：
1. 编辑选一批**已签发刊号**，按各刊**签发正文快照**里的 (稿号 manuscript_id,
   段号 paragraph_seq) 生成段集合；脚注在 footnotes 中，天然不计。
2. 同一段在批内多刊出现 / 同期重复选段都**只算一次**；跨刊共用段归入
   **本批最早签发**的一期（按 issued_at，并列时按合稿单 id）。
3. 开待付单（pending）只核算费用：应付段列归属刊号、单价（整数分）、金额与合计；
   本批中已被其他单核准的段另列 already_paid 并附原单号，开单时即扣除。
4. 出纳凭单号整批核准（approve）后才写 RoyaltyPayment 台账（已报支）。
   核准时刻再查一次台账：若有待付段已被其他单核准，整单置 rejected，
   返回冲突段与原单号；重开新单时这些段自然落入 already_paid。
5. 并发核准：进程内核准临界区串行 + 台账 (稿号,段号) 唯一约束兜底，
   重复核准返回原回执（幂等），同一段绝不会报支两次。
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Issue, RoyaltyOrder, RoyaltyPayment
from app.schemas import RoyaltyOrderCreate

SegmentKey = tuple[int, int]

# 进程内核准串行锁：单容器单 uvicorn worker 下把“查冲突→写台账→置核准”
# 变成原子临界区；跨进程/多 worker 再由 RoyaltyPayment 的唯一约束兜底。
_APPROVE_LOCK = threading.Lock()


# ---------- 工具 ----------
def _utc(dt: datetime | None) -> datetime:
    """把 SQLite 读回的 naive 时间按 UTC 处理，统一成 aware UTC 用于比较。"""
    if dt is None:
        return datetime.max.replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _dedupe_nos(issue_nos: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in issue_nos:
        no = raw.strip() if isinstance(raw, str) else ""
        if no and no not in seen:
            seen.add(no)
            out.append(no)
    if not out:
        raise HTTPException(status_code=422, detail={"message": "issue_nos 至少需要一个有效刊号"})
    return out


def get_order_or_404(db: Session, order_no: str) -> RoyaltyOrder:
    order = db.scalar(
        select(RoyaltyOrder).where(RoyaltyOrder.order_no == order_no).limit(1)
    )
    if order is None:
        raise HTTPException(status_code=404, detail=f"稿酬单 {order_no} 不存在")
    return order


def _load_batch_issues(db: Session, issue_nos: list[str]) -> list[Issue]:
    """按提交顺序载入刊号对应的已签发合稿单；缺失/未签发分别报错。"""
    nos = _dedupe_nos(issue_nos)
    rows = list(
        db.scalars(select(Issue).where(Issue.issue_no.in_(nos))).all()
    )
    by_no: dict[str, Issue] = {}
    for iss in rows:  # 理论上 issue_no 唯一；若历史脏数据重复，取 id 最小者
        if iss.issue_no not in by_no or iss.id < by_no[iss.issue_no].id:
            by_no[iss.issue_no] = iss

    missing = [no for no in nos if no not in by_no]
    if missing:
        raise HTTPException(
            status_code=404,
            detail={"message": "部分刊号不存在", "missing_issue_nos": missing},
        )
    not_issued = [
        no
        for no in nos
        if by_no[no].status != "issued" or not by_no[no].issued_snapshot
    ]
    if not_issued:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "只能选择已签发（含签发快照）的刊号",
                "issue_nos": not_issued,
            },
        )
    return [by_no[no] for no in nos]


def _paid_map(db: Session, keys: list[SegmentKey]) -> dict[SegmentKey, RoyaltyPayment]:
    """查这些段当前的报支台账；每段至多一条（唯一约束）。"""
    if not keys:
        return {}
    ms_ids = {k[0] for k in keys}
    rows = list(
        db.scalars(
            select(RoyaltyPayment).where(RoyaltyPayment.manuscript_id.in_(ms_ids))
        ).all()
    )
    return {(p.manuscript_id, p.paragraph_seq): p for p in rows}


def collect_batch(db: Session, issue_nos: list[str]) -> dict[str, Any]:
    """核算一批刊号：去重段集合 + 最早签发归属 + 已报支段。

    返回结构：
      issue_nos: 去重后的批次刊号（提交顺序）
      segments:  全部去重段（含已报支），按归属签发时间排序
      paid:      {SegmentKey: RoyaltyPayment}
    """
    issues = _load_batch_issues(db, issue_nos)

    # key -> 出现过该段的已签发刊（同一刊内重复选段只记一次）
    occurrences: dict[SegmentKey, list[Issue]] = {}
    raw_counts: dict[SegmentKey, int] = {}
    for iss in issues:
        body = (iss.issued_snapshot or {}).get("body") or []
        seen_in_issue: set[SegmentKey] = set()
        for row in body:
            key = (int(row["manuscript_id"]), int(row["paragraph_seq"]))
            raw_counts[key] = raw_counts.get(key, 0) + 1
            if key in seen_in_issue:
                continue
            seen_in_issue.add(key)
            occurrences.setdefault(key, []).append(iss)

    segments: list[dict[str, Any]] = []
    for key, iss_list in occurrences.items():
        earliest = min(iss_list, key=lambda i: (_utc(i.issued_at), i.id))
        segments.append(
            {
                "manuscript_id": key[0],
                "paragraph_seq": key[1],
                "attributed_issue_no": earliest.issue_no,
                "_earliest_key": (_utc(earliest.issued_at), earliest.id),
                "contained_in": [i.issue_no for i in iss_list],
                "occurrence_count": raw_counts.get(key, len(iss_list)),
            }
        )
    # 按归属的最早签发时间、再按稿号/段号稳定排序，保证单据行序可预期
    segments.sort(
        key=lambda s: (
            s["_earliest_key"][0],
            s["_earliest_key"][1],
            s["manuscript_id"],
            s["paragraph_seq"],
        )
    )

    keys = [(s["manuscript_id"], s["paragraph_seq"]) for s in segments]
    paid = _paid_map(db, keys)
    return {"issue_nos": [i.issue_no for i in issues], "segments": segments, "paid": paid}


def _segment_public(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "manuscript_id": s["manuscript_id"],
        "paragraph_seq": s["paragraph_seq"],
        "attributed_issue_no": s["attributed_issue_no"],
        "contained_in": s["contained_in"],
        "occurrence_count": s["occurrence_count"],
    }


def preview_batch(db: Session, issue_nos: list[str]) -> dict[str, Any]:
    """开单前核算：待付段（已扣除报支）与已报支段（附原单号）。"""
    collected = collect_batch(db, issue_nos)
    segments = collected["segments"]
    paid = collected["paid"]

    payable: list[dict[str, Any]] = []
    already_paid: list[dict[str, Any]] = []
    for s in segments:
        key = (s["manuscript_id"], s["paragraph_seq"])
        payment = paid.get(key)
        if payment is None:
            payable.append(_segment_public(s))
        else:
            already_paid.append(
                {
                    "manuscript_id": s["manuscript_id"],
                    "paragraph_seq": s["paragraph_seq"],
                    "attributed_issue_no": s["attributed_issue_no"],
                    "original_order_no": payment.order_no,
                }
            )
    return {
        "issue_nos": collected["issue_nos"],
        "segments": payable,
        "already_paid": already_paid,
        "payable_count": len(payable),
        "paid_count": len(already_paid),
    }


# ---------- 开待付单 ----------
def create_order(db: Session, payload: RoyaltyOrderCreate) -> RoyaltyOrder:
    nos = _dedupe_nos(payload.issue_nos)

    # 可选重传去重：同 idempotency_key 直接返回原单（原回执/原明细）
    if payload.idempotency_key:
        existing = db.scalar(
            select(RoyaltyOrder).where(
                RoyaltyOrder.idempotency_key == payload.idempotency_key
            ).limit(1)
        )
        if existing is not None:
            return existing

    collected = collect_batch(db, nos)
    segments = collected["segments"]
    paid = collected["paid"]

    payable_segments = [
        s
        for s in segments
        if (s["manuscript_id"], s["paragraph_seq"]) not in paid
    ]
    already_paid_rows = [
        {
            "manuscript_id": s["manuscript_id"],
            "paragraph_seq": s["paragraph_seq"],
            "attributed_issue_no": s["attributed_issue_no"],
            "original_order_no": paid[(s["manuscript_id"], s["paragraph_seq"])].order_no,
        }
        for s in segments
        if (s["manuscript_id"], s["paragraph_seq"]) in paid
    ]

    if not payable_segments:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "该批刊号正文里的段落均已核准报支，没有待付段落，无需开单",
                "already_paid": already_paid_rows,
            },
        )

    price_map: dict[SegmentKey, int] = {
        (p.manuscript_id, p.paragraph_seq): p.unit_price_fen for p in payload.prices
    }
    payable_keys = [(s["manuscript_id"], s["paragraph_seq"]) for s in payable_segments]
    payable_set = set(payable_keys)
    missing_prices = [
        {"manuscript_id": m, "paragraph_seq": p}
        for (m, p) in payable_keys
        if (m, p) not in price_map
    ]
    unknown_prices = [
        {"manuscript_id": m, "paragraph_seq": p}
        for (m, p) in price_map
        if (m, p) not in payable_set
    ]
    if missing_prices or unknown_prices:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "单价段与本次待付段不一致：prices 必须恰好覆盖待付各段",
                "missing_prices": missing_prices,
                "unknown_prices": unknown_prices,
                "payable_segments": [_segment_public(s) for s in payable_segments],
                "already_paid": already_paid_rows,
            },
        )

    lines: list[dict[str, Any]] = []
    total_fen = 0
    for s in payable_segments:
        key = (s["manuscript_id"], s["paragraph_seq"])
        unit = price_map[key]
        amount = unit  # 重复/跨刊只算一次：金额就是一段一个单价
        total_fen += amount
        lines.append(
            {
                "manuscript_id": s["manuscript_id"],
                "paragraph_seq": s["paragraph_seq"],
                "attributed_issue_no": s["attributed_issue_no"],
                "unit_price_fen": unit,
                "amount_fen": amount,
                "contained_in": s["contained_in"],
                "occurrence_count": s["occurrence_count"],
            }
        )

    order = RoyaltyOrder(
        order_no="",  # flush 拿到 id 后生成 ROY-{id:06d}
        idempotency_key=payload.idempotency_key,
        status="pending",
        issue_nos=nos,
        lines=lines,
        already_paid=already_paid_rows,
        conflicts=[],
        total_fen=total_fen,
        receipt=None,
    )
    db.add(order)
    db.flush()
    order.order_no = f"ROY-{order.id:06d}"
    try:
        db.commit()
    except IntegrityError:
        # 并发携带同一 idempotency_key 的开单重传：唯一约束兜底，返回原单
        db.rollback()
        if payload.idempotency_key:
            existing = db.scalar(
                select(RoyaltyOrder).where(
                    RoyaltyOrder.idempotency_key == payload.idempotency_key
                ).limit(1)
            )
            if existing is not None:
                return existing
        raise
    db.refresh(order)
    return order


# ---------- 出纳核准 ----------
def _conflicts_for_order(db: Session, order: RoyaltyOrder) -> list[dict[str, Any]]:
    keys = [
        (int(line["manuscript_id"]), int(line["paragraph_seq"]))
        for line in order.lines
    ]
    paid = _paid_map(db, keys)
    conflicts: list[dict[str, Any]] = []
    for line in order.lines:
        key = (int(line["manuscript_id"]), int(line["paragraph_seq"]))
        payment = paid.get(key)
        if payment is not None:
            conflicts.append(
                {
                    "manuscript_id": key[0],
                    "paragraph_seq": key[1],
                    "original_order_no": payment.order_no,
                }
            )
    return conflicts


def _conflict_detail(order_no: str, conflicts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "message": "待付单含已被其他单核准的段落，整单退回；请重开待付单（这些段将自动扣除）",
        "order_no": order_no,
        "status": "rejected",
        "conflicts": conflicts,
    }


def approve_order(db: Session, order_no: str) -> RoyaltyOrder:
    """出纳凭单号整批核准。幂等：已核准单再次提交返回原回执。"""
    with _APPROVE_LOCK:
        order = get_order_or_404(db, order_no)

        # 重传已核准单：原样返回当时的回执，不重复记账
        if order.status == "approved" and order.receipt is not None:
            return order
        if order.status == "rejected":
            raise HTTPException(
                status_code=409,
                detail=_conflict_detail(order.order_no, order.conflicts or []),
            )

        # 核准时刻的冲突检查（开单之后可能已有别的单核准了同段）
        conflicts = _conflicts_for_order(db, order)
        if conflicts:
            order.status = "rejected"
            order.conflicts = conflicts
            order.rejected_at = datetime.now(timezone.utc)
            db.commit()
            raise HTTPException(status_code=409, detail=_conflict_detail(order.order_no, conflicts))

        now = datetime.now(timezone.utc)
        try:
            for line in order.lines:
                db.add(
                    RoyaltyPayment(
                        order_no=order.order_no,
                        manuscript_id=int(line["manuscript_id"]),
                        paragraph_seq=int(line["paragraph_seq"]),
                        attributed_issue_no=line["attributed_issue_no"],
                        unit_price_fen=int(line["unit_price_fen"]),
                        amount_fen=int(line["amount_fen"]),
                        approved_at=now,
                    )
                )
            order.status = "approved"
            order.approved_at = now
            order.receipt = {
                "order_no": order.order_no,
                "status": "approved",
                "approved_at": now.isoformat(),
                "total_fen": order.total_fen,
                "payment_count": len(order.lines),
                "lines": order.lines,
            }
            db.commit()
        except IntegrityError:
            # 唯一约束兜底：并发下另一核准事务已写入同段台账。
            db.rollback()
            order = get_order_or_404(db, order_no)
            if order.status == "approved" and order.receipt is not None:
                # 同单并发重传的孪生请求：返回原回执
                return order
            conflicts = _conflicts_for_order(db, order)
            order.status = "rejected"
            order.conflicts = conflicts
            order.rejected_at = now
            db.commit()
            raise HTTPException(
                status_code=409, detail=_conflict_detail(order.order_no, conflicts)
            )

        db.refresh(order)
        return order


# ---------- 查询 ----------
def list_orders(db: Session) -> list[RoyaltyOrder]:
    return list(
        db.scalars(select(RoyaltyOrder).order_by(RoyaltyOrder.id.desc())).all()
    )


def list_payments(db: Session) -> list[RoyaltyPayment]:
    return list(
        db.scalars(select(RoyaltyPayment).order_by(RoyaltyPayment.id)).all()
    )


def build_order_out(order: RoyaltyOrder) -> dict[str, Any]:
    return {
        "order_no": order.order_no,
        "idempotency_key": order.idempotency_key,
        "status": order.status,
        "issue_nos": order.issue_nos or [],
        "lines": order.lines or [],
        "already_paid": order.already_paid or [],
        "conflicts": order.conflicts or [],
        "total_fen": order.total_fen,
        "receipt": order.receipt,
        "created_at": order.created_at,
        "approved_at": order.approved_at,
        "rejected_at": order.rejected_at,
    }


def build_payment_out(p: RoyaltyPayment) -> dict[str, Any]:
    return {
        "id": p.id,
        "order_no": p.order_no,
        "manuscript_id": p.manuscript_id,
        "paragraph_seq": p.paragraph_seq,
        "attributed_issue_no": p.attributed_issue_no,
        "unit_price_fen": p.unit_price_fen,
        "amount_fen": p.amount_fen,
        "approved_at": p.approved_at,
    }
