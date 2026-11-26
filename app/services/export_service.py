"""生词本 CSV 导出服务（Milestone 3，契约见 PLAN.md 4.3）。

规范要点：
- UTF-8 带 BOM（utf-8-sig）：Excel / Numbers 打开中文释义不乱码，Anki 可直接导入；
- 标准字段：Word, Sentence Context, Definition, Article Title, Created Date；
- 使用标准库 csv 模块自动处理引号转义与字段内换行，行结尾 CRLF（RFC 4180）；
- 每次导出在 ./data/exports/ 落一份带时间戳的备份（跟随移动硬盘迁移）。
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from config import EXPORTS_DIR

# PLAN.md 4.3 规定的导出列顺序，Anki / Quizlet 导入映射依赖此顺序
CSV_HEADERS = ["Word", "Sentence Context", "Definition", "Article Title", "Created Date"]


def _format_date(value: Any) -> str:
    """'YYYY-MM-DD HH:MM:SS' → 'YYYY-MM-DD'（对背诵软件最友好的日期粒度）。"""
    if not value:
        return ""
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text  # 未知格式时原样透出，绝不因导出中断


def build_csv_bytes(rows: Sequence[Any]) -> bytes:
    """按规范字段生成带 UTF-8 BOM 的 CSV 字节流。

    rows: sqlite3.Row / dict 序列，需含 word / sentence_context /
    definition / article_title / created_at 键（article_title 由路由联表提供）。
    空列表时仅输出表头，保证 Excel / Numbers 打开不报错。
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")  # RFC 4180：CRLF
    writer.writerow(CSV_HEADERS)
    for row in rows:
        writer.writerow(
            [
                (row["word"] or "").strip(),
                (row["sentence_context"] or "").strip(),
                (row["definition"] or "").strip(),
                (row["article_title"] or "").strip(),
                _format_date(row["created_at"]),
            ]
        )
    # utf-8-sig 会在开头写入 BOM (EF BB BF)，Excel/Numbers 据此正确识别 UTF-8
    return buffer.getvalue().encode("utf-8-sig")


def save_export_backup(content: bytes, prefix: str = "vocabulary") -> Path:
    """在 data/exports/ 留存一份时间戳备份，返回文件路径。

    供「导出即备份」使用；调用方应容忍 IO 失败（备份失败不影响下载主流程）。
    """
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = EXPORTS_DIR / f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    path.write_bytes(content)
    return path
