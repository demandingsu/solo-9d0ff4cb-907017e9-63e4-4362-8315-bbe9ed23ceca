"""FastAPI 入口。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.database import init_db
from app.routers import router


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="校刊合稿服务",
    version="1.0.0",
    lifespan=lifespan,
    description=(
        "校刊编辑从多篇原稿选段拼成一期。\n\n"
        "- 原稿提交带编号的段落和脚注，引用写法：`[#稿号-注号]`（跨稿）或 `[注号]`（本稿）。\n"
        "- 按选段顺序读，新遇到的脚注从 1 起连续编号，先编号再顺着注内引用下排，已编号只回指。\n"
        "- 缺注给出从选段到缺注的引用链，本次合稿退回；已签发稿件照常可查。\n"
        "- 签发/退回前按最新原稿自动重排；签发后凭刊号查固化快照。\n\n"
        "可在本页 `/docs` 直接 Try it out 演示。"
    ),
)

app.include_router(router)


@app.get("/", tags=["系统"])
def root():
    return {"service": "校刊合稿服务", "docs": "/docs", "health": "/health"}


@app.get("/health", tags=["系统"])
def health():
    return {"status": "ok"}
