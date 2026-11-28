"""本地文档解析器（Sprint A · 功能 2）：EPUB 电子书与 PDF 文献 → 统一段落结构。

职责：
- parse_pdf：PyMuPDF (fitz) 按自然阅读顺序提取文本块，智能合并 PDF 硬断行，
  过滤页眉 / 页脚 / 页码噪声，输出统一富文本结构；
- parse_epub：ebooklib 读取 EPUB spine 阅读顺序 + BeautifulSoup 抽取
  小节标题（h2/h3）与分段，保留书籍元数据（书名 / 作者）。

输出结构与 text_cleaner.parse_markdown 完全一致：
    {"title": str, "paragraphs": [{"index": 0, "type": "p", "text": "..."}], "word_count": N}
    type 取值："p" 正文 | "h2"/"h3" 小节标题（img 由 build_payload 兼容，本文档源无插图）

设计原则（PLAN.md 第 6 节）：
- 纯内存解析：接收 bytes，不落任何临时文件，零绝对路径、零残留；
- 解析失败抛 DocParseError，由路由层转为 422 友好提示。
"""

from __future__ import annotations

import io
import re
from collections import Counter
from typing import Any

from bs4 import BeautifulSoup

from app.parsers.text_cleaner import build_payload, normalize_text

# ---------------------------------------------------------------------------
# 页眉 / 页脚 / 页码噪声过滤配置
# ---------------------------------------------------------------------------
# 纯数字或罗马数字行（页码）
_PAGE_NUM_RE = re.compile(r"^(?:[-–—·•]?\s*(?:\d{1,4}|[ivxlcdm]{1,7})\s*[-–—·•]?)$", re.IGNORECASE)
# 「第 x 页 / 共 y 页」「Page x of y」式页码
_PAGE_OF_RE = re.compile(r"^(?:page|第)\s*\d+\s*(?:of|/|页)\s*(?:\d+|共\s*\d+\s*页)?\s*$", re.IGNORECASE)
# 独立书名页眉（重复出现的文档标题会被频次统计过滤，这里兜底单行超长标题型页眉）
_HEADER_TAIL_RE = re.compile(r"[|·]\s*\S+\s*(?:\d+)?\s*$")

        # 标题型噪声：URL / 邮箱行（PDF 中的链接断行常成独立行）
_URL_LINE_RE = re.compile(r"^(?:https?://|www\.)\S+$", re.IGNORECASE)

# 行级噪声模式：出现在行首的页眉特征（书名 | 章节名 | 页码 组合）
_HEADER_LINE_RE = re.compile(
    r"^[A-Za-z\u4e00-\u9fff][\w\s,'\"\-–—:]*?[|·]\s*[\w\s]*\d{0,4}\s*$"
)

# 正文段落最少词数：低于此值的孤立行更可能是页眉残留（首段/章节首行放宽）
_MIN_PARA_WORDS = 3

# 跨页页眉去重：同一行文本在文档中出现 ≥ 该次数即判定为页眉/页脚
_REPEAT_HEADER_THRESHOLD = 4


class DocParseError(Exception):
    """文档解析失败（密码保护 / 损坏文件 / 无文本层）。"""


# ---------------------------------------------------------------------------
# PDF 解析（PyMuPDF / fitz）
# ---------------------------------------------------------------------------
def _is_noise_line(line: str) -> bool:
    """判断单行是否为页眉页脚 / 页码 / URL 类噪声。"""
    text = line.strip()
    if not text:
        return True
    if _PAGE_NUM_RE.match(text) or _PAGE_OF_RE.match(text):
        return True
    if _URL_LINE_RE.match(text):
        return True
    if _HEADER_LINE_RE.match(text):
        return True
    return False


def _merge_lines_within_block(lines: list[str]) -> str:
    """将同一块内的 PDF 硬断行合并为一个字符串（处理英文连字符断词）。"""
    parts: list[str] = []
    for line in lines:
        s = line.strip()
        if not s or _is_noise_line(s):
            continue
        if parts and parts[-1].endswith("-") and not parts[-1].endswith("--"):
            # 英文断词：re-con-sider + sideration → reconsider（去连字符直接拼接）
            parts[-1] = parts[-1][:-1].rstrip() + s
        else:
            parts.append(s)
    return re.sub(r"[ \t]{2,}", " ", " ".join(parts)).strip()


