"""LLM 客户端服务：兼容 OpenAI Chat Completions 协议（Milestone 3，PLAN.md 4.5）。

- 读取 config.py 的 OPENAI_API_BASE / OPENAI_API_KEY / OPENAI_MODEL，全部支持 .env 覆盖；
- 仅依赖 httpx 与标准库，任何兼容 OpenAI 协议的服务均可接入
  （OpenAI / DeepSeek / Moonshot / 本地 Ollama / LM Studio 等）；
- 未配置 Key 时 is_configured() 为 False，上层路由负责友好降级，不影响其余功能；
- Prompt 预设：长难句四合一分析（S-V-O 主干 / 中文意译 / 从句分析 / 同义替换），
  要求模型严格输出 JSON，并做容错提取与结构归一化，保证前端拿到完整字段。
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from config import (
    LLM_MAX_TOKENS,
    LLM_TIMEOUT,
    OPENAI_API_BASE,
    OPENAI_API_KEY,
    OPENAI_MODEL,
)


class LLMError(Exception):
    """LLM 调用失败（网络 / 超时 / 非法响应）；message 已面向用户，可直接展示。"""


class LLMNotConfigured(LLMError):
    """尚未配置 OPENAI_API_KEY。"""


def is_configured() -> bool:
    """是否已具备调用 LLM 的最低配置（仅要求 Key 非空）。"""
    return bool(OPENAI_API_KEY.strip())


# ---------------------------------------------------------------------------
# Prompt 模板（PLAN.md 4.5 预设：拆主干 → 意译 → 从句 → 同义替换）
# ---------------------------------------------------------------------------
_SYSTEM_PROMPT = """\
You are an expert English linguistics tutor for advanced Chinese learners of English.
Analyse the given English sentence and reply with ONLY one JSON object — no markdown
fences, no commentary before or after — with exactly this shape:

{
  "svo_breakdown": {"subject": "...", "verb": "...", "object": "..."},
  "chinese_translation": "...",
  "clause_analysis": "...",
  "paraphrases": ["...", "..."]
}

Rules:
1. svo_breakdown: extract ONLY the main-clause trunk (Subject / Verb / Object).
   - "verb" is the main verb phrase, tightly including bound adverbs or auxiliaries
     (e.g. "finally produced").
   - If the sentence has no object, set "object" to "".
   - Keep each part in the original English, verbatim from the sentence.
2. chinese_translation: a natural, idiomatic Chinese rendering of the whole sentence
   (意译). Do NOT translate word by word; reorder clauses the way Chinese reads best.
3. clause_analysis: in natural Chinese, explain the clauses and modifiers outside the
   main trunk (定语从句 / 状语从句 / 宾语从句 / 分词短语 / 同位语 etc.), what each
   modifies, and any inversion or ellipsis tricks worth noticing.
4. paraphrases: 2-3 full-sentence English rewrites that preserve the original meaning
   but use different vocabulary and structures (同义替换), as plain strings.
5. All explanatory fields (chinese_translation, clause_analysis) must be written in
   natural Chinese; svo_breakdown and paraphrases stay in English.
"""


# ---------------------------------------------------------------------------
# 响应解析与归一化
# ---------------------------------------------------------------------------
def _extract_json(content: str) -> dict[str, Any]:
    """从模型输出中容错地提取 JSON 对象（兼容 ```json 围栏与前后赘述）。"""
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)

    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise LLMError("LLM 返回内容不包含有效 JSON，请稍后重试或更换模型。")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError("LLM 返回的 JSON 无法解析，请稍后重试或更换模型。") from exc
    if not isinstance(data, dict):
        raise LLMError("LLM 返回的 JSON 结构异常，请稍后重试。")
    return data


def _clean_str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def normalize_analysis(data: Any) -> dict[str, Any]:
    """把任意来源（模型输出 / 数据库缓存）的分析结果归一化为前端约定结构。

    缺失字段补空值而非报错：缓存写入时间较早、模型偷懒漏字段时依然可渲染。
    """
    if not isinstance(data, dict):
        data = {}
    svo = data.get("svo_breakdown")
    if not isinstance(svo, dict):
        svo = {}

    paraphrases = data.get("paraphrases") or []
    if isinstance(paraphrases, str):
        paraphrases = [paraphrases]
    if not isinstance(paraphrases, list):
        paraphrases = []
    cleaned = [_clean_str(p) for p in paraphrases]
    cleaned = [p for p in cleaned if p][:5]

    return {
        "svo_breakdown": {
            "subject": _clean_str(svo.get("subject")),
            "verb": _clean_str(svo.get("verb")),
            "object": _clean_str(svo.get("object")),
        },
        "chinese_translation": _clean_str(data.get("chinese_translation")),
        "clause_analysis": _clean_str(data.get("clause_analysis")),
        "paraphrases": cleaned,
    }


# ---------------------------------------------------------------------------
# 对外主入口：长难句四合一分析
# ---------------------------------------------------------------------------
def analyze_sentence(sentence: str) -> dict[str, Any]:
    """调用兼容 OpenAI 协议的 Chat Completions 接口，返回归一化后的分析结果。

    失败统一抛出 LLMError（含 LLMNotConfigured），由上层路由转成 HTTP 友好提示。
    """
    if not is_configured():
        raise LLMNotConfigured("未配置 OPENAI_API_KEY。")

    # OPENAI_API_BASE 需含版本前缀（如 https://api.openai.com/v1 或 http://localhost:11434/v1）
    url = OPENAI_API_BASE.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY.strip()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": OPENAI_MODEL,
        "temperature": 0.2,
        "max_tokens": LLM_MAX_TOKENS,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Analyse this English sentence:\n\n{sentence.strip()}",
            },
        ],
    }

    try:
        with httpx.Client(timeout=LLM_TIMEOUT) as client:
            response = client.post(url, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise LLMError(
            f"LLM 请求超时（{LLM_TIMEOUT:g}s）。请检查网络或本地模型服务后重试。"
        ) from exc
    except httpx.HTTPError as exc:
        raise LLMError(
            f"无法连接 LLM 服务（{OPENAI_API_BASE}）：{exc.__class__.__name__}"
        ) from exc

    if response.status_code >= 400:
        snippet = response.text[:300].replace("\n", " ").strip()
        raise LLMError(f"LLM 服务返回错误 {response.status_code}：{snippet or '无响应体'}")

    try:
        body = response.json()
        content = body["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError("LLM 响应格式异常：缺少 choices[0].message.content。") from exc

    if not content or not content.strip():
        raise LLMError("LLM 返回了空内容，请稍后重试或更换 OPENAI_MODEL。")

    return normalize_analysis(_extract_json(content))
