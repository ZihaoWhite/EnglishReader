"""中英互译服务（Milestone 7 · 双语对照沉浸排版 / 划词即时互译）。

三段式翻译引擎，按优先级自动择优，任一引擎失败自动降级到下一引擎：

A. LLM 引擎（最高质量，地道意译）
   - 复用 config.py 的 OPENAI_API_*（兼容 OpenAI Chat Completions 协议：
     OpenAI / DeepSeek / Moonshot / 本地 Ollama / LM Studio 等），零新依赖；
   - 段落批量翻译：一次请求携带 JSON 条目数组，省 Token、省往返；
   - 划词单词 / 短语走「词典式 Gloss」提示词，输出「n. 政府；治理」式精炼释义；
   - 「译文质量校验」：拒绝把英文原样回吐、拒绝残留大段拉丁字母的伪译文，
     校验失败自动降级到下一引擎。

B. 微软 Bing / Edge 在线翻译引擎（免 Key、免注册，整句语义翻译）
   - 复用 Bing Translator 网页版流程：抓取 bing.com/translator 页面中的
     IG / params_AbusePreventionHelper 凭据（自动缓存与过期刷新），
     经 ttranslatev3 接口互译；网络可用即开箱即用，中文译文自然地道。

C. 内置轻量离线词典引擎（零网络兜底）
   - 词形还原 + 内置高频词表 + 专有名词 / 数字原样保留 + 常见句型直出；
   - 单词输出「词性. 释义」，短语 / 长句按分句 → 短语 → 单词逐级直译提示。

缓存：SQLite 表 translation_cache（SHA-1(方向|归一化原文) → 译文），
命中即毫秒级返回，零重复消耗 Token / 网络流量。
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
from typing import Any, Callable

import httpx

from config import LLM_TIMEOUT, OPENAI_API_BASE, OPENAI_API_KEY, OPENAI_MODEL
from app.database import execute, fetch_one

# ---------------------------------------------------------------------------
# 缓存（translation_cache 表；启动时 init_db 亦会建表，此处再幂等兜底一次）
# ---------------------------------------------------------------------------
_CACHE_TABLE = "translation_cache"
_cache_ready = False
_cache_lock = threading.Lock()


def _ensure_cache_table() -> None:
    """确保翻译缓存表存在（幂等；进程内仅首次真正执行 DDL）。"""
    global _cache_ready
    if _cache_ready:
        return
    with _cache_lock:
        if _cache_ready:
            return
        execute(
            f"""CREATE TABLE IF NOT EXISTS {_CACHE_TABLE} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hash TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL DEFAULT '',
                translation TEXT NOT NULL,
                engine TEXT NOT NULL DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        _cache_ready = True


def _norm(text: str) -> str:
    """归一化原文：折叠连续空白、去首尾（同一段落的不同换行形态共用缓存）。"""
    return re.sub(r"\s+", " ", (text or "")).strip()


def _cache_key(text: str, direction: str) -> str:
    return hashlib.sha1(f"{direction}|{_norm(text).lower()}".encode("utf-8")).hexdigest()


def _cache_get(text: str, direction: str) -> dict[str, Any] | None:
    _ensure_cache_table()
    try:
        row = fetch_one(
            f"SELECT translation, engine FROM {_CACHE_TABLE} WHERE hash = ?",
            (_cache_key(text, direction),),
        )
    except Exception:
        return None
    if row is None:
        return None
    return {"translation": row["translation"], "engine": row["engine"], "cached": True}


def _cache_put(text: str, direction: str, translation: str, engine: str) -> None:
    _ensure_cache_table()
    try:
        execute(
            f"INSERT INTO {_CACHE_TABLE} (hash, source, translation, engine) "
            f"VALUES (?, ?, ?, ?) "
            f"ON CONFLICT(hash) DO UPDATE SET translation = excluded.translation, "
            f"engine = excluded.engine, updated_at = CURRENT_TIMESTAMP",
            (_cache_key(text, direction), _norm(text)[:500], translation, engine),
        )
    except Exception:
        pass  # 缓存写失败不影响本次返回


# ---------------------------------------------------------------------------
# 译文质量校验（仅约束 LLM / Edge 等在线引擎；离线引擎是最终兜底不校验）
# ---------------------------------------------------------------------------
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")


def _han_count(text: str) -> int:
    return len(_HAN_RE.findall(text or ""))


