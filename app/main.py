"""FastAPI 入口。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.database import init_db
from app.routers import router
from app.royalty_routers import router as royalty_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="校刊合稿与稿酬服务",
    version="1.1.0",
    lifespan=lifespan,
    description=(
        "校刊编辑从多篇原稿选段拼成一期，并为已签发刊号核算稿酬。\n\n"
        "**合稿**：原稿带编号段落/脚注，引用写法 `[#稿号-注号]`（跨稿）或 `[注号]`（本稿）；"
        "按选段顺序 DFS 统一脚注编号，缺注给引用链，签发固化快照，凭刊号查询。\n\n"
        "**稿酬（/royalty）**：编辑选一批已签发刊号、填每段单价（整数分）开待付单；"
        "按签发正文的稿号/段号去重，脚注不计、重复选段只算一次、跨刊共用段归入本批最早签发的一期；"
        "单上列应付段的归属刊号、金额、合计及已报支段与原单号。出纳凭单号整批核准后才记报支；"
        "核准遇冲突整单退回并列出冲突段/原单号，重开自动扣除；并发核准由台账唯一约束保证同段只付一次；"
        "已核准单重复提交返回原回执，可按单号查当时明细。\n\n"
        "可在本页 `/docs` 直接 Try it out 演示（稿酬端到端脚本：`tools/demo_royalty.sh`）。"
    ),
)

app.include_router(router)
app.include_router(royalty_router)


@app.get("/", tags=["系统"])
def root():
    return {"service": "校刊合稿服务", "docs": "/docs", "health": "/health"}


@app.get("/health", tags=["系统"])
def health():
    return {"status": "ok"}
