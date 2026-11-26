"""微软 Azure Neural 神经语音合成服务（edge-tts · 播客主播级听感）。

职责（体验终极改造 / 朗读听感革命）：
- 将句子合成为高保真 MP3 音频流，由 /api/tts/sentence 以 GET 形式返回
  （GET + immutable 缓存头 → 浏览器可直接 <audio preload> 流式播放与预取）；
- 固定采用 Azure Neural 顶级真人发音人（美音 Jenny/Guy、英音 Sonia/Ryan），
  语速以 edge-tts rate 百分比注入（0.75x → "-25%"，1.25x → "+25%"）；
- 两级缓存：
  1) data/tts_cache/<sha1>.mp3 磁盘缓存 —— 跨会话持久，重启应用 / 重听文章
     零重复合成、零重复联网；
  2) 进程内 LRU（key → bytes）—— 热句直读内存，规避磁盘 IO；
- 合成带 20s 超时保护；任何异常上抛为 TTSSynthesisError，由路由层转 503，
  前端收到后自动降级为 Web Speech 本地发音人（离线可用性不回退）。

线程/并发模型：路由为 async def，直接 await 合成协程；aiohttp 会话由
edge-tts 内部管理。磁盘写采用「临时文件 + 原子重命名」，并发同 key 合成
互不产生半写文件。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from collections import OrderedDict
from pathlib import Path

import edge_tts

from config import DATA_DIR, ensure_directories

# ---------------------------------------------------------------------------
# 发音人白名单（Azure Neural 顶级音色；前端 popover 与此处保持同一份清单）
# ---------------------------------------------------------------------------
NEURAL_VOICES: dict[str, str] = {
    "en-US-AriaNeural": "en-US",          # 美音 · 情感对话女声（默认，最逼真）
    "en-US-JennyNeural": "en-US",         # 美音 · 自然亲切女声
    "en-US-ChristopherNeural": "en-US",   # 美音 · 自然温和男声
    "en-US-GuyNeural": "en-US",           # 美音 · 醇厚播报男声
    "en-GB-SoniaNeural": "en-GB",         # 英音 · 标准女声
    "en-GB-RyanNeural": "en-GB",          # 英音 · 标准男声
}

_TTS_CACHE_DIR = DATA_DIR / "tts_cache"

# 单句合成上限（字符）—— 句级播放清单由前端切分，正常远低于此值
_MAX_TEXT_CHARS = 600
# 合成超时（秒）：首次联网握手 + 合成通常 < 2s，留足裕量
_SYNTH_TIMEOUT = 20.0
# 进程内 LRU 容量：每句 MP3 约 15~60KB，512 句 ≈ 8~30MB
_LRU_MAX_ENTRIES = 512

_lru: OrderedDict[tuple[str, str], bytes] = OrderedDict()


class TTSSynthesisError(Exception):
    """神经语音合成失败（网络不可达 / 服务端异常 / 超时）。"""


def _cache_path(key: tuple[str, str]) -> Path:
    digest = hashlib.sha1(("|".join(key)).encode("utf-8")).hexdigest()
    return _TTS_CACHE_DIR / f"{digest}.mp3"


def _lru_get(key: tuple[str, str]) -> bytes | None:
    data = _lru.get(key)
    if data is not None:
        _lru.move_to_end(key)
    return data


def _lru_put(key: tuple[str, str], data: bytes) -> None:
    _lru[key] = data
    _lru.move_to_end(key)
    while len(_lru) > _LRU_MAX_ENTRIES:
        _lru.popitem(last=False)


def normalize_rate(rate: float | str | None) -> str:
    """语速倍率 → edge-tts rate 百分比字符串（0.75 → '-25%'，1.25 → '+25%'）。"""
    try:
        value = float(rate) if rate is not None else 1.0
    except (TypeError, ValueError):
        value = 1.0
    value = min(max(value, 0.5), 2.0)
    percent = int(round((value - 1.0) * 100))
    if percent == 0:
        return "+0%"
    return f"{percent:+d}%"


def _validate(text: str, voice: str) -> tuple[str, str]:
    cleaned = (text or "").strip()
    if not cleaned:
        raise TTSSynthesisError("empty text")
    if len(cleaned) > _MAX_TEXT_CHARS:
        cleaned = cleaned[:_MAX_TEXT_CHARS]
    if voice not in NEURAL_VOICES:
        raise TTSSynthesisError(f"unknown voice: {voice!r}")
    return cleaned, voice


async def synthesize(text: str, voice: str = "en-US-AriaNeural",
                     rate: float | str = 1.0) -> bytes:
    """合成一句高保真 MP3（优先两级缓存，未命中才联网合成）。"""
    cleaned, voice = _validate(text, voice)
    rate_str = normalize_rate(rate)
    key = (voice, rate_str, cleaned)

    cached = _lru_get(key)
    if cached is not None:
        return cached

    path = _cache_path(key)
    if path.is_file() and path.stat().st_size > 0:
        try:
            data = path.read_bytes()
            _lru_put(key, data)
            return data
        except OSError:
            pass  # 缓存文件损坏则重新合成

    ensure_directories()
    _TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    async def _run() -> bytes:
        communicate = edge_tts.Communicate(cleaned, voice, rate=rate_str)
        chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
        return b"".join(chunks)

    try:
        data = await asyncio.wait_for(_run(), timeout=_SYNTH_TIMEOUT)
    except asyncio.TimeoutError as exc:
        raise TTSSynthesisError("synthesis timeout") from exc
    except Exception as exc:  # aiohttp 网络/服务端异常统一收敛
        raise TTSSynthesisError(f"synthesis failed: {exc}") from exc

    if not data:
        raise TTSSynthesisError("empty audio stream")

    _lru_put(key, data)
    # 原子写盘：临时文件 + rename，避免并发半写
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(_TTS_CACHE_DIR), suffix=".part")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, path)
    except OSError:
        pass  # 磁盘缓存写失败不影响本次播放
    return data
