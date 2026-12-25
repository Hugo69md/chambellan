"""Speech-to-text on Groq's free Whisper. No local fallback (decided 2026-11-12)."""

from pathlib import Path
from typing import Any

import openai
import structlog

log = structlog.get_logger()
MODEL = "whisper-large-v3-turbo"


async def transcribe(client: Any, path: Path) -> str | None:
    """The transcript, or None when Groq is unavailable (the caller keeps the audio)."""
    if client is None:
        return None
    try:
        text = await client.audio.transcriptions.create(
            model=MODEL, file=path, response_format="text"
        )
    except openai.APIError as e:
        log.warning("stt_failed", status=getattr(e, "status_code", None))
        return None
    return str(text).strip()
