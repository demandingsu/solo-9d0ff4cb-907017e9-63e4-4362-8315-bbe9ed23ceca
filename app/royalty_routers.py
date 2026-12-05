"""稿酬 API 路由：批次核算、待付单、出纳核准、单号查询、报支台账。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app import royalty_service
from app.database import get_db
from app.schemas import (
    RoyaltyOrderCreate,
    RoyaltyOrderOut,
    RoyaltyOrderBrief,
    RoyaltyBatchIn,
    RoyaltyPaymentOut,
    RoyaltyPreviewOut,
)

router = APIRouter(prefix="/royalty", tags=["稿酬"])


@router.post(
    "/preview",
    response_model=RoyaltyPreviewOut,
    summary="核算一批已签发刊号的稿酬段（不开单）",
)
def royalty_preview(payload: RoyaltyBatchIn, db: Session = Depends(get_db)):
    """按签发正文里的稿号/段号去重核算：

    - 脚注不计；重复选段、跨刊共用段只算一次；
    - 跨刊共用段归入本批最早签发的一期；
    - 已被其他单核准报支的段列入 `already_paid` 并附原单号，`segments` 只含待付段。
    """
    return royalty_service.preview_batch(db, payload.issue_nos)


@router.post(
    "/orders",
    response_model=RoyaltyOrderOut,
    status_code=201,
    summary="开稿酬待付单（只核算费用，不记报支）",
)
def create_royalty_order(payload: RoyaltyOrderCreate, db: Session = Depends(get_db)):
    """编辑选一批已签发刊号并填写每段单价（整数分）后开单。

    服务端按签发快照重算段集合，`prices` 必须恰好覆盖返回的待付段；
    单上给出各应付段的归属刊号、金额与合计，另列已报支段及原单号。
    带相同 `idempotency_key` 的重传返回原单。
    """
    order = royalty_service.create_order(db, payload)
    return royalty_service.build_order_out(order)


@router.get(
    "/orders",
    response_model=list[RoyaltyOrderBrief],
    summary="稿酬单列表（最新在前）",
)
def list_royalty_orders(db: Session = Depends(get_db)):
    return [
        {
            "order_no": o.order_no,
            "status": o.status,
            "total_fen": o.total_fen,
            "created_at": o.created_at,
            "approved_at": o.approved_at,
        }
        for o in royalty_service.list_orders(db)
    ]


@router.get(
    "/orders/{order_no}",
    response_model=RoyaltyOrderOut,
    summary="按单号查稿酬单当时的明细/回执",
)
def get_royalty_order(order_no: str, db: Session = Depends(get_db)):
    """待付明细、已报支段、冲突段、核准回执均按开单/核准时的快照保存。"""
    order = royalty_service.get_order_or_404(db, order_no)
    return royalty_service.build_order_out(order)


@router.post(
    "/orders/{order_no}/approve",
    response_model=RoyaltyOrderOut,
    summary="出纳凭单号整批核准（核准后才记为已报支；重复提交返回原回执）",
)
def approve_royalty_order(order_no: str, db: Session = Depends(get_db)):
    """整批核准：逐段写入报支台账。

    若单内有段已被其他单核准（含并发核准），整单退回：返回 **409** 且
    `detail.conflicts` 列出冲突段与原单号，单状态置 `rejected`；
    重开待付单时这些段会自动扣除。已核准单再次调用返回原回执（幂等）。
    """
    order = royalty_service.approve_order(db, order_no)
    return royalty_service.build_order_out(order)


@router.get(
    "/payments",
    response_model=list[RoyaltyPaymentOut],
    summary="SQLite 报支台账（每段一条，附原单号）",
)
def list_royalty_payments(db: Session = Depends(get_db)):
    """所有已核准稿酬单写入的段级报支记录；同一段在全表至多一条。"""
    return [royalty_service.build_payment_out(p) for p in royalty_service.list_payments(db)]
