"""纯文本 / Markdown 预处理、分段与英文词数统计（杂志级富文本升级版）。

职责（PLAN.md 1.1 / Milestone 1 / 体验大升级）：
- normalize_text：统一换行符、空白字符，剔除复制粘贴带来的杂质；
- split_paragraphs：将文本切分为规范段落数组（保留段落顺序与索引）；
- count_words：英文词数统计（以空白符及标点切分，连字符/撇号复合词计 1 词）；
- parse_plain_text / parse_markdown：两种来源的入口，输出统一富文本结构：
  {"paragraphs": [{"index": 0, "type": "p", "text": "..."}], "word_count": N}
  type 取值："p" 正文段落 | "h2"/"h3" 小节标题 | "blockquote" 引用块 | "img" 插图
  （旧版数据仅含 {"index","text"}，前端按缺省 type="p" 兼容渲染）；
- build_payload：组装统一结构，接受 str 或 dict 混合输入，img 项不计入词数。
"""

from __future__ import annotations

import re
from typing import Any

import markdown as markdown_lib
from bs4 import BeautifulSoup
from bs4.element import Tag

# 复合词正则：don't / well-known / Cooperate1950s 之类的连续词元记 1 词，
# 其余以空白符及标点自然切分。
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")

# Markdown 顶级标题（用于自动抽取文章标题）
_MD_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)

# 图片来源黑名单：明显的装饰图 / 图标 / 广告像素不进入正文插图。
# 注意：仅在分隔符边界处匹配，避免误伤 "upload." / "download-" 等正常词根
_IMG_BAD_RE = re.compile(
    r"(?:^|[/_.\-])(?:ads?|logo|icon|sprite|avatar|badge|banner|pixel|spacer|blank)(?:[/_.\-]|$)",
    re.IGNORECASE,
)

# 正文插图的最小合理宽度（px，无 width 属性时不据此过滤）
_MIN_IMG_WIDTH = 200

# 允许进入正文的结构化类型
_VALID_TYPES = ("p", "h2", "h3", "blockquote", "img")


def normalize_text(raw: str) -> str:
    """规范化原始文本：换行符、不可见空白、行尾空格。"""
    if raw is None:
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ")          # 不换行空格
    text = text.replace("\u200b", "")           # 零宽空格
    text = text.replace("\t", " ")
    # 去除每行首尾空白，避免段落内出现杂散缩进
    text = "\n".join(line.strip() for line in text.split("\n"))
    return text.strip()


def count_words(text: str) -> int:
    """英文词数统计：以空白符及标点切分，复合词（'、-）计 1 词。"""
    if not text:
        return 0
    return len(_WORD_RE.findall(text))


def split_paragraphs(text: str) -> list[str]:
    """将规范化后的文本切分为段落列表。

    策略：
    1. 优先以空行（一个或多个空行）作为段落分隔；
    2. 若整篇没有任何空行、却存在多个单换行（常见于纯文本粘贴的硬换行），
       则退化为按单换行切分；
    3. 段落内部的零散换行折叠为空格；
    4. 过滤空段落与超短噪声行。
    """
    if not text:
        return []

    if "\n\n" in text:
        blocks = re.split(r"\n{2,}", text)
    elif text.count("\n") >= 1:
        blocks = text.split("\n")
    else:
        blocks = [text]

    paragraphs: list[str] = []
    for block in blocks:
        # 段落内部换行折叠为单个空格
        merged = re.sub(r"\s*\n\s*", " ", block).strip()
        merged = re.sub(r"[ \t]{2,}", " ", merged)
        if merged:
            paragraphs.append(merged)
    return paragraphs


def parse_plain_text(raw: str) -> dict[str, Any]:
    """解析纯文本：返回统一结构 {"paragraphs": [...], "word_count": N}。"""
    text = normalize_text(raw)
    paragraphs = split_paragraphs(text)
    return build_payload(paragraphs)


# ---------------------------------------------------------------------------
# 富文本结构（体验大升级）：标题 / 引用块 / 插图 与正文一起按文档顺序输出
# ---------------------------------------------------------------------------
def _img_acceptable(img: Tag) -> bool:
    """判断 <img> 是否值得保留为正文核心插图（过滤图标 / 装饰 / 广告像素）。"""
    src = (img.get("src") or img.get("data-src") or "").strip()
    if not src or src.startswith("data:"):
        return False
    if _IMG_BAD_RE.search(src):
        return False
    try:
        width = int(str(img.get("width") or "0").rstrip("px"))
        if 0 < width < _MIN_IMG_WIDTH:
            return False
    except (TypeError, ValueError):
        pass
    return True


def _img_payload(img: Tag) -> dict[str, Any] | None:
    """将 <img> 转为 img 结构项；不符合条件返回 None。"""
    src = (img.get("src") or img.get("data-src") or "").strip()
    if not _img_acceptable(img):
        return None
    return {"type": "img", "text": "", "src": src, "alt": (img.get("alt") or "").strip()}


