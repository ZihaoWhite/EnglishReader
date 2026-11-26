"""AI 精读助手接口（Milestone 3，契约见 PLAN.md 4.5）。

POST /api/ai/analyze-sentence
- 对选中的长难句做 S-V-O 主干拆解、中文地道意译、从句分析与同义替换（Paraphrasing）；
- 传入 annotation_id 时优先读取 annotations.ai_analysis_json 缓存（零 Token 秒回），
  新分析成功后回写缓存，避免对同一句子重复消耗 Token；
- 未配置 OPENAI_API_KEY 时返回友好提示（HTTP 400），其余功能不受影响。
"""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException

from app.database import execute_returning_rowcount, fetch_one
from app.models import AIAnalyzeRequest, success
from app.services import llm_service

router = APIRouter(prefix="/api/ai", tags=["ai"])


def _read_cache(raw: str | None) -> dict | None:
    """annotations.ai_analysis_json → 归一化 dict；空或非法时视为无缓存。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not data:
        return None
    return llm_service.normalize_analysis(data)


@router.post("/analyze-sentence")
def analyze_sentence(payload: AIAnalyzeRequest):
    sentence = payload.sentence.strip()
    if not sentence:
        raise HTTPException(status_code=422, detail="待分析的句子内容为空。")

    # ---- 1. 传入 annotation_id：校验存在性并优先命中缓存（不消耗 Token） ----
    annotation = None
    if payload.annotation_id is not None:
        annotation = fetch_one(
            "SELECT * FROM annotations WHERE id = ?", (payload.annotation_id,)
        )
        if annotation is None:
            raise HTTPException(status_code=404, detail="关联的批注不存在或已被删除。")

        cached = _read_cache(annotation["ai_analysis_json"])
        if cached:
            return success(
                data={**cached, "annotation_id": annotation["id"], "cached": True}
            )

    # ---- 2. 未配置 Key：友好降级，不影响其余功能 ----
    if not llm_service.is_configured():
        raise HTTPException(
            status_code=400,
            detail=(
                "未配置 OPENAI_API_KEY：请在项目根目录 .env 中设置 OPENAI_API_KEY"
                "（可选 OPENAI_API_BASE / OPENAI_MODEL）后重启服务。"
            ),
        )

    # ---- 3. 调用 LLM（网络 / 超时 / 非法响应统一转为 502 友好提示） ----
    try:
        analysis = llm_service.analyze_sentence(sentence)
    except llm_service.LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    # ---- 4. 回写缓存，后续同一批注零 Token 复用 ----
    if annotation is not None:
        execute_returning_rowcount(
            "UPDATE annotations SET ai_analysis_json = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (json.dumps(analysis, ensure_ascii=False), annotation["id"]),
        )

    return success(data={**analysis, "annotation_id": payload.annotation_id, "cached": False})
