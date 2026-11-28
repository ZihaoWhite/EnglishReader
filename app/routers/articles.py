"""文章管理接口：导入（URL 去噪 / 纯文本 / Markdown / 本地文件）、列表、详情、删除。

接口契约见 PLAN.md 4.1；所有响应经 models.success() 统一封装。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, UploadFile, File

from app.database import execute, execute_returning_rowcount, fetch_all, fetch_one
from app.models import ArticleImportRequest, parse_ai_json, success, to_iso
from app.parsers import extractor, text_cleaner
from app.parsers.doc_parser import DocParseError, parse_doc

router = APIRouter(prefix="/api/articles", tags=["articles"])

_TABLE = "articles"


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
def _parse_paragraphs(raw_json: str) -> list[dict[str, Any]]:
    """将库中的 parsed_paragraphs JSON 字符串还原为段落数组。"""
    try:
        data = json.loads(raw_json)
        return data if isinstance(data, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def _summary_row(row) -> dict[str, Any]:
    """文章列表项：不含正文，保持列表轻量。"""
    return {
        "id": row["id"],
        "title": row["title"],
        "source_url": row["source_url"],
        "original_format": row["original_format"],
        "word_count": row["word_count"],
        "created_at": to_iso(row["created_at"]),
    }


# ---------------------------------------------------------------------------
# POST /api/articles/import —— 导入文章
# ---------------------------------------------------------------------------
@router.post("/import")
def import_article(payload: ArticleImportRequest):
    import_type = payload.type

    # ---- 1. 按来源类型获取原始内容与段落 ----
    if import_type == "url":
        url = str(payload.url)
        try:
            extracted = extractor.extract_from_url(url)
        except extractor.FetchError as exc:
            # 网络层失败：友好提示并引导降级为粘贴导入（PLAN.md 6.3）
            raise HTTPException(
                status_code=422,
                detail=f"{exc} 您可以稍后重试，或改用「纯文本 / Markdown」粘贴导入。",
            ) from exc
        except extractor.ExtractionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        title = (payload.title or extracted["title"] or "").strip() or "Untitled Article"
        raw_content = f"url:{url}"  # 原始 HTML 不落库，节省空间；记录来源即可
        paragraphs = extracted["paragraphs"]
        word_count = extracted["word_count"]
        source_url = extracted["source_url"]
    else:
        raw_content = payload.content or ""
        if import_type == "markdown":
            parsed = text_cleaner.parse_markdown(raw_content)
        else:
            parsed = text_cleaner.parse_plain_text(raw_content)

        paragraphs = parsed["paragraphs"]
        word_count = parsed["word_count"]
        if not paragraphs:
            raise HTTPException(status_code=422, detail="未能从内容中解析出任何段落，请检查输入内容。")

        # 标题优先级：用户输入 > Markdown 一级标题 > 首段截断
        auto_title = ""
        if import_type == "markdown":
            auto_title = text_cleaner.extract_markdown_title(raw_content)
        title = (payload.title or auto_title or "").strip() or text_cleaner.derive_default_title(
            [p["text"] for p in paragraphs]
        )
        source_url = ""

    if word_count <= 0:
        raise HTTPException(status_code=422, detail="解析结果中没有可阅读的英文内容。")

    # ---- 2. 落库 ----
    new_id = execute(
        f"""
        INSERT INTO {_TABLE} (title, source_url, original_format, raw_content,
                              parsed_paragraphs, word_count)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            title,
            source_url,
            {"url": "url", "text": "plain_text", "markdown": "markdown"}[import_type],
            raw_content,
            json.dumps(paragraphs, ensure_ascii=False),
            word_count,
        ),
    )

    row = fetch_one(f"SELECT * FROM {_TABLE} WHERE id = ?", (new_id,))
    return success(
        data={
            "id": row["id"],
            "title": row["title"],
            "word_count": row["word_count"],
            "source_url": row["source_url"],
            "paragraphs": _parse_paragraphs(row["parsed_paragraphs"]),
            "created_at": to_iso(row["created_at"]),
        },
        message="Article imported successfully",
    )


# ---------------------------------------------------------------------------
# POST /api/articles/import-file —— 本地文件上传导入（Sprint A · 功能 2）
# ---------------------------------------------------------------------------
# 支持的扩展名与单文件大小上限（20MB 足够覆盖大部头 EPUB 与文献 PDF）
_ALLOWED_EXTS = {".epub", ".pdf", ".txt", ".md", ".markdown"}
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# 扩展名 → articles.original_format 取值映射
_EXT_FORMAT = {
    ".pdf": "pdf",
    ".epub": "epub",
    ".txt": "plain_text",
    ".md": "markdown",
    ".markdown": "markdown",
}


def _import_payload_to_response(new_id: int, message: str):
    """按文章 ID 组装与 import_article 一致的响应（复用同一落库/读取逻辑）。"""
    row = fetch_one(f"SELECT * FROM {_TABLE} WHERE id = ?", (new_id,))
    return success(
        data={
            "id": row["id"],
            "title": row["title"],
            "word_count": row["word_count"],
            "source_url": row["source_url"],
            "paragraphs": _parse_paragraphs(row["parsed_paragraphs"]),
            "created_at": to_iso(row["created_at"]),
        },
        message=message,
    )