def _valid_en2zh(src: str, dst: str) -> bool:
    dst = (dst or "").strip()
    if not dst:
        return False
    if _norm(dst).lower() == _norm(src).lower():
        return False  # 原样回吐 = 翻译失败
    # 中文字符量须与原文长度相称（防「只翻出一两个词」的伪译文）
    if _han_count(dst) < max(1, min(4, len(_norm(src)) // 20)):
        return False
    # 除少量专名外，不应残留成片英文单词
    latin_dst = re.findall(r"[A-Za-z]{2,}", dst)
    latin_src = re.findall(r"[A-Za-z]{2,}", src)
    if len(latin_dst) > max(2, len(latin_src) // 3):
        return False
    return True


def _valid_zh2en(src: str, dst: str) -> bool:
    dst = (dst or "").strip()
    if not dst:
        return False
    if _norm(dst).lower() == _norm(src).lower():
        return False
    return len(re.findall(r"[A-Za-z]{2,}", dst)) >= max(1, _han_count(src) // 6)


def _valid_translation(src: str, dst: str, direction: str) -> bool:
    if direction == "zh2en":
        return _valid_zh2en(src, dst)
    return _valid_en2zh(src, dst)


# ---------------------------------------------------------------------------
# 引擎 A：LLM（OpenAI Chat Completions 协议，与 llm_service 同一套配置）
# ---------------------------------------------------------------------------
_LLM_BATCH_SYSTEM_EN2ZH = (
    "You are a professional English-Chinese translator for a bilingual reading app. "
    "The user sends a JSON array of English text entries (article paragraphs). "
    "Translate every entry into natural, idiomatic Simplified Chinese — 意译优先，"
    "按中文语序重组从句，禁止逐词直译，除品牌 / 作品名外不要残留英文单词。 "
    "Reply with ONLY a JSON array of translated strings — same length, same order."
)
_LLM_BATCH_SYSTEM_ZH2EN = (
    "You are a professional Chinese-English translator. The user sends a JSON array "
    "of Chinese text entries. Translate every entry into natural, fluent English. "
    "Reply with ONLY a JSON array of translated strings — same length, same order."
)
_LLM_GLOSS_SYSTEM = (
    "You are a concise bilingual dictionary for Chinese learners of English. "
    "The user sends one English word, phrase or sentence. "
    "If it is 1-3 words: reply with a compact Chinese gloss like \"n. 政府；治理\" — "
    "use POS tags (n./v./vt./vi./adj./adv.), at most 3 senses, Chinese only. "
    "If it is longer: reply with one natural, idiomatic Simplified Chinese translation. "
    "Reply with ONLY the Chinese text — no quotes, no pinyin, no explanation."
)


def _llm_configured() -> bool:
    return bool(OPENAI_API_KEY.strip())


def _llm_chat(system: str, user: str, max_tokens: int) -> str:
    url = OPENAI_API_BASE.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY.strip()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": OPENAI_MODEL,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    with httpx.Client(timeout=LLM_TIMEOUT) as client:
        resp = client.post(url, headers=headers, json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:200]}")
    content = resp.json()["choices"][0]["message"]["content"]
    if not content or not content.strip():
        raise RuntimeError("LLM empty content")
    return content


def _extract_json_array(content: str) -> list[str]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        raise ValueError("no JSON array in LLM output")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, list):
        raise ValueError("LLM output is not a JSON array")
    return [str(x) for x in data]


def _llm_translate_batch(texts: list[str], direction: str) -> list[str] | None:
    """LLM 批量翻译；未配置 / 任何异常返回 None（由上层降级）。"""
    if not _llm_configured() or not texts:
        return None
    system = _LLM_BATCH_SYSTEM_ZH2EN if direction == "zh2en" else _LLM_BATCH_SYSTEM_EN2ZH
    try:
        max_tokens = min(4000, max(300, sum(len(t) for t in texts) // 2 + 200))
        content = _llm_chat(system, json.dumps(texts, ensure_ascii=False), max_tokens)
        out = _extract_json_array(content)
        return out if len(out) == len(texts) else None
    except Exception:
        return None


def _llm_translate_text(text: str, direction: str) -> str | None:
    """划词单条翻译：单词 / 短语走 Gloss 词典提示，整句走批量提示。"""
    if not _llm_configured():
        return None
    try:
        if direction != "en2zh":
            outs = _llm_translate_batch([text], direction)
            return outs[0].strip() if outs else None
        max_tokens = max(200, min(600, len(text) * 3))
        content = _llm_chat(_LLM_GLOSS_SYSTEM, text, max_tokens)
        return content.strip().strip("\"“”'‘").strip()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 引擎 B：微软 Bing / Edge 免 Key 在线翻译（Bing Translator 网页版流程）
# ---------------------------------------------------------------------------
_BING_TRANSLATOR_URL = "https://www.bing.com/translator"
_BING_TRANS_V3 = "https://www.bing.com/ttranslatev3"
_BING_IID = "translator.5024"
_EDGE_TIMEOUT = 12.0
_EDGE_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0"
)
_LANG_MAP = {"en2zh": ("en", "zh-Hans"), "zh2en": ("auto-detect", "en")}

# 网页凭据（IG + AbusePreventionHelper 的 key/token），进程内缓存约 50 分钟
_bing_lock = threading.Lock()
_bing_creds: dict[str, str] = {"ig": "", "key": "", "token": ""}
_bing_creds_exp = 0.0

_BING_IG_RE = re.compile(r'IG:"([A-Fa-f0-9]{32})"')
_BING_TOKEN_RE = re.compile(r'params_AbusePreventionHelper\s*=\s*\[(\d+),"([^"]+)",(\d+)\]')


def _fetch_bing_creds(force: bool = False) -> tuple[str, str, str]:
    """抓取并缓存 Bing Translator 网页凭据；过期 / 强制时重新抓取。"""
    global _bing_creds_exp
    with _bing_lock:
        if (not force and _bing_creds["token"]
                and time.time() < _bing_creds_exp):
            return _bing_creds["ig"], _bing_creds["key"], _bing_creds["token"]
        resp = httpx.get(
            _BING_TRANSLATOR_URL,
            headers={"User-Agent": _EDGE_UA, "Accept-Language": "en-US,en;q=0.9"},
            timeout=_EDGE_TIMEOUT,
            follow_redirects=True,
        )
        resp.raise_for_status()
        html = resp.text
        m_ig = _BING_IG_RE.search(html)
        m_tok = _BING_TOKEN_RE.search(html)
        if not m_ig or not m_tok:
            raise RuntimeError("bing translator credentials not found in page")
        _bing_creds["ig"] = m_ig.group(1)
        _bing_creds["key"] = m_tok.group(1)
        _bing_creds["token"] = m_tok.group(2)
        _bing_creds_exp = time.time() + 3000.0   # 官方有效期 1h，提前 10 分钟刷新
        return _bing_creds["ig"], _bing_creds["key"], _bing_creds["token"]


def _bing_translate_one(text: str, direction: str) -> str:
    """单条 Bing 互译；凭据失效（400）自动强刷重试一次。"""
    to_lang = _LANG_MAP[direction][1]
    from_lang = "en" if direction == "en2zh" else "auto-detect"
    last_err = "unknown"
    for attempt in (0, 1):
        try:
            ig, key, token = _fetch_bing_creds(force=(attempt == 1))
            resp = httpx.post(
                _BING_TRANS_V3,
                params={"IG": ig, "IID": _BING_IID},
                data={"fromLang": from_lang, "text": text, "to": to_lang,
                      "token": token, "key": key},
                headers={"User-Agent": _EDGE_UA, "Referer": _BING_TRANSLATOR_URL},
                timeout=_EDGE_TIMEOUT,
            )
            if resp.status_code in (400, 401, 403) and attempt == 0:
                last_err = f"bing http {resp.status_code}"
                continue   # 凭据过期：强刷后重试一次
            resp.raise_for_status()
            data = resp.json()
            return str(data[0]["translations"][0]["text"])
        except Exception as exc:
            last_err = f"{exc.__class__.__name__}: {exc}"[:200]
            if attempt == 1:
                break
    raise RuntimeError(f"bing translate failed: {last_err}")


def _edge_translate(texts: list[str], direction: str) -> list[str | None]:
    """Bing / Edge 在线引擎批量翻译（限速串行池）；返回逐条结果（None=失败）。

    Bing 网页凭据对请求速率高度敏感：并发突发会触发 400 限流，因此这里用
    2 工作线程 + 每请求 250ms 间隔的节奏发送；配合前端分块渐进加载，
    单块 8 段在数秒内完成，整篇长文随分块逐步就绪并全部入缓存。
    """
    if not texts:
        return []
    from concurrent.futures import ThreadPoolExecutor

    results: list[str | None] = [None] * len(texts)
    lock = threading.Lock()
    next_slot = [0]

    def worker() -> None:
        while True:
            with lock:
                if next_slot[0] >= len(texts):
                    return
                i = next_slot[0]
                next_slot[0] += 1
            try:
                results[i] = _bing_translate_one(texts[i], direction)
            except Exception:
                results[i] = None   # 单条失败：留空，由上层离线兜底
            time.sleep(0.25)        # 限速：避免触发 Bing 400 限流

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    return results   # list[str | None]：单条失败为 None，由上层逐条离线兜底


# ---------------------------------------------------------------------------
# 引擎 C：内置轻量离线词典（零网络兜底）
# ---------------------------------------------------------------------------
_EN_ZH: dict[str, str] = {
    # —— 功能词（划词单查可用；短语直译时跳过）——
    "the": "art. 定冠词（特指）", "a": "art. 一（个）", "an": "art. 一（个）",
    "and": "conj. 和；并且", "or": "conj. 或者", "but": "conj. 但是",
    "of": "prep. ……的", "to": "prep. 向；到", "in": "prep. 在……里",
    "on": "prep. 在……上", "at": "prep. 在", "for": "prep. 为了",
    "with": "prep. 带着；用", "by": "prep. 由；通过", "from": "prep. 从",
    "as": "conj. 因为；正如", "that": "pron. 那；引导从句", "this": "pron. 这",
    "these": "pron. 这些", "those": "pron. 那些", "it": "pron. 它",
    "its": "pron. 它的", "is": "v. 是", "are": "v. 是", "was": "v. 是（过去）",
    "were": "v. 是（过去）", "be": "v. 是；存在", "been": "v. 是（完成式）",
    "he": "pron. 他", "she": "pron. 她", "they": "pron. 他们",
    "them": "pron. 他们（宾格）", "their": "pron. 他们的", "we": "pron. 我们",
    "our": "pron. 我们的", "you": "pron. 你；你们", "your": "pron. 你的",
    "i": "pron. 我", "my": "pron. 我的", "his": "pron. 他的", "her": "pron. 她的",
    "not": "adv. 不", "no": "adv. 不；没有", "so": "adv. 因此；如此",
    "if": "conj. 如果", "when": "conj. 当……时", "while": "conj. 当……时；然而",
    "because": "conj. 因为", "than": "conj. 比", "which": "pron. 哪个",
    "what": "pron. 什么", "who": "pron. 谁", "why": "adv. 为什么",
    "how": "adv. 如何", "where": "adv. 在哪里", "there": "adv. 那里",
    "here": "adv. 这里", "will": "v. 将", "would": "v. 将（虚拟）",
    "can": "v. 能", "could": "v. 能（过去 / 委婉）", "should": "v. 应该",
    "must": "v. 必须", "may": "v. 可能；可以", "might": "v. 可能",
    "do": "v. 做", "does": "v. 做（三单）", "did": "v. 做（过去）",
    "have": "v. 有", "has": "v. 有（三单）", "had": "v. 有（过去）",
    "up": "adv. 向上", "down": "adv. 向下", "out": "adv. 出去",
    "about": "prep. 关于", "after": "prep. 在……之后", "before": "prep. 在……之前",
    "between": "prep. 在……之间", "into": "prep. 进入", "over": "prep. 越过",
    "under": "prep. 在……之下", "also": "adv. 也", "very": "adv. 非常",
    "more": "adv. 更多", "most": "adv. 最", "even": "adv. 甚至",
    "just": "adv. 刚刚；仅仅", "only": "adv. 仅仅", "then": "adv. 然后",
    "now": "adv. 现在", "all": "det. 全部", "any": "det. 任何",
    "some": "det. 一些", "every": "det. 每一", "each": "det. 每个",
    "other": "adj. 其他的", "same": "adj. 相同的", "such": "adj. 如此的",
    "one": "num. 一", "two": "num. 二", "first": "adj. 第一的",
    # —— 高频实义动词 ——
    "read": "v. 阅读", "reader": "n. 读者", "reading": "n. 阅读",
    "write": "v. 写", "written": "v. 写（完成式）", "make": "v. 制造；使得",
    "take": "v. 拿；采取", "give": "v. 给", "get": "v. 得到",
    "know": "v. 知道", "think": "v. 思考；认为", "see": "v. 看见；理解",
    "come": "v. 来", "go": "v. 去", "say": "v. 说", "find": "v. 发现；找到",
    "use": "v. 使用", "work": "n. 工作；v. 运转；起作用", "call": "v. 称呼；打电话",
    "try": "v. 尝试", "need": "v. 需要", "feel": "v. 感觉",
    "become": "v. 变成", "begin": "v. 开始", "grow": "v. 生长；增长",
    "build": "v. 建构；建造", "show": "v. 展示；表明", "learn": "v. 学习；得知",
    "keep": "v. 保持", "let": "v. 让", "put": "v. 放置",
    "mean": "v. 意味着", "set": "v. 设置", "help": "v. 帮助",
    "talk": "v. 谈话", "turn": "v. 转向；变成", "start": "v. 开始",
    "stop": "v. 停止", "pay": "v. 支付", "bring": "v. 带来",
    "buy": "v. 购买", "carry": "v. 携带", "change": "v. 改变；n. 变化",
    "choose": "v. 选择", "cover": "v. 覆盖；报道", "create": "v. 创造",
    "decide": "v. 决定", "describe": "v. 描述", "develop": "v. 发展；研发",
    "expect": "v. 预期", "explain": "v. 解释", "follow": "v. 跟随；遵循",
    "hold": "v. 持有；举行", "lead": "v. 领导；导致", "live": "v. 生活；居住",
    "look": "v. 看", "lose": "v. 失去", "move": "v. 移动",
    "offer": "v. 提供", "open": "v. 打开", "play": "v. 扮演；播放",
    "produce": "v. 生产；产生", "provide": "v. 提供", "reach": "v. 达到",
    "remember": "v. 记得", "run": "v. 跑；运营", "seem": "v. 似乎",
    "spend": "v. 花费", "stay": "v. 停留", "suggest": "v. 表明；建议",
    "support": "v. 支持", "teach": "v. 教", "tell": "v. 告诉",
    "understand": "v. 理解", "want": "v. 想要", "watch": "v. 观看",
    # —— 高频名词 ——
    "people": "n. 人们；民族", "person": "n. 人", "man": "n. 男人；人类",
    "woman": "n. 女人", "child": "n. 孩子", "world": "n. 世界",
    "life": "n. 生活；生命", "year": "n. 年", "day": "n. 天；日子",
    "time": "n. 时间；次数", "way": "n. 方式；道路", "thing": "n. 事物",
    "word": "n. 单词；话", "book": "n. 书", "article": "n. 文章；物品",
    "page": "n. 页", "text": "n. 文本", "language": "n. 语言",
    "english": "n. 英语", "chinese": "n. 中文；中国人", "sentence": "n. 句子",
    "paragraph": "n. 段落", "note": "n. 笔记", "example": "n. 例子",
    "question": "n. 问题", "answer": "n. 回答", "idea": "n. 想法；观点",
    "fact": "n. 事实", "point": "n. 要点；观点", "case": "n. 情况；案例",
    "part": "n. 部分", "group": "n. 群体；小组", "number": "n. 数字；数量",
    "place": "n. 地方", "school": "n. 学校", "student": "n. 学生",
    "country": "n. 国家", "state": "n. 州；状态", "government": "n. 政府；治理",
    "company": "n. 公司", "system": "n. 系统；制度", "program": "n. 项目；程序",
    "study": "n. 研究；v. 学习", "research": "n. 研究", "result": "n. 结果",
    "reason": "n. 原因", "history": "n. 历史", "science": "n. 科学",
    "art": "n. 艺术", "value": "n. 价值", "power": "n. 力量；权力",
    "mind": "n. 头脑；心智", "brain": "n. 大脑", "memory": "n. 记忆",
    "eye": "n. 眼睛", "hand": "n. 手", "head": "n. 头；头脑",
    "heart": "n. 心；核心", "hour": "n. 小时", "minute": "n. 分钟",
    "second": "n. 秒；第二", "night": "n. 夜晚", "morning": "n. 早晨",
    "end": "n. 结尾；v. 结束", "beginning": "n. 开端", "age": "n. 时代；年龄",
    # —— 范文与社科高频词 ——
    "rebellion": "n. 反抗；叛逆", "scroll": "v. 滚动；刷屏",
    "scrolling": "n. 滚动浏览", "infinite": "adj. 无限的",
    "act": "n. 行为；v. 行动", "quiet": "adj. 安静的", "slow": "adj. 慢的",
    "slowness": "n. 缓慢", "deep": "adj. 深的", "depth": "n. 深度",
    "label": "n. 标签；称呼", "evidence": "n. 证据",
    "unambiguous": "adj. 明确的", "comprehension": "n. 理解力",
    "empathy": "n. 共情；同理心", "vocabulary": "n. 词汇；词汇量",
    "proportion": "n. 比例", "neuroscientist": "n. 神经科学家",
    "economist": "n. 经济学家", "allocation": "n. 分配",
    "allocate": "v. 分配", "scarce": "adj. 稀缺的", "attention": "n. 注意力",
    "speed": "n. 速度", "velocity": "n. 速率", "enemy": "n. 敌人",
    "promise": "v. 承诺；n. 承诺", "hundred": "num. 百",
    "skimming": "n. 略读", "skim": "v. 略读；撇去",
    "fluency": "n. 流利", "friction": "n. 摩擦", "absence": "n. 缺席；缺乏",
    "mental": "adj. 心智的", "model": "n. 模型", "meaning": "n. 意义",
    "aspect": "n. 方面", "prioritize": "v. 优先考虑；排序",
    "prioritized": "v. 优先考虑（过去分词）", "formation": "n. 组建；形成",
    "habit": "n. 习惯", "patient": "adj. 耐心的；n. 病人",
    "patience": "n. 耐心", "annotate": "v. 做批注；注解",
    "annotation": "n. 批注", "pencil": "n. 铅笔", "margin": "n. 页边空白；余地",
    "argue": "v. 争论；主张", "argument": "n. 论点；争论",
    "summarize": "v. 总结", "section": "n. 小节；部分",
    "unknown": "adj. 未知的", "door": "n. 门", "record": "v. 记录；n. 记录",
    "media": "n. 媒体", "engineer": "v. 设计制造；n. 工程师",
    "fragment": "v. 使碎片化；n. 碎片", "profitable": "adj. 有利可图的",
    "impression": "n. 印象；（广告）曝光", "ownership": "n. 所有权；拥有感",
    "bargain": "n. 划算的交易；v. 讨价还价", "internet": "n. 互联网",
    "library": "n. 图书馆", "congress": "n. 国会；代表大会",
    "translate": "v. 翻译", "translation": "n. 译文",
    "bilingual": "adj. 双语的", "highlight": "v. 高亮；n. 高光",
}

# 多词短语直查（离线引擎优先整段命中，避免逐词拼接）
_PHRASES: dict[str, str] = {
    "government formation": "政府组建",
    "speed reading": "速读",
    "slow reading": "慢读",
    "deep reading": "深度阅读",
    "attention span": "注意力持续时间",
    "reading comprehension": "阅读理解",
    "vocabulary notebook": "生词本",
    "united states": "美国",
    "united kingdom": "英国",
}

# 中文 → 英文（中译英离线反查；由 _EN_ZH 自动构建 + 短语补充）
_ZH_PHRASES_EN: dict[str, str] = {
    "政府组建": "government formation",
    "深度阅读": "deep reading",
    "阅读理解": "reading comprehension",
    "注意力": "attention",
    "注意力持续时间": "attention span",
    "生词本": "vocabulary notebook",
    "美国": "the United States",
    "英国": "the United Kingdom",
    "互联网": "the internet",
}

# 短语直译时跳过的功能词（避免「的 / 了」式噪声拼接）
_PHRASE_SKIP = frozenset(
    "the a an of to and or in on at for with by from as is are was were be been "
    "am do does did has have had that this these those it its that which who whom "
    "will would can could should must may might not no so if than there here".split()
)

# 常见不规则词形还原
_IRREGULAR: dict[str, str] = {
    "was": "be", "were": "be", "been": "be", "am": "be", "is": "be", "are": "be",
    "has": "have", "had": "have", "does": "do", "did": "do", "went": "go",
    "gone": "go", "made": "make", "took": "take", "taken": "take", "gave": "give",
    "given": "give", "found": "find", "said": "say", "got": "get", "knew": "know",
    "known": "know", "thought": "think", "saw": "see", "seen": "see", "came": "come",
    "became": "become", "began": "begin", "begun": "begin", "brought": "bring",
    "bought": "buy", "taught": "teach", "caught": "catch", "ran": "run",
    "grew": "grow", "grown": "grow", "children": "child", "men": "man",
    "women": "woman", "feet": "foot", "teeth": "tooth", "better": "good",
    "best": "good", "worse": "bad", "worst": "bad", "meant": "mean",
    "built": "build", "held": "hold", "kept": "keep", "left": "leave",
    "lost": "lose", "met": "meet", "paid": "pay", "sent": "send", "set": "set",
    "sold": "sell", "spent": "spend", "told": "tell", "won": "win",
}

# 常见句型直出（离线引擎的高质量样本：捕获组递归走短语直译）
_OFFLINE_SENTENCE_PATTERNS: tuple[tuple[re.Pattern[str], Callable[[str], str]], ...] = (
    (
        re.compile(r"^which aspects of (.+?) should be prioritized\??$", re.IGNORECASE),
        lambda x: f"在{x}方面，应当优先考虑哪些问题？",
    ),
    (
        re.compile(r"^which aspects of (.+?) matter most\??$", re.IGNORECASE),
        lambda x: f"在{x}方面，哪些最为重要？",
    ),
    (
        re.compile(r"^what is (.+?)\??$", re.IGNORECASE),
        lambda x: f"什么是{x}？",
    ),
)

_POS_PREFIX_RE = re.compile(r"^(?:n|v|vt|vi|adj|adv|art|prep|conj|pron|num|det|aux|modal|interp)\.\s*")
_ZH_EN: dict[str, str] = {}


def _build_zh_en() -> dict[str, str]:
    """由英中词表反向构建「中文释义 → 英文词」反查表（首释义优先）。"""
    rev: dict[str, str] = {}
    for en, gloss in _EN_ZH.items():
        first = re.split(r"[；;，,、]", gloss)[0]
        first = _POS_PREFIX_RE.sub("", first).strip()
        if first and _han_count(first) <= 6:
            rev.setdefault(first, en)
    rev.update(_ZH_PHRASES_EN)
    return rev


def _lemma_candidates(word: str) -> list[str]:
    """轻度词形还原候选序列（原形优先命中）。"""
    w = word.lower()
    cands: list[str] = [w]
    if w in _IRREGULAR:
        cands.append(_IRREGULAR[w])
    if w.endswith("ies") and len(w) > 4:
        cands.append(w[:-3] + "y")
    if w.endswith("es") and len(w) > 3:
        cands.append(w[:-2])
    if w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        cands.append(w[:-1])
    if w.endswith("ied") and len(w) > 4:
        cands.append(w[:-3] + "y")
    if w.endswith("ed"):
        cands.append(w[:-1])
        cands.append(w[:-2])
    if w.endswith("ing") and len(w) > 5:
        cands.append(w[:-3])
        cands.append(w[:-3] + "e")
    return cands


def _offline_word_gloss(word: str) -> str:
    """单词查词：词性 + 释义；未命中返回空串。"""
    for cand in _lemma_candidates(word.strip()):
        if cand in _EN_ZH:
            return _EN_ZH[cand]
    return ""


def _offline_phrase(text: str) -> str:
    """短语 / 分句直译：整段短语直查 → 内容词逐级查询后以「·」串联（直译提示）。"""
    phrase_hit = _PHRASES.get(_norm(text).lower().strip(" .?!,;:"))
    if phrase_hit:
        return phrase_hit
    words = re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*", text)
    glosses: list[str] = []
    for w in words:
        if w.lower() in _PHRASE_SKIP:
            continue
        g = _offline_word_gloss(w)
        if g:
            first = re.split(r"[；;，,、]", g)[0]
            glosses.append(_POS_PREFIX_RE.sub("", first).strip())
    return " · ".join(glosses)


def _offline_translate(text: str, direction: str) -> str:
    """离线兜底：句型 → 短语直查 → 分句 → 内容词直译；全生词时保留原文。"""
    text = _norm(text)
    if not text:
        return ""
    if direction == "zh2en":
        return _offline_zh2en(text)

    bare = text.rstrip(".!?。！？").strip()
    for pat, tpl in _OFFLINE_SENTENCE_PATTERNS:
        m = pat.match(bare)
        if m:
            x = _offline_phrase(m.group(1)) or m.group(1)
            return tpl(x)

    # 单词 / 复合词：直接输出完整词条（词性 + 多义项，如「n. 政府；治理」）
    if re.fullmatch(r"[A-Za-z][A-Za-z'’-]*", text):
        gloss = _offline_word_gloss(text)
        if gloss:
            return gloss

    phrase_hit = _PHRASES.get(text.lower()) or _PHRASES.get(bare.lower())
    if phrase_hit:
        return phrase_hit

    parts = [pt for pt in re.split(r"(?<=[.!?;:,])\s+", text) if pt.strip()]
    if len(parts) > 1:
        outs = []
        for pt in parts:
            hit = _PHRASES.get(pt.rstrip(".;,!?").lower())
            outs.append(hit or _offline_phrase(pt) or pt)
        return "；".join(outs)

    return _offline_phrase(text) or text


def _offline_zh2en(text: str) -> str:
    """中译英离线：反查表最长匹配替换；残留中文过多时如实告知能力边界。"""
    t = text.strip("。！？，、；：!?,.: ")
    if t in _ZH_EN:
        return _ZH_EN[t]
    out = text
    for zh in sorted(_ZH_EN, key=len, reverse=True):
        if zh in out:
            out = out.replace(zh, f" {_ZH_EN[zh]} ")
    cleaned = re.sub(r"\s+", " ", out).strip(" ,.")
    if _han_count(cleaned) > max(2, len(cleaned) // 3):
        return "（离线引擎暂不支持整句中译英：请联网使用 Edge 引擎，或在 .env 配置 OPENAI_API_KEY 获得高质量译文）"
    return cleaned or text


_ZH_EN = _build_zh_en()


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------
def translate_batch(items: list[str], direction: str) -> list[dict[str, Any]]:
    """段落级批量互译（双语排版数据源）：缓存 → LLM → Edge → 离线，逐级兜底。"""
    results: list[dict[str, Any] | None] = [None] * len(items)

    # 1. 缓存命中（秒回，零消耗）
    for i, text in enumerate(items):
        cached = _cache_get(text, direction)
        if cached:
            results[i] = cached

    # 2. LLM 批量（逐条质量校验，不合格的留给下一引擎）
    missing = [i for i, r in enumerate(results) if r is None]
    if missing:
        outs = _llm_translate_batch([items[i] for i in missing], direction)
        if outs:
            for i, dst in zip(missing, outs):
                dst = dst.strip()
                if _valid_translation(items[i], dst, direction):
                    results[i] = {"translation": dst, "engine": "llm", "cached": False}

    # 3. Edge 免 Key 在线引擎（逐条返回，失败条目留待离线兜底）
    missing = [i for i, r in enumerate(results) if r is None]
    if missing:
        try:
            outs = _edge_translate([items[i] for i in missing], direction)
            for i, dst in zip(missing, outs):
                if dst is None:
                    continue
                dst = dst.strip()
                if _valid_translation(items[i], dst, direction):
                    results[i] = {"translation": dst, "engine": "edge", "cached": False}
        except Exception:
            pass  # 网络 / 服务不可用：静默降级  # 网络 / 服务不可用：静默降级

    # 4. 离线词典兜底（输出原样接受，绝不留空）
    for i, r in enumerate(results):
        if r is None:
            results[i] = {
                "translation": _offline_translate(items[i], direction),
                "engine": "offline",
                "cached": False,
            }

    # 5. 回写缓存：仅持久化在线引擎（llm / edge）结果 —— 离线直译是降级产物，
    #    不落库，下次网络恢复时自动重译升级质量（离线查询本身零成本）
    for i, r in enumerate(results):
        if r and r.get("translation") and not r.get("cached") and r.get("engine") in ("llm", "edge"):
            _cache_put(items[i], direction, r["translation"], r["engine"])
    return [r or {"translation": "", "engine": "", "cached": False} for r in results]


def translate_text(text: str, direction: str) -> dict[str, Any]:
    """划词即时互译（单词 / 短语 / 整句）：单词走 Gloss 词典提示词。"""
    norm = _norm(text)
    if not norm:
        return {"translation": "", "engine": "", "cached": False}

    cached = _cache_get(norm, direction)
    if cached:
        return cached

    result: dict[str, Any] | None = None

    # 1. LLM（质量最高：单词出词性释义，句子出地道意译）
    dst = _llm_translate_text(norm, direction)
    if dst and _valid_translation(norm, dst, direction):
        result = {"translation": dst, "engine": "llm", "cached": False}

    # 2. Edge 免 Key 在线引擎
    if result is None:
        try:
            outs = _edge_translate([norm], direction)
            if outs and outs[0] is not None:
                dst = outs[0].strip()
                if _valid_translation(norm, dst, direction):
                    result = {"translation": dst, "engine": "edge", "cached": False}
        except Exception:
            pass

    # 3. 离线词典兜底（单词 / 短语释义稳定可缓存；整句直译降级产物不落库）
    if result is None:
        result = {
            "translation": _offline_translate(norm, direction),
            "engine": "offline",
            "cached": False,
        }

    if result.get("translation"):
        is_stable_lookup = len(re.findall(r"[A-Za-z0-9]+", norm)) <= 4 and len(norm) <= 40
        if result.get("engine") in ("llm", "edge") or is_stable_lookup:
            _cache_put(norm, direction, result["translation"], result["engine"])
    return result


def cache_stats() -> dict[str, int]:
    """翻译缓存规模（供健康检查 / 验证脚本观测）。"""
    try:
        _ensure_cache_table()
        from app.database import fetch_all

        rows = fetch_all(f"SELECT engine, COUNT(*) AS n FROM {_CACHE_TABLE} GROUP BY engine")
        by_engine = {row["engine"] or "unknown": int(row["n"]) for row in rows}
        return {"total": sum(by_engine.values()), "by_engine": by_engine}
    except Exception:
        return {"total": 0, "by_engine": {}}
