"""中英互译接口（Milestone 7 · 双语对照沉浸排版 / 划词即时翻译）。

POST /api/translate/batch
    段落级批量互译（双语排版数据源）。SQLite translation_cache 命中即秒回，
    未命中按「LLM → Edge 免 Key → 内置离线词典」逐级引擎兜底，绝不留空。

POST /api/translate/text
    划词即时互译（单词 / 短语 / 整句）：单词输出「词性. 释义」式精炼释义，
    句子输出地道意译；结果同样进入缓存，重复划选同一词句零消耗。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.models import TranslateBatchRequest, TranslateTextRequest, success
from app.services import translate_service

router = APIRouter(prefix="/api/translate", tags=["translate"])


@router.post("/batch")
def translate_batch(payload: TranslateBatchRequest):
    """段落级批量互译：返回与入参等长、同序的译文条目数组。"""
    items = [t.strip() for t in (payload.items or []) if t and t.strip()]
    if not items:
        raise HTTPException(status_code=422, detail="待翻译内容为空。")

    results = translate_service.translate_batch(items, payload.direction)
    cached = sum(1 for r in results if r.get("cached"))
    return success(
        data={
            "items": results,
            "total": len(results),
            "cached_count": cached,
        }
    )


@router.post("/text")
def translate_text(payload: TranslateTextRequest):
    """划词即时互译：单词 / 短语出释义，整句出意译。"""
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="待翻译内容为空。")
    return success(data=translate_service.translate_text(text, payload.direction))


@router.get("/cache-stats")
def cache_stats():
    """翻译缓存观测：按引擎统计已缓存条目（验证零重复消耗用）。"""
    return success(data=translate_service.cache_stats())