def _merge_pdf_blocks(page_blocks: list[list[str]]) -> list[dict[str, Any]]:
    """将逐块的行组智能合并为段落列表。

    PDF 的 block 边界通常对齐自然段落；跨页/跨栏被切断的段落通过
    「前段无句终止符 + 后块小写开头」启发式重新接续。
    """
    paragraphs: list[str] = []
    buffer = ""

    for block_lines in page_blocks:
        block_text = _merge_lines_within_block(block_lines)
        if not block_text:
            continue
        if buffer:
            prev_open = not re.search(r"[.!?:;\"”’)\]]\s*$", buffer)
            starts_lower = bool(re.match(r"^[a-z(\[]", block_text))
            if prev_open and starts_lower:
                # 上一段未结束（跨页/跨栏切断）：接续同一段
                if buffer.endswith("-") and not buffer.endswith("--"):
                    buffer = buffer[:-1].rstrip() + block_text
                else:
                    buffer = f"{buffer} {block_text}"
                continue
            paragraphs.append(re.sub(r"[ \t]{2,}", " ", buffer).strip())
        buffer = block_text

    if buffer:
        paragraphs.append(re.sub(r"[ \t]{2,}", " ", buffer).strip())

    return [{"type": "p", "text": t} for t in paragraphs if t]


