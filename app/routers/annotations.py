"""高亮与批注接口（Milestone 2，契约见 PLAN.md 4.2）。

- POST   /api/annotations       创建高亮/批注；type='vocab' 时自动截取所在句子
                                 写入 vocabulary 表（外键级联，删批注即删生词）
- PUT    /api/annotations/{id}  更新批注笔记（侧边栏卡片失焦/回车自动保存）
- DELETE /api/annotations/{id}  删除高亮及批注（vocabulary 经 ON DELETE CASCADE 级联清理）
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException

from app.database import execute, execute_returning_rowcount, fetch_one
from app.models import (
    AnnotationCreateRequest,
    AnnotationUpdateRequest,
    parse_ai_json,
    success,
    to_iso,
)
from app.services.vocab_matcher import lemma as derive_lemma

router = APIRouter(prefix="/api/annotations", tags=["annotations"])

# 句子终止符（含收尾引号/括号），用于生词上下文句子截取
_SENTENCE_END_RE = re.compile(r"[.!?…]+[\"'”’)\]]*\s")


def extract_sentence_context(paragraph_text: str, start: int, end: int) -> str:
    """截取段落中包含 [start, end) 的完整句子（作为生词上下文）。"""
    if not paragraph_text:
        return ""

    # 向前找最近一个句子终止符之后的位置作为句首
    seg_start = 0
    for match in _SENTENCE_END_RE.finditer(paragraph_text, 0, start):
        seg_start = match.end()
    # 向后找第一个句子终止符（含终止符本身）作为句尾
    match = _SENTENCE_END_RE.search(paragraph_text, end)
    seg_end = match.end() - 1 if match else len(paragraph_text)  # 去掉终止符后的空白

    sentence = paragraph_text[seg_start:seg_end].strip()
    return sentence


def _annotation_row_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "article_id": row["article_id"],
        "highlight_type": row["highlight_type"],
        "paragraph_index": row["paragraph_index"],
        "start_offset": row["start_offset"],
        "end_offset": row["end_offset"],
        "selected_text": row["selected_text"],
        "context_prefix": row["context_prefix"],
        "context_suffix": row["context_suffix"],
        "note_content": row["note_content"],
        "ai_analysis": parse_ai_json(row["ai_analysis_json"]),  # M3：缓存的 AI 拆解结果
        "created_at": to_iso(row["created_at"]),
        "updated_at": to_iso(row["updated_at"]),
    }


# ---------------------------------------------------------------------------
# POST /api/annotations —— 创建高亮/批注
# ---------------------------------------------------------------------------
@router.post("")
def create_annotation(payload: AnnotationCreateRequest):
    article = fetch_one("SELECT * FROM articles WHERE id = ?", (payload.article_id,))
    if article is None:
        raise HTTPException(status_code=404, detail="文章不存在或已被删除。")

    try:
        paragraphs = json.loads(article["parsed_paragraphs"])
    except (TypeError, json.JSONDecodeError):
        paragraphs = []
    if not isinstance(paragraphs, list) or not (0 <= payload.paragraph_index < len(paragraphs)):
        raise HTTPException(status_code=422, detail="paragraph_index 超出文章段落范围。")

    paragraph_text = paragraphs[payload.paragraph_index].get("text", "")
    start, end = payload.start_offset, payload.end_offset
    # 容错：越界部分截断到段落实际长度
    end = min(end, len(paragraph_text))
    if start >= end:
        raise HTTPException(status_code=422, detail="选区偏移量无效（超出段落文本范围）。")

    annotation_id = execute(
        """
        INSERT INTO annotations (article_id, highlight_type, paragraph_index,
                                 start_offset, end_offset, selected_text,
                                 context_prefix, context_suffix, note_content)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload.article_id,
            payload.highlight_type,
            payload.paragraph_index,
            start,
            end,
            payload.selected_text,
            payload.context_prefix,
            payload.context_suffix,
            payload.note_content,
        ),
    )

    # 黄色生词：自动提取所在句子写入生词本（与批注外键级联）
    vocab_id = None
    if payload.highlight_type == "vocab":
        sentence_context = extract_sentence_context(paragraph_text, start, end) or paragraph_text
        vocab_id = execute(
            """
            INSERT INTO vocabulary (annotation_id, article_id, word, lemma, sentence_context)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                annotation_id,
                payload.article_id,
                payload.selected_text.strip(),
                derive_lemma(payload.selected_text.strip()),
                sentence_context,
            ),
        )

    row = fetch_one("SELECT * FROM annotations WHERE id = ?", (annotation_id,))
    data = _annotation_row_to_dict(row)
    data["vocab_id"] = vocab_id
    return success(data=data, message="Annotation created")


# ---------------------------------------------------------------------------
# PUT /api/annotations/{id} —— 更新批注笔记
# ---------------------------------------------------------------------------
@router.put("/{annotation_id}")
def update_annotation(annotation_id: int, payload: AnnotationUpdateRequest):
    row = fetch_one("SELECT * FROM annotations WHERE id = ?", (annotation_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="批注不存在或已被删除。")

    execute_returning_rowcount(
        "UPDATE annotations SET note_content = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (payload.note_content, annotation_id),
    )
    updated = fetch_one("SELECT * FROM annotations WHERE id = ?", (annotation_id,))
    return success(
        data={
            "id": updated["id"],
            "note_content": updated["note_content"],
            "updated_at": to_iso(updated["updated_at"]),
        },
        message="Note updated",
    )


# ---------------------------------------------------------------------------
# DELETE /api/annotations/{id} —— 删除高亮及批注（级联删除生词）
# ---------------------------------------------------------------------------
@router.delete("/{annotation_id}")
def delete_annotation(annotation_id: int):
    row = fetch_one("SELECT id FROM annotations WHERE id = ?", (annotation_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="批注不存在或已被删除。")

    # vocabulary.annotation_id 带 ON DELETE CASCADE，自动级联清理
    affected = execute_returning_rowcount(
        "DELETE FROM annotations WHERE id = ?", (annotation_id,)
    )
    return success(data={"id": annotation_id, "deleted": affected > 0}, message="Annotation deleted")
