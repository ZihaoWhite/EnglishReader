"""朗读语音接口（/api/tts · Azure Neural 神经语音）。

- GET /api/tts/sentence?text=&voice=&rate=
    合成单句并直接返回 audio/mpeg 字节流。采用 GET + immutable 缓存头：
    内容由 (voice, rate, text) 寻址，结果天然不可变，浏览器可安全长缓存，
    <audio preload="auto"> 即可实现零成本预取下一句（播客级无缝衔接）。
    服务端另有磁盘 + LRU 两级缓存（见 services/tts_service.py）。
- GET /api/tts/voices
    下发可用 Neural 发音人清单（前端 popover 单一数据源）。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Response

from app.models import success
from app.services import tts_service
from app.services.tts_service import TTSSynthesisError

router = APIRouter(prefix="/api/tts", tags=["tts"])

# 发音人性别标签（与 NEURAL_VOICES 同源维护）
_VOICE_GENDER = {
    "en-US-AriaNeural": "female",
    "en-US-JennyNeural": "female",
    "en-US-ChristopherNeural": "male",
    "en-US-GuyNeural": "male",
    "en-GB-SoniaNeural": "female",
    "en-GB-RyanNeural": "male",
}


@router.get("/sentence")
async def synthesize_sentence(
    text: str = Query(..., min_length=1, max_length=800, description="待合成句子"),
    voice: str = Query("en-US-AriaNeural", description="Azure Neural 发音人"),
    rate: float = Query(1.0, ge=0.5, le=2.0, description="语速倍率 0.75/1.0/1.25"),
):
    """合成一句神经语音，返回不可变缓存的高保真 MP3 音频流。"""
    try:
        audio = await tts_service.synthesize(text=text, voice=voice, rate=rate)
    except TTSSynthesisError as exc:
        raise HTTPException(status_code=503, detail=f"神经语音暂时不可用：{exc}") from exc
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@router.get("/voices")
def list_voices():
    """可用 Neural 发音人清单（id + 语言 + 性别标签）。"""
    items = [
        {"id": vid, "lang": lang, "gender": _VOICE_GENDER.get(vid, "female")}
        for vid, lang in tts_service.NEURAL_VOICES.items()
    ]
    return success(data={"items": items})