def _tag_type(name: str) -> str | None:
    """HTML 标签 → 结构类型映射；不构成独立结构项的返回 None。"""
    name = (name or "").lower()
    if name == "h2":
        return "h2"
    if name in ("h3", "h4", "h5", "h6"):
        return "h3"
    if name == "blockquote":
        return "blockquote"
    return None


def _emit_block(element: Tag, out: list[dict[str, Any]], skip_h1: Tag | None = None) -> None:
    """按文档顺序递归抽取块级结构（h2/h3/blockquote/img/p），保持阅读顺序。"""
    name = (element.name or "").lower()

    if element is skip_h1:
        return
    if name == "img":
        item = _img_payload(element)
        if item:
            out.append(item)
        return

    struct_type = _tag_type(name)
    if struct_type:
        content = normalize_text(element.get_text(" ", strip=True))
        content = re.sub(r"[ \t]{2,}", " ", content)
        if content:
            out.append({"type": struct_type, "text": content})
        return

    if name == "p":
        # 段内行内插图：正文取纯文本，插图以 figure 形式紧随该段之后
        images = element.find_all("img")
        text = normalize_text(element.get_text(" ", strip=True))
        text = re.sub(r"[ \t]{2,}", " ", text)
        if text:
            out.append({"type": "p", "text": text})
        for img in images:
            item = _img_payload(img)
            if item:
                out.append(item)
        return

    # 容器节点（div / section / article / figure 等）：下钻保持顺序
    for child in element.find_all(True, recursive=False):
        if isinstance(child, Tag):
            _emit_block(child, out, skip_h1)


def extract_html_blocks(html: str, skip_first_h1: bool = False) -> list[dict[str, Any]]:
    """将已渲染的 HTML 按文档顺序抽取为富文本结构项（供降级引擎复用）。"""
    soup = BeautifulSoup(html, "html.parser")
    first_h1 = soup.find("h1") if skip_first_h1 else None
    items: list[dict[str, Any]] = []
    for child in soup.find_all(True, recursive=False):
        if isinstance(child, Tag):
            _emit_block(child, items, skip_h1=first_h1)
    return items


def parse_markdown(raw: str) -> dict[str, Any]:
    """解析 Markdown：渲染为 HTML 后按文档顺序抽取富文本结构。

    借助 python-markdown + BeautifulSoup，天然剔除 #、**、`、链接语法等
    标记符号；`##`/`###` 转为小节标题，`>` 转为引用块，`![alt](src)`
    转为核心插图。首个一级标题（#）仅用作文章标题，不进入正文段落。
    """
    text = normalize_text(raw)
    if not text:
        return build_payload([])

    html = markdown_lib.markdown(text, extensions=["extra", "nl2br"])
    items = extract_html_blocks(html, skip_first_h1=True)

    # 渲染后无任何块级元素（例如只有行内文本），整体作为单段兜底
    if not items:
        fallback = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
        if fallback:
            items = [{"type": "p", "text": fallback}]

    return build_payload(items)


def extract_markdown_title(raw: str) -> str:
    """从 Markdown 源码中提取首个一级标题作为候选文章标题。"""
    match = _MD_H1_RE.search(raw or "")
    if match:
        return match.group(1).strip()
    return ""


def build_payload(items: list[Any]) -> dict[str, Any]:
    """组装统一结构：带索引的富文本数组 + 全文词数。

    接受 str（纯段落文本，视作 "p"）或 dict（{"type","text","src","alt"}）
    混合输入；img 项不携带正文文本、不计入词数；空文本/非法类型被静默过滤。
    """
    normalized: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            text = item.strip()
            if text:
                normalized.append({"type": "p", "text": text})
            continue
        if not isinstance(item, dict):
            continue
        item_type = (item.get("type") or "p").strip()
        if item_type not in _VALID_TYPES:
            item_type = "p"
        if item_type == "img":
            src = (item.get("src") or "").strip()
            if src:
                normalized.append({
                    "type": "img",
                    "text": "",
                    "src": src,
                    "alt": (item.get("alt") or "").strip(),
                })
            continue
        text = (item.get("text") or "").strip()
        if text:
            normalized.append({"type": item_type, "text": text})

    payload = [{"index": i, **item} for i, item in enumerate(normalized)]
    word_count = sum(count_words(p.get("text") or "") for p in payload)
    return {"paragraphs": payload, "word_count": word_count}


def derive_default_title(paragraphs: list[Any]) -> str:
    """未提供标题时，用首个正文段落开头生成默认标题（截断至 80 字符）。

    兼容 list[str] 与富文本 list[dict]（跳过标题 / 引用 / 插图项）。
    """
    for paragraph in paragraphs:
        text = paragraph if isinstance(paragraph, str) else (
            (paragraph.get("text") or "") if paragraph.get("type", "p") == "p" else ""
        )
        candidate = (text or "").strip()
        if candidate:
            if len(candidate) > 80:
                candidate = candidate[:80].rstrip() + "…"
            return candidate
    return "Untitled Article"
