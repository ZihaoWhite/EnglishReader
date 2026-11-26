"""URL 网页正文抓取与去噪（Milestone 1 / 杂志级图文排版升级）。

策略（PLAN.md 1.1 / 6.3）：
- requests 抓取 HTML：带 timeout、UA 伪装与有限次重试，任何网络异常
  都收敛为 FetchError，由路由层转换为前端友好的错误提示；
- 主引擎 trafilatura：业内成熟的正文去噪方案，自动剔除广告、导航、
  脚本、页眉页脚等冗余内容。本版改用其 XML 结构输出（bare_extraction
  output_format="xml"），保留正文核心插图 <graphic> 与结构化标签
  <head rend="h2/h3">、<quote>，实现图文并茂的杂志级排版；
- 降级引擎 readability-lxml + BeautifulSoup：trafilatura 置信度不足
  （返回 None）时启用，按文档顺序抽取 h2/h3/blockquote/p/img；
- 两级引擎均失败则抛出 ExtractionError，引导用户改用纯文本粘贴导入。

结构化输出（与 text_cleaner.parse_markdown 一致）：
    paragraphs = [
        {"index": 0, "type": "p", "text": "..."},
        {"index": 1, "type": "h2", "text": "..."},
        {"index": 2, "type": "img", "src": "https://...", "alt": "..."},
        ...
    ]
"""

from __future__ import annotations

import re
import time
from typing import Any

import requests
import trafilatura
from bs4 import BeautifulSoup, Tag
from readability import Document as ReadabilityDocument

from app.parsers import text_cleaner
from config import FETCH_MAX_RETRIES, FETCH_TIMEOUT, FETCH_USER_AGENT

# trafilatura 1.12.x 在 include_images 时 XML 树会把正文重复序列化一遍，
# 对（结构类型 + 规范化文本/图片地址）做首次出现去重即可稳健消除。
_DEDUP_KEY_MAX = 240


class FetchError(Exception):
    """网络抓取失败（超时 / 连接错误 / 非 2xx 响应）。"""


class ExtractionError(Exception):
    """抓取成功但无法提取出有效正文。"""