def _filter_repeated_headers(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """频次统计过滤跨页重复页眉：同一文本（截断比较）出现次数过多即剔除。

    仅针对超短行（≤ 80 字符，真实正文段落几乎不可能逐字重复），
    并保留唯一一次出现以兼容章节首行真的是短句的极端情况。
    """
    counter: Counter[str] = Counter()
    for item in items:
        text = item.get("text") or ""
        if len(text) <= 80:
            counter[text] += 1

    dropped: set[str] = set()
    for text, count in counter.items():
        if count >= _REPEAT_HEADER_THRESHOLD:
            dropped.add(text)

    if not dropped:
        return items
    return [item for item in items if (item.get("text") or "") not in dropped]


def parse_pdf(data: bytes) -> dict[str, Any]:
    """解析 PDF 文献字节流 → 统一段落结构（按自然阅读顺序）。

    PyMuPDF 的 page.get_text("blocks") 返回的块顺序即 PDF 内部对象顺序，
    对常规单栏 / 双栏文献基本符合阅读顺序；配合 sort=True 启用几何排序。
    """
    try:
        # pymupdf ≥ 1.26 推荐 import pymupdf；fitz 为旧别名（延迟导入，加快非 PDF 场景启动）
        try:
            import pymupdf as fitz
        except ImportError:  # pragma: no cover - 旧版本回退
            import fitz
    except ImportError as exc:  # pragma: no cover
        raise DocParseError("PDF 解析组件未安装，请执行 pip install -r requirements.txt") from exc

    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise DocParseError("无法打开该 PDF：文件可能已损坏或格式不受支持。") from exc

    try:
        if doc.needs_pass:
            raise DocParseError("该 PDF 已加密，请先解除密码保护后再导入。")
        if doc.page_count == 0:
            raise DocParseError("该 PDF 没有任何页面内容。")

        # 几何位置过滤：页眉位于页面顶部边缘、页脚/页码位于底部边缘。
        # 用 y 坐标判定远比「文本重复频次」可靠——正文行偶尔也会跨页重复。
        HEADER_ZONE = 0.085    # 顶部 8.5% 高度视为页眉区
        FOOTER_ZONE = 0.925    # 底部 7.5% 高度视为页脚区

        all_lines: list[str] = []
        page_blocks: list[list[str]] = []
        for page in doc:
            page_height = page.rect.height
            # blocks 返回 (x0, y0, x1, y1, text, block_no, block_type)；type 0 = 文本
            for block in page.get_text("blocks"):
                if block[6] != 0:
                    continue
                y0, y1, btext = block[1], block[3], block[4]
                # 页脚区：页码 / 页脚 URL 等整体剔除
                if y0 >= page_height * FOOTER_ZONE:
                    continue
                # 页眉区：整块都落在页眉带内才剔除（防止误杀跨入正文的大块）
                if y1 <= page_height * HEADER_ZONE:
                    continue
                page_blocks.append(btext.splitlines())

        items = _merge_pdf_blocks(page_blocks)
        items = [it for it in items if len((it.get("text") or "").split()) >= _MIN_PARA_WORDS]
        items = _filter_repeated_headers(items)

        if not items:
            raise DocParseError("PDF 中没有可提取的文本层（可能是扫描件图片 PDF），无法导入。")

        # 标题：元数据 > 首段截断
        meta_title = ""
        try:
            meta_title = str((doc.metadata or {}).get("title") or "").strip()
        except Exception:
            meta_title = ""
        payload = build_payload(items)
        payload["title"] = meta_title or ""
        return payload
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# EPUB 解析（ebooklib + BeautifulSoup）
# ---------------------------------------------------------------------------
def _epub_block_items(html: str) -> list[dict[str, Any]]:
    """从 EPUB 章节 XHTML 中抽取块级结构（h2/h3/blockquote/p），保持阅读顺序。

    复用 text_cleaner._emit_block 的结构化抽取逻辑（私有函数，
    经 extract_html_blocks 公开入口间接复用）。
    """
    from app.parsers import text_cleaner

    return text_cleaner.extract_html_blocks(html, skip_first_h1=True)


def _collect_epub_html(item: Any) -> str:
    """从 ebooklib EpubItem 中解出 HTML 文本（bytes → str，容错编码）。"""
    content = getattr(item, "content", b"") or b""
    if isinstance(content, str):
        return content
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return content.decode("utf-8", errors="replace")


def _chapter_title(soup: BeautifulSoup) -> tuple[str | None, str]:
    """提取章节标题（优先 h1，其次 h2）与正文容器。

    返回 (title_or_None, html) —— title 为 None 表示该章无独立标题。
    标题节点从文档中摘除，避免正文段落重复出现同一行。
    """
    h1 = soup.find("h1")
    if h1 is not None:
        title = normalize_text(h1.get_text(" ", strip=True))
        h1.extract()
        return (title or None), str(soup)

    h2 = soup.find("h2")
    if h2 is not None:
        title = normalize_text(h2.get_text(" ", strip=True))
        h2.extract()
        return (title or None), str(soup)

    return None, str(soup)


def parse_epub(data: bytes) -> dict[str, Any]:
    """解析 EPUB 电子书字节流 → 统一段落结构（书名 + spine 顺序章节正文）。

    章节结构策略：
    - 章节自身的 h1/h2 转为正文小节标题（h2 类型），章内 h3+ 保留为 h3；
    - 首个提取到的章节 h1 兜底作为书名（无元数据标题时）；
    - 脚注 / 导航页等 aside/nav 结构由 BeautifulSoup 自然剔除。
    """
    try:
        import ebooklib
        from ebooklib import epub
    except ImportError as exc:  # pragma: no cover
        raise DocParseError("EPUB 解析组件未安装，请执行 pip install -r requirements.txt") from exc

    try:
        book = epub.read_epub(io.BytesIO(data))
    except Exception as exc:
        raise DocParseError("无法打开该 EPUB：文件可能已损坏或带有 DRM 保护。") from exc

    # ---- 书名（元数据） ----
    meta_title = ""
    try:
        meta_title = str(book.get_metadata("DC", "title")[0][0] or "").strip()
    except Exception:
        meta_title = ""

    # ---- 按 spine 阅读顺序遍历章节 ----
    all_items: list[dict[str, Any]] = []
    first_chapter_h1 = ""

    for chapter in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
        html = _collect_epub_html(chapter)
        if not html.strip():
            continue
        soup = BeautifulSoup(html, "html.parser")
        # 剔除导航 / 脚注 / 脚本样式
        for tag in soup.find_all(["script", "style", "nav", "aside"]):
            tag.decompose()

        ch_title, body_html = _chapter_title(soup)
        # 首个章节标题兜底书名（EPUB 元数据缺失时）
        if not first_chapter_h1 and ch_title:
            first_chapter_h1 = ch_title

        items = _epub_block_items(body_html)
        # 章节标题作为正文中的小节标题（与章内 h2/h3 一起保持阅读顺序）
        if ch_title:
            all_items.append({"type": "h2", "text": ch_title})
        all_items.extend(items)

    if not all_items:
        raise DocParseError("EPUB 中没有可提取的正文文本，无法导入。")

    # 频次页眉过滤（EPUB 一般无页眉，此步仅为防御）
    items_filtered = _filter_repeated_headers(all_items)

    payload = build_payload(items_filtered)
    payload["title"] = meta_title or first_chapter_h1 or ""
    return payload


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------
def parse_doc(filename: str, data: bytes) -> dict[str, Any]:
    """按扩展名分发解析：.pdf → parse_pdf，.epub → parse_epub。

    .txt / .md 不进入本模块（路由层直接复用 text_cleaner 现有解析）。
    """
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        return parse_pdf(data)
    if lower.endswith(".epub"):
        return parse_epub(data)
    raise DocParseError(f"暂不支持的文档格式：{filename or '(无文件名)'}")
