"""应用配置：环境变量、路径与常量。

核心原则（见 PLAN.md 第 6 节）：
- 纯本地与便携：所有路径均相对项目根目录计算，绝不写死绝对物理路径，
  确保 .env 缺失时应用依然可以即插即拔地运行在任意电脑 / 移动硬盘上。
- 数据全部落在 ./data/ 目录（SQLite 数据库 + 导出备份），随盘迁移。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# 项目根目录定位（Milestone 4：兼容 PyInstaller 打包后的 .app / .exe）
# - 源码运行：BASE_DIR = config.py 所在目录（main.py 同级）；
# - 打包运行：数据目录落在可执行文件外部（EnglishReader.app / EnglishReader.exe
#   的同级 data/，随盘迁移），只读静态资源取自 PyInstaller 解包目录 _MEIPASS。
# ---------------------------------------------------------------------------
FROZEN: bool = getattr(sys, "frozen", False)

if FROZEN:
    _exe_dir = Path(sys.executable).resolve().parent
    if _exe_dir.parent.name == "Contents":
        # macOS .app 包：…/EnglishReader.app/Contents/MacOS → 取 .app 所在目录
        BASE_DIR: Path = _exe_dir.parents[2]
    else:
        # Windows / Linux 可执行文件（onefile 或 onedir）：取 exe 所在目录
        BASE_DIR = _exe_dir
    _RESOURCE_DIR: Path = Path(getattr(sys, "_MEIPASS", "") or _exe_dir)
else:
    BASE_DIR = Path(__file__).resolve().parent
    _RESOURCE_DIR = BASE_DIR

# 加载项目根目录下的 .env（可选文件，不存在则忽略；打包后取 .app/.exe 同级）
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# 路径配置（可用环境变量覆盖，默认全部相对 ./data/）
# ---------------------------------------------------------------------------
DATA_DIR: Path = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATABASE_PATH: Path = Path(os.getenv("DATABASE_PATH", str(DATA_DIR / "reader.db")))
EXPORTS_DIR: Path = DATA_DIR / "exports"

# 前端静态资源目录（源码模式在项目根；打包模式在 PyInstaller 解包目录内）
STATIC_DIR: Path = _RESOURCE_DIR / "static"


def ensure_directories() -> None:
    """确保数据目录结构存在（幂等，可在启动与首次写库前调用）。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# 服务配置
# ---------------------------------------------------------------------------
HOST: str = os.getenv("HOST", "127.0.0.1")
PORT: int = int(os.getenv("PORT", "8000"))
DEBUG: bool = os.getenv("DEBUG", "false").strip().lower() in ("1", "true", "yes")

# 每日阅读目标词数（顶部进度条基准）
DAILY_GOAL_WORDS: int = int(os.getenv("DAILY_GOAL_WORDS", "6000"))

# ---------------------------------------------------------------------------
# URL 抓取配置（timeout + 有限重试，失败时前端引导降级为纯文本粘贴）
# ---------------------------------------------------------------------------
FETCH_TIMEOUT: int = int(os.getenv("FETCH_TIMEOUT", "20"))          # 单次请求超时（秒）
FETCH_MAX_RETRIES: int = int(os.getenv("FETCH_MAX_RETRIES", "2"))   # 失败重试次数
FETCH_USER_AGENT: str = os.getenv(
    "FETCH_USER_AGENT",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
)

# ---------------------------------------------------------------------------
# LLM 配置（Milestone 3：兼容 OpenAI 协议的任意服务，如 OpenAI / DeepSeek / Ollama）
# 留空 OPENAI_API_KEY 时 AI 功能优雅降级，不影响其他功能。
# ---------------------------------------------------------------------------
OPENAI_API_BASE: str = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1")
OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
LLM_TIMEOUT: float = float(os.getenv("LLM_TIMEOUT", "60"))
LLM_MAX_TOKENS: int = int(os.getenv("LLM_MAX_TOKENS", "1200"))