# ---------------------------------------------------------------------------
# 网络层
# ---------------------------------------------------------------------------
def fetch_html(url: str) -> str:
    """抓取 URL 返回 HTML 文本；带超时、UA 与有限重试。"""
    last_error: Exception | None = None
    for attempt in range(FETCH_MAX_RETRIES + 1):
        try:
            response = requests.get(
                url,
                timeout=FETCH_TIMEOUT,
                headers={
                    "User-Agent": FETCH_USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            response.raise_for_status()
            return _decode_response(response)
        except requests.RequestException as exc:  # 超时/连接/DNS/HTTP 错误统一捕获
            last_error = exc
            if attempt < FETCH_MAX_RETRIES:
                # 指数退避：1s, 2s, ...
                time.sleep(2 ** attempt)
    raise FetchError(f"无法抓取该网页：{last_error}") from last_error


def _decode_response(response: requests.Response) -> str:
    """按「HTTP 声明编码 > HTML meta 探测编码 > utf-8」解码响应体。

    requests 对未声明 charset 的 text/* 响应默认回退 ISO-8859-1，
    直接取 .text 会使非 ASCII 字符乱码，这里显式处理。
    """
    raw = response.content or b""
    encoding = (response.encoding or "").lower()
    if not encoding or encoding in ("iso-8859-1", "latin-1"):
        encoding = response.apparent_encoding or "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except (LookupError, TypeError):
        return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 正文提取层
# ---------------------------------------------------------------------------
def _dedup(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按（类型 + 文本/图片地址）首次出现去重，保持文档顺序。"""
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        key = str(item.get("src") or item.get("text") or "")[:_DEDUP_KEY_MAX]
        marker = (str(item.get("type") or "p"), key)
        if marker in seen:
            continue
        seen.add(marker)
        out.append(item)
    return out


def _xml_body_to_items(body: Any) -> list[dict[str, Any]]:
    """遍历 trafilatura XML body 树：head/quote/p/graphic → 富文本结构项。"""
    items: list[dict[str, Any]] = []
    for element in body:
        tag = (getattr(element, "tag", "") or "").lower()
        if tag == "head":
            rend = (element.get("rend") or "h2").lower()
            item_type = "h2" if rend in ("h1", "h2") else "h3"
            content = text_cleaner.normalize_text(element.text or "")
            if content:
                items.append({"type": item_type, "text": content})
        elif tag == "quote":
            content = text_cleaner.normalize_text(element.text or "")
            if content:
                items.append({"type": "blockquote", "text": content})
        elif tag == "graphic":
            src = (element.get("src") or "").strip()
            alt = (element.get("alt") or "").strip()
            if src:
                items.append({"type": "img", "text": "", "src": src, "alt": alt})
        else:
            # p 及其它块：行内 <graphic> 转为段后插图（itertext 收集全部含尾随文本）
            graphics = list(element) if hasattr(element, "__iter__") else []
            content = text_cleaner.normalize_text("".join(element.itertext()))
            if content:
                items.append({"type": "p", "text": content})
            for g in graphics:
                if (getattr(g, "tag", "") or "").lower() == "graphic":
                    src = (g.get("src") or "").strip()
                    alt = (g.get("alt") or "").strip()
                    if src:
                        items.append({"type": "img", "text": "", "src": src, "alt": alt})
    return _dedup(items)


def _extract_with_trafilatura(html: str, url: str) -> dict[str, Any] | None:
    """主引擎：trafilatura XML 结构提取（标题 + 图文正文）；失败返回 None。"""
    try:
        data = trafilatura.bare_extraction(
            html,
            url=url,
            with_metadata=True,
            include_comments=False,
            include_tables=False,
            include_images=True,
            include_links=False,
            include_formatting=False,
            favor_recall=True,
            output_format="xml",
        )
        if not isinstance(data, dict):
            return None

        title = (data.get("title") or "").strip()
        body = data.get("body")
        items = _xml_body_to_items(body) if body is not None else []

        if not items:
            # 极端页面结构：退回纯文本提取，保证至少有可读正文
            text = trafilatura.extract(
                html,
                url=url,
                include_comments=False,
                include_tables=False,
                include_images=False,
                include_links=False,
                favor_recall=True,
            )
            if not text or not text.strip():
                return None
            items = [
                {"type": "p", "text": p}
                for p in text_cleaner.split_paragraphs(text_cleaner.normalize_text(text))
            ]

        if not items:
            return None
        return {"title": title, "paragraphs": items}
    except Exception:
        # trafilatura 对畸形页面可能抛出各类解析异常，静默降级
        return None


def _extract_with_readability(html: str) -> dict[str, Any] | None:
    """降级引擎：readability-lxml 定位正文子树，按文档顺序抽取富文本结构。"""
    try:
        doc = ReadabilityDocument(html)
        title = (doc.short_title() or "").strip()
        summary_html = doc.summary(html_partial=True)
        soup = BeautifulSoup(summary_html, "html.parser")

        items: list[dict[str, Any]] = []
        for child in soup.find_all(True, recursive=False):
            if isinstance(child, Tag):
                items.extend(text_cleaner.extract_html_blocks(str(child)))

        # 正文子树没有独立块级结构时，整体文本兜底切分
        if not items:
            whole = text_cleaner.normalize_text(soup.get_text("\n", strip=True))
            items = [{"type": "p", "text": p} for p in text_cleaner.split_paragraphs(whole)]

        items = _dedup(items)
        if not items:
            return None
        return {"title": title, "paragraphs": items}
    except Exception:
        return None


def extract_from_url(url: str) -> dict[str, Any]:
    """完整流水线：抓取 HTML → 双引擎去噪 → 统一富文本结构。

    返回：
        {
            "title": str,               # 可能为空字符串，由路由层兜底
            "source_url": str,
            "paragraphs": [...],        # 富文本结构项（p/h2/h3/blockquote/img）
            "word_count": int,
        }

    异常：
        FetchError      网络层失败
        ExtractionError 正文提取失败（两级引擎均无有效输出）
    """
    html = fetch_html(url)

    result = _extract_with_trafilatura(html, url)
    if result is None:
        result = _extract_with_readability(html)
    if result is None:
        raise ExtractionError(
            "该页面结构过于特殊，无法自动提取正文，请改用「纯文本 / Markdown」方式粘贴导入。"
        )

    payload = text_cleaner.build_payload(result["paragraphs"])
    if not payload["paragraphs"]:
        raise ExtractionError(
            "该页面结构过于特殊，无法自动提取正文，请改用「纯文本 / Markdown」方式粘贴导入。"
        )
    return {
        "title": result["title"],
        "source_url": url,
        "paragraphs": payload["paragraphs"],
        "word_count": payload["word_count"],
    }
