"""生词本与 CSV 导出接口（Milestone 3，契约见 PLAN.md 4.3）。

- GET  /api/vocabulary            分页列表：支持按 article_id / review_status 过滤，
                                  LEFT JOIN articles 返回关联文章标题
- POST /api/vocabulary            直录生词（M8：无锚点兜底通道，不经批注表，
                                  同文章同词幂等去重）
- PUT  /api/vocabulary/{id}       更新生词释义笔记与掌握状态（0-未掌握, 1-复习中, 2-已掌握）
- GET  /api/vocabulary/export/csv 导出带 UTF-8 BOM 的标准 CSV，Excel / Numbers / Anki 无乱码

黄色高亮生词由 annotations.py 在创建 'vocab' 批注时自动写入本表，
删除批注/文章时经外键 ON DELETE CASCADE 级联清理。
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response

from app.database import execute, execute_returning_rowcount, fetch_all, fetch_one
from app.models import VocabularyCreateRequest, VocabularyUpdateRequest, success, to_iso
from app.services import export_service
from app.services.vocab_matcher import lemma as derive_lemma
from app.services.vocab_matcher import lemma_variants as vocab_lemma_variants

router = APIRouter(prefix="/api/vocabulary", tags=["vocabulary"])

# 联表取数列（v = vocabulary, a = articles）
_LIST_FIELDS = """
    v.id, v.annotation_id, v.article_id, v.word, v.lemma, v.phonetic,
    v.definition, v.sentence_context, v.review_status,
    v.created_at, v.updated_at, a.title AS article_title
"""

_SELECT_SQL = f"""
    SELECT {_LIST_FIELDS}
    FROM vocabulary v
    LEFT JOIN articles a ON a.id = v.article_id
"""


def _row_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "annotation_id": row["annotation_id"],
        "article_id": row["article_id"],
        "word": row["word"],
        "lemma": row["lemma"],
        "phonetic": row["phonetic"],
        "definition": row["definition"],
        "sentence_context": row["sentence_context"],
        "review_status": row["review_status"],
        "article_title": row["article_title"],
        "created_at": to_iso(row["created_at"]),
        "updated_at": to_iso(row["updated_at"]),
    }


def _build_filters(article_id: int | None, review_status: int | None) -> tuple[str, list]:
    """组装 WHERE 子句与参数（两端均可选，None 表示不过滤）。"""
    clauses, params = ["1 = 1"], []
    if article_id is not None:
        clauses.append("v.article_id = ?")
        params.append(article_id)
    if review_status is not None:
        clauses.append("v.review_status = ?")
        params.append(review_status)
    return " AND ".join(clauses), params


# ---------------------------------------------------------------------------
# GET /api/vocabulary/export/csv —— 先于 /{vocab_id} 声明，语义更清晰
# ---------------------------------------------------------------------------
@router.get("/export/csv")
def export_vocabulary_csv(
    article_id: int | None = Query(None, description="仅导出指定文章的生词"),
    review_status: int | None = Query(
        None, ge=0, le=2, description="仅导出指定掌握状态的生词：0-未掌握, 1-复习中, 2-已掌握"
    ),
):
    where, params = _build_filters(article_id, review_status)
    rows = fetch_all(
        f"{_SELECT_SQL} WHERE {where} ORDER BY v.created_at DESC, v.id DESC",
        params,
    )

    content = export_service.build_csv_bytes(rows)

    # data/exports/ 落一份时间戳备份（备份失败不阻断下载主流程）
    try:
        export_service.save_export_backup(content)
    except OSError:
        pass

    filename = f"vocabulary_{datetime.now().strftime('%Y%m%d')}.csv"
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# POST /api/vocabulary —— 直录生词（M8 无锚点兜底：同文章同词幂等）
# ---------------------------------------------------------------------------
@router.post("")
def create_vocabulary(payload: VocabularyCreateRequest):
    """不经批注表直录生词：划选内容无法锚定到段落时的「加入生词本」通道。

    幂等：同文章下同名生词已存在时直接返回既有条目（不重复插入）。
    """
    word = payload.word.strip()
    if not word:
        raise HTTPException(status_code=422, detail="生词内容为空。")

    article = fetch_one("SELECT id FROM articles WHERE id = ?", (payload.article_id,))
    if article is None:
        raise HTTPException(status_code=404, detail="文章不存在或已被删除。")

    existing = fetch_one(
        "SELECT id FROM vocabulary WHERE article_id = ? AND lower(word) = lower(?)",
        (payload.article_id, word),
    )
    if existing is not None:
        row = fetch_one(f"{_SELECT_SQL} WHERE v.id = ?", (existing["id"],))
        return success(data=_row_to_dict(row), message="Vocabulary already exists")

    # Sprint B：入库时自动填充词元原型（轻量词形还原，保守策略）
    new_id = execute(
        """
        INSERT INTO vocabulary (article_id, word, lemma, sentence_context, definition)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            payload.article_id,
            word,
            derive_lemma(word),
            payload.sentence_context.strip(),
            payload.definition.strip(),
        ),
    )
    row = fetch_one(f"{_SELECT_SQL} WHERE v.id = ?", (new_id,))
    return success(data=_row_to_dict(row), message="Vocabulary created")


