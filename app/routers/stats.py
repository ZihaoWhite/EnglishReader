"""每日阅读进度统计接口（Milestone 3，契约见 PLAN.md 4.4）。

- GET  /api/stats/today         今日累计阅读词数与每日目标进度（只读，缺行时不落行）
- POST /api/stats/log-reading   累加阅读词数（UPSERT 原子累计，天然幂等去重并发写）

日期口径：服务器本地时区——本应用为纯本地单人使用，本地日期即用户感知的"今天"。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter

from app.database import execute, fetch_one
from app.models import LogReadingRequest, success
from config import DAILY_GOAL_WORDS

router = APIRouter(prefix="/api/stats", tags=["stats"])


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _stats_payload(date_str: str, words_read: int) -> dict[str, Any]:
    percentage = (
        round(words_read / DAILY_GOAL_WORDS * 100, 1) if DAILY_GOAL_WORDS > 0 else 0.0
    )
    return {
        "date": date_str,
        "daily_goal": DAILY_GOAL_WORDS,
        "words_read": words_read,
        "progress_percentage": percentage,
    }


# ---------------------------------------------------------------------------
# GET /api/stats/today —— 今日进度
# ---------------------------------------------------------------------------
@router.get("/today")
def get_today_stats():
    date_str = _today()
    row = fetch_one(
        "SELECT words_read FROM daily_reading_logs WHERE log_date = ?", (date_str,)
    )
    words_read = int(row["words_read"]) if row else 0
    return success(data=_stats_payload(date_str, words_read))


# ---------------------------------------------------------------------------
# POST /api/stats/log-reading —— 累加今日阅读词数
# ---------------------------------------------------------------------------
@router.post("/log-reading")
def log_reading(payload: LogReadingRequest):
    date_str = _today()
    execute(
        """
        INSERT INTO daily_reading_logs (log_date, words_read)
        VALUES (?, ?)
        ON CONFLICT(log_date) DO UPDATE SET
            words_read = words_read + excluded.words_read,
            updated_at = CURRENT_TIMESTAMP
        """,
        (date_str, payload.words_count),
    )
    row = fetch_one(
        "SELECT words_read FROM daily_reading_logs WHERE log_date = ?", (date_str,)
    )
    return success(
        data=_stats_payload(date_str, int(row["words_read"]) if row else 0),
        message="Reading logged",
    )