@router.post("/import-file")
async def import_file_article(
    file: UploadFile = File(..., description="本地文档：.epub / .pdf / .txt / .md"),
    title: str | None = None,
):
    """上传本地文档并解析入库。

    - PDF：PyMuPDF 按阅读顺序提取段落，智能合并断行，过滤页眉页脚页码；
    - EPUB：ebooklib 提取书名与各章节正文，保留 h2/h3 小节标题；
    - TXT / MD：直接复用现有 text_cleaner 解析管道。
    全程纯内存解析（BytesIO），不落任何临时文件、零绝对路径、零残留。
    """
    filename = file.filename or ""
    ext = Path(filename).suffix.lower()
    if ext not in _ALLOWED_EXTS:
        allowed = ", ".join(sorted(_ALLOWED_EXTS))
        raise HTTPException(
            status_code=422,
            detail=f"不支持的文件类型「{ext or filename}」。支持：{allowed}",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="上传文件为空，请重新选择。")
    if len(data) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=422,
            detail=f"文件过大（{len(data) // (1024 * 1024)} MB），上限 20 MB。",
        )

    original_format = _EXT_FORMAT[ext]

    try:
        if ext in (".pdf", ".epub"):
            parsed = parse_doc(filename, data)
            paragraphs = parsed["paragraphs"]
            word_count = parsed["word_count"]
            auto_title = parsed.get("title") or ""
            raw_content = f"file:{filename}"   # 原始文档二进制不落库，仅记录来源文件名
        else:
            # TXT / MD：按 UTF-8 解码（容错 GBK 等本地编码），复用现有管道
            text = None
            for encoding in ("utf-8", "utf-8-sig", "gb18030"):
                try:
                    text = data.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                text = data.decode("utf-8", errors="replace")

            if ext == ".md" or ext == ".markdown":
                parsed = text_cleaner.parse_markdown(text)
                auto_title = text_cleaner.extract_markdown_title(text)
            else:
                parsed = text_cleaner.parse_plain_text(text)
                auto_title = ""
            paragraphs = parsed["paragraphs"]
            word_count = parsed["word_count"]
            raw_content = text
    except DocParseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:   # 解析器未预期异常：统一兜底为 422，不泄露堆栈
        raise HTTPException(status_code=422, detail=f"文档解析失败：{exc}") from exc

    if not paragraphs or word_count <= 0:
        raise HTTPException(status_code=422, detail="未能从文件中解析出任何可阅读内容，请确认文件未损坏。")

    final_title = (title or "").strip() or (auto_title or "").strip() or (
        Path(filename).stem or "Untitled Document"
    )
    final_title = final_title[:300]

    new_id = execute(
        f"""
        INSERT INTO {_TABLE} (title, source_url, original_format, raw_content,
                              parsed_paragraphs, word_count)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            final_title,
            "",   # 本地文件无来源 URL
            original_format,
            raw_content,
            json.dumps(paragraphs, ensure_ascii=False),
            word_count,
        ),
    )
    return _import_payload_to_response(new_id, "Article imported from file")


# ---------------------------------------------------------------------------
# GET /api/articles —— 文章列表（分页摘要）
# ---------------------------------------------------------------------------
@router.get("")
def list_articles(
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    limit: int = Query(20, ge=1, le=100, description="每页数量"),
):
    total_row = fetch_one(f"SELECT COUNT(*) AS total FROM {_TABLE}")
    total = int(total_row["total"]) if total_row else 0

    offset = (page - 1) * limit
    rows = fetch_all(
        f"SELECT * FROM {_TABLE} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return success(
        data={
            "total": total,
            "page": page,
            "limit": limit,
            "total_pages": max(1, math.ceil(total / limit)) if total else 1,
            "items": [_summary_row(row) for row in rows],
        }
    )


# ---------------------------------------------------------------------------
# GET /api/articles/{article_id} —— 文章详情（段落 + 批注）
# ---------------------------------------------------------------------------
@router.get("/{article_id}")
def get_article(article_id: int):
    row = fetch_one(f"SELECT * FROM {_TABLE} WHERE id = ?", (article_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="文章不存在或已被删除。")

    annotation_rows = fetch_all(
        "SELECT * FROM annotations WHERE article_id = ? ORDER BY paragraph_index, start_offset",
        (article_id,),
    )
    annotations = [
        {
            "id": a["id"],
            "article_id": a["article_id"],
            "highlight_type": a["highlight_type"],
            "paragraph_index": a["paragraph_index"],
            "start_offset": a["start_offset"],
            "end_offset": a["end_offset"],
            "selected_text": a["selected_text"],
            "context_prefix": a["context_prefix"],
            "context_suffix": a["context_suffix"],
            "note_content": a["note_content"],
            "ai_analysis": parse_ai_json(a["ai_analysis_json"]),  # M3：缓存的 AI 拆解结果
            "created_at": to_iso(a["created_at"]),
        }
        for a in annotation_rows
    ]

    return success(
        data={
            "id": row["id"],
            "title": row["title"],
            "source_url": row["source_url"],
            "original_format": row["original_format"],
            "word_count": row["word_count"],
            "paragraphs": _parse_paragraphs(row["parsed_paragraphs"]),
            "annotations": annotations,  # Milestone 1 阶段恒为空数组，M2 接入
            "created_at": to_iso(row["created_at"]),
            "updated_at": to_iso(row["updated_at"]),
        }
    )


# ---------------------------------------------------------------------------
# DELETE /api/articles/{article_id} —— 删除文章（级联删除高亮与生词）
# ---------------------------------------------------------------------------
@router.delete("/{article_id}")
def delete_article(article_id: int):
    row = fetch_one(f"SELECT id FROM {_TABLE} WHERE id = ?", (article_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="文章不存在或已被删除。")

    # annotations / vocabulary 通过 ON DELETE CASCADE 自动级联清理
    affected = execute_returning_rowcount(
        f"DELETE FROM {_TABLE} WHERE id = ?",
        (article_id,),
    )
    return success(data={"id": article_id, "deleted": affected > 0}, message="Article deleted")