# ---------------------------------------------------------------------------
# GET /api/vocabulary/lemmas —— 旧词复现词元集合（Sprint B · 功能 4）
# ---------------------------------------------------------------------------
@router.get("/lemmas")
def get_vocabulary_lemmas():
    """返回生词本中「未掌握 / 复习中」词汇的词形集合与释义摘要。

    供前端打开任意文章时扫描正文、为旧词加上复现虚线高亮：
    - lemma 集合含每个生词的词面小写与词元原型（lemma_variants）；
    - 已掌握（review_status = 2）的词汇不再参与复现刺激；
    - definition 摘要截断至 120 字符，控制响应体积。
    """
    rows = fetch_all(
        """
        SELECT word, lemma, definition, review_status
        FROM vocabulary
        WHERE review_status IN (0, 1)
        """
    )

    # 词形（小写）→ 释义摘要 与 原词展示 的映射；同词形多条取最新释义
    variants: dict[str, str] = {}
    for row in rows:
        gloss = (row["definition"] or "").strip()[:120]
        surface = (row["word"] or "").strip().lower()
        base = (row["lemma"] or "").strip().lower() or surface
        if surface:
            variants[surface] = gloss
        if base and base != surface:
            variants[base] = gloss
        # 补充该词经词形还原器能产生的全部变体（反向覆盖：词条存的是原型时
        # 也能命中正文里的屈折形式，如词条 "study" 命中文中 "studies"）
        for form in vocab_lemma_variants(surface):
            variants.setdefault(form, gloss)

    return success(data={"lemmas": sorted(variants.keys()), "glosses": variants})



# ---------------------------------------------------------------------------
# GET /api/vocabulary —— 分页列表
# ---------------------------------------------------------------------------
@router.get("")
def list_vocabulary(
    article_id: int | None = Query(None, description="按文章 ID 过滤"),
    review_status: int | None = Query(
        None, ge=0, le=2, description="按掌握状态过滤：0-未掌握, 1-复习中, 2-已掌握"
    ),
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    limit: int = Query(50, ge=1, le=200, description="每页数量"),
):
    where, params = _build_filters(article_id, review_status)

    total_row = fetch_one(f"SELECT COUNT(*) AS total FROM vocabulary v WHERE {where}", params)
    total = int(total_row["total"]) if total_row else 0

    offset = (page - 1) * limit
    rows = fetch_all(
        f"{_SELECT_SQL} WHERE {where} ORDER BY v.created_at DESC, v.id DESC LIMIT ? OFFSET ?",
        [*params, limit, offset],
    )
    return success(
        data={
            "total": total,
            "page": page,
            "limit": limit,
            "total_pages": max(1, math.ceil(total / limit)) if total else 1,
            "items": [_row_to_dict(row) for row in rows],
        }
    )


# ---------------------------------------------------------------------------
# PUT /api/vocabulary/{vocab_id} —— 更新释义笔记与掌握状态
# ---------------------------------------------------------------------------
@router.put("/{vocab_id}")
def update_vocabulary(vocab_id: int, payload: VocabularyUpdateRequest):
    row = fetch_one("SELECT id FROM vocabulary WHERE id = ?", (vocab_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="生词不存在或已被删除。")

    # 仅更新请求中显式提供的字段（Pydantic 校验器已保证至少提供一个）
    sets, params = [], []
    if payload.definition is not None:
        sets.append("definition = ?")
        params.append(payload.definition)
    if payload.review_status is not None:
        sets.append("review_status = ?")
        params.append(payload.review_status)
    sets.append("updated_at = CURRENT_TIMESTAMP")

    execute_returning_rowcount(
        f"UPDATE vocabulary SET {', '.join(sets)} WHERE id = ?",
        [*params, vocab_id],
    )

    updated = fetch_one(f"{_SELECT_SQL} WHERE v.id = ?", (vocab_id,))
    return success(data=_row_to_dict(updated), message="Vocabulary updated")
