"""SQLite 连接管理与数据库初始化。

设计要点（依循 PLAN.md 第 2、6 节）：
- 仅使用 Python 标准库 sqlite3，不引入重量级 ORM；
- 数据库文件路径固定为 ./data/reader.db（相对路径，随移动硬盘迁移）；
- 采用「线程本地连接」策略：FastAPI 的同步端点运行在线程池中，
  每个工作线程复用各自的连接，从根本上避免多线程写锁争用；
- 开启 WAL 模式 + busy_timeout，读写并发更平稳；
- 应用启动时自动检测并执行 DDL（CREATE TABLE IF NOT EXISTS），幂等可重复运行。
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

from config import DATABASE_PATH, ensure_directories

# ---------------------------------------------------------------------------
# DDL：与 PLAN.md 第 2 节完全一致
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

-- 1. 文章表
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    source_url TEXT DEFAULT '',
    original_format TEXT NOT NULL DEFAULT 'text', -- 'url', 'markdown', 'plain_text'
    raw_content TEXT NOT NULL,                    -- 原始内容
    parsed_paragraphs TEXT NOT NULL,              -- JSON 字符串: 规范化后的段落数组 [{"index": 0, "text": "..."}]
    word_count INTEGER NOT NULL DEFAULT 0,        -- 文章总词数 (英文词频统计规则: 以空白符及标点切分)
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 2. 批注与高亮表 (锚点定位与三色批注)
CREATE TABLE IF NOT EXISTS annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id INTEGER NOT NULL,
    highlight_type TEXT NOT NULL,                 -- 'vocab' (黄色生词), 'complex_sentence' (绿色长难句), 'good_sentence' (蓝色好句)
    paragraph_index INTEGER NOT NULL,             -- 段落唯一索引 (0-indexed)
    start_offset INTEGER NOT NULL,                -- 选中文本在对应段落中的起始字符偏移 (包含)
    end_offset INTEGER NOT NULL,                  -- 选中文本在对应段落中的结束字符偏移 (不包含)
    selected_text TEXT NOT NULL,                  -- 选中的具体文本片段
    context_prefix TEXT DEFAULT '',               -- 选中文本前的 15 个字符 (用于 DOM 漂移校验)
    context_suffix TEXT DEFAULT '',               -- 选中文本后的 15 个字符 (用于 DOM 漂移校验)
    note_content TEXT DEFAULT '',                 -- 侧边栏 Margin Notes 批注内容
    ai_analysis_json TEXT DEFAULT '',             -- AI 分析缓存结果 (JSON 格式: SVO 主干、意译、同义替换)
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE CASCADE
);

-- 3. 生词本表 (与黄色高亮自动双向关联)
CREATE TABLE IF NOT EXISTS vocabulary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    annotation_id INTEGER UNIQUE,                 -- 关联的 annotation_id (若从标黄生词生成)
    article_id INTEGER NOT NULL,
    word TEXT NOT NULL,                           -- 生词原文
    lemma TEXT DEFAULT '',                        -- 词元 / 原型
    phonetic TEXT DEFAULT '',                     -- 音标 (可选预留)
    definition TEXT DEFAULT '',                   -- 释义或笔记
    sentence_context TEXT NOT NULL,               -- 包含该生词的完整上下文句子
    review_status INTEGER NOT NULL DEFAULT 0,     -- 掌握状态: 0-未掌握, 1-复习中, 2-已掌握
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(annotation_id) REFERENCES annotations(id) ON DELETE CASCADE,
    FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE CASCADE
);

-- 4. 每日阅读进度打卡表
CREATE TABLE IF NOT EXISTS daily_reading_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    log_date DATE NOT NULL UNIQUE,                -- 日期 (YYYY-MM-DD)
    words_read INTEGER NOT NULL DEFAULT 0,        -- 当日累计阅读词数 (目标: 6000 词)
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 5. 翻译缓存表 (M7 双语对照 / 划词即时互译：归一化文本哈希寻址，命中秒回零重复消耗)
CREATE TABLE IF NOT EXISTS translation_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash TEXT NOT NULL UNIQUE,                    -- SHA-1(方向 | 归一化原文)
    source TEXT NOT NULL DEFAULT '',              -- 原文样本 (排查用)
    translation TEXT NOT NULL,                    -- 译文
    engine TEXT NOT NULL DEFAULT '',              -- 产出引擎: llm | edge | offline
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 索引配置
CREATE INDEX IF NOT EXISTS idx_annotations_article ON annotations(article_id, paragraph_index);
CREATE INDEX IF NOT EXISTS idx_vocabulary_word ON vocabulary(word);
CREATE INDEX IF NOT EXISTS idx_daily_reading_date ON daily_reading_logs(log_date);
"""

# 线程本地存储：每个线程独享一条连接
_local = threading.local()


def _new_connection() -> sqlite3.Connection:
    """创建一条配置完备的新连接。"""
    ensure_directories()  # 保证 ./data/ 存在
    conn = sqlite3.connect(str(DATABASE_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")       # 读写并发友好
    conn.execute("PRAGMA synchronous = NORMAL;")     # WAL 下安全且更快
    conn.execute("PRAGMA busy_timeout = 30000;")     # 写锁等待上限 30s
    return conn


def get_connection() -> sqlite3.Connection:
    """获取当前线程的连接（懒创建，线程内复用）。"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = _new_connection()
        _local.conn = conn
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """会话上下文：正常退出自动 commit，异常时 rollback。

    用法：
        with get_db() as db:
            db.execute("INSERT ...", params)
    """
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------------------
# 便捷查询助手（供路由层直接调用，避免手写游标样板代码）
# ---------------------------------------------------------------------------
def execute(sql: str, params: Sequence[Any] = ()) -> int:
    """执行写操作并提交，返回 lastrowid。"""
    with get_db() as db:
        cur = db.execute(sql, tuple(params))
        return int(cur.lastrowid)


def execute_returning_rowcount(sql: str, params: Sequence[Any] = ()) -> int:
    """执行写操作并提交，返回受影响行数（用于 UPDATE / DELETE）。"""
    with get_db() as db:
        cur = db.execute(sql, tuple(params))
        return int(cur.rowcount)


def fetch_all(sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
    """执行查询，返回全部行（sqlite3.Row，可按列名取值）。"""
    with get_db() as db:
        return db.execute(sql, tuple(params)).fetchall()


def fetch_one(sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
    """执行查询，返回首行或 None。"""
    with get_db() as db:
        return db.execute(sql, tuple(params)).fetchone()


def init_db() -> None:
    """应用启动时调用：确保目录与全部表结构就绪（幂等）。"""
    ensure_directories()
    conn = get_connection()
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
