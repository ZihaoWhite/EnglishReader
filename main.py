"""EnglishReader 应用主入口（Milestone 1）。

职责：
1. 启动时自动初始化 ./data/reader.db（建表幂等）；
2. 挂载 API 路由与静态资源（零编译前端直接由 StaticFiles 托管）；
3. `python main.py` 一键启动，浏览器访问 http://127.0.0.1:8000 即用。
"""

from __future__ import annotations

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.database import init_db
from app.models import success
from app.routers import ai_assist, annotations, articles, stats, translate, tts, vocabulary
from config import DEBUG, DAILY_GOAL_WORDS, HOST, PORT, STATIC_DIR


def create_app() -> FastAPI:
    init_db()  # 首次启动自动在 ./data/reader.db 建表（含 M7 翻译缓存表）

    app = FastAPI(
        title="EnglishReader",
        description="本地英文精读与生词本应用（零编译 · 即插即拔）",
        version="1.1.0",
        docs_url="/docs",
        redoc_url=None,
    )

    # ---- API 路由（M1: 文章管理；M2: 高亮批注；M3: 生词本 / 统计 / AI 助手；
    #      M7: 中英互译）----
    app.include_router(articles.router)
    app.include_router(annotations.router)
    app.include_router(vocabulary.router)
    app.include_router(stats.router)
    app.include_router(ai_assist.router)
    app.include_router(tts.router)
    app.include_router(translate.router)

    # ---- 健康检查 / 全局配置下发 ----
    @app.get("/api/health", tags=["system"])
    def health():
        return success(
            data={
                "status": "ok",
                "daily_goal_words": DAILY_GOAL_WORDS,
                "version": app.version,
            }
        )

    # ---- 前端单页 ----
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=HOST,
        port=PORT,
        reload=DEBUG,
        log_level="info",
    )
