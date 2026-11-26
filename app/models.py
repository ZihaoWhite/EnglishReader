"""Pydantic Schema 模型：请求体校验与统一响应封装（PLAN.md 第 4 节）。

统一响应结构：
    {"code": 200, "message": "success", "data": {...}}
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, HttpUrl, model_validator


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------
class ArticleImportRequest(BaseModel):
    """POST /api/articles/import 请求体。

    type = "url"      → 必须提供 url，content 忽略；
    type = "text"     → 必须提供 content（纯文本）；
    type = "markdown" → 必须提供 content（Markdown 源码）。
    """

    type: Literal["url", "text", "markdown"] = Field(..., description="导入来源类型")
    url: Optional[HttpUrl] = Field(None, description="type=url 时的目标网页地址")
    title: Optional[str] = Field(None, max_length=300, description="可选自定义标题")
    content: Optional[str] = Field(None, description="type=text/markdown 时的原始内容")

    @model_validator(mode="after")
    def validate_source(self) -> "ArticleImportRequest":
        if self.type == "url" and not self.url:
            raise ValueError("type 为 url 时必须提供 url 字段")
        if self.type in ("text", "markdown") and not (self.content or "").strip():
            raise ValueError("type 为 text/markdown 时必须提供非空 content 字段")
        return self


class AnnotationCreateRequest(BaseModel):
    """POST /api/annotations 请求体（PLAN.md 4.2）。

    坐标系：paragraph_index 为段落 0-based 索引；start_offset / end_offset
    为选中文本在「段落纯文本」中的字符偏移（含头不含尾）。
    """

    article_id: int = Field(..., description="所属文章 ID")
    highlight_type: Literal["vocab", "complex_sentence", "good_sentence"] = Field(
        ..., description="高亮类型：vocab=黄色生词 / complex_sentence=绿色长难句 / good_sentence=蓝色好句"
    )
    paragraph_index: int = Field(..., ge=0, description="段落索引 (0-based)")
    start_offset: int = Field(..., ge=0, description="段落内起始字符偏移（包含）")
    end_offset: int = Field(..., gt=0, description="段落内结束字符偏移（不包含）")
    selected_text: str = Field(..., min_length=1, max_length=2000, description="选中的文本片段")
    context_prefix: str = Field("", max_length=100, description="选区前 15 字符（DOM 漂移校验）")
    context_suffix: str = Field("", max_length=100, description="选区后 15 字符（DOM 漂移校验）")
    note_content: str = Field("", max_length=5000, description="侧边栏批注内容")

    @model_validator(mode="after")
    def validate_range(self) -> "AnnotationCreateRequest":
        if self.start_offset >= self.end_offset:
            raise ValueError("start_offset 必须小于 end_offset")
        return self


class AnnotationUpdateRequest(BaseModel):
    """PUT /api/annotations/{id} 请求体：更新批注笔记。"""

    note_content: str = Field(..., max_length=5000, description="更新后的批注内容")


class VocabularyUpdateRequest(BaseModel):
    """PUT /api/vocabulary/{id} 请求体：更新释义笔记与掌握状态。"""

    definition: Optional[str] = Field(None, max_length=2000, description="生词释义 / 笔记")
    review_status: Optional[int] = Field(
        None, ge=0, le=2, description="掌握状态：0-未掌握, 1-复习中, 2-已掌握"
    )

    @model_validator(mode="after")
    def require_any_field(self) -> "VocabularyUpdateRequest":
        if self.definition is None and self.review_status is None:
            raise ValueError("至少需要提供 definition 或 review_status 之一")
        return self


class VocabularyCreateRequest(BaseModel):
    """POST /api/vocabulary 请求体（M8：无锚点直录生词）。

    用于划选内容未能锚定到正文段落（标题 / 特殊排版 / 译文区）时的
    「加入生词本」兜底通道：不经过批注表，annotation_id 恒为空。
    """

    article_id: int = Field(..., ge=1, description="所属文章 ID")
    word: str = Field(..., min_length=1, max_length=80, description="生词原文")
    sentence_context: str = Field("", max_length=1000, description="上下文（无锚点时可用选区原文代替）")
    definition: str = Field("", max_length=2000, description="释义（可自动带入划词翻译结果）")


class LogReadingRequest(BaseModel):
    """POST /api/stats/log-reading 请求体。"""

    words_count: int = Field(..., ge=1, le=100000, description="本次阅读词数")


class AIAnalyzeRequest(BaseModel):
    """POST /api/ai/analyze-sentence 请求体。"""

    sentence: str = Field(..., min_length=1, max_length=4000, description="待分析的英文句子")
    annotation_id: Optional[int] = Field(None, description="可选：关联批注 ID，成功后缓存分析结果")


class TranslateBatchRequest(BaseModel):
    """POST /api/translate/batch 请求体（M7 双语排版段落级批量互译）。"""

    items: list[str] = Field(
        ..., min_length=1, max_length=200, description="待翻译文本条目（段落级，保持顺序）"
    )
    direction: Literal["en2zh", "zh2en"] = Field("en2zh", description="翻译方向：en2zh | zh2en")


class TranslateTextRequest(BaseModel):
    """POST /api/translate/text 请求体（M7 划词即时互译）。"""

    text: str = Field(..., min_length=1, max_length=4000, description="划选的单词 / 短语 / 句子")
    direction: Literal["en2zh", "zh2en"] = Field("en2zh", description="翻译方向：en2zh | zh2en")


# ---------------------------------------------------------------------------
# 统一响应封装
# ---------------------------------------------------------------------------
def success(data: Any = None, message: str = "success", code: int = 200) -> dict[str, Any]:
    """构造 PLAN.md 第 4 节定义的统一响应信封。"""
    return {"code": code, "message": message, "data": data}


def to_iso(value: str | None) -> str | None:
    """SQLite CURRENT_TIMESTAMP ('YYYY-MM-DD HH:MM:SS') → ISO8601 UTC 字符串。"""
    if not value:
        return None
    try:
        dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z")
    except ValueError:
        return value


def parse_ai_json(raw: str | None) -> dict[str, Any] | None:
    """annotations.ai_analysis_json → 结构化 dict；空或非法时返回 None（M3）。

    供批注详情下发缓存的分析结果，前端可零请求直接渲染 AI 拆解面板。
    """
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) and data else None
