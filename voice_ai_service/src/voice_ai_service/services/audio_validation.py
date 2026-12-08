"""Validate bounded WebM recordings before sending them to the provider."""

import array
import asyncio
import logging
import math

from voice_ai_service.domain.errors import SilentAudioError
from voice_ai_service.interfaces.llm import AudioDecoder

__all__ = ["AudioValidator", "SilentAudioError", "voiced_seconds"]

SAMPLE_RATE = 16000
FRAME = SAMPLE_RATE // 50          # 20 ms frames
VOICE_RMS = 200                    # about -44 dBFS for 16-bit PCM; hiss stays below ~100
MIN_VOICED_SECONDS = 0.75

logger = logging.getLogger(__name__)


def peak_rms(pcm: bytes) -> int:
    """Loudest 20 ms frame RMS of 16-bit mono PCM (diagnostics only, never content)."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    peak = 0.0
    for start in range(0, len(samples) - FRAME + 1, FRAME):
        frame = samples[start:start + FRAME]
        peak = max(peak, math.sqrt(sum(x * x for x in frame) / FRAME))
    return int(peak)


def voiced_seconds(pcm: bytes, stop_at: float | None = None) -> float:
    """Seconds of 16-bit mono PCM whose 20 ms RMS is above the speech threshold
    (counting stops early once ``stop_at`` seconds are found)."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    voiced = 0
    for start in range(0, len(samples) - FRAME + 1, FRAME):
        frame = samples[start:start + FRAME]
        if math.sqrt(sum(x * x for x in frame) / FRAME) >= VOICE_RMS:
            voiced += 1
            if stop_at is not None and voiced * FRAME / SAMPLE_RATE >= stop_at:
                break
    return voiced * FRAME / SAMPLE_RATE


class AudioValidator:
    """Check the container and decoded duration of an interview recording."""

    def __init__(self, decoder: AudioDecoder) -> None:
        self._decoder = decoder

    def validate(self, audio: bytes, mime_type: str) -> None:
        if mime_type.split(";")[0] != "audio/webm" or not audio or len(audio) > 8 * 1024 * 1024:
            raise ValueError("Expected a complete WebM recording of at most 8 MiB")
        if not audio.startswith(b"\x1a\x45\xdf\xa3"):
            raise ValueError("Invalid WebM header")
        decoded = self._decoder.decode(audio)
        if not decoded or len(decoded) > 120.1 * 16000 * 2:
            raise ValueError("Recording is invalid or exceeds 120 seconds")
        voiced = voiced_seconds(decoded, stop_at=MIN_VOICED_SECONDS)
        if voiced < MIN_VOICED_SECONDS:
            logger.warning("Silent recording rejected: bytes=%d decoded_s=%.2f voiced_s=%.2f peak_rms=%d threshold=%d",
                           len(audio), len(decoded) / (SAMPLE_RATE * 2), voiced, peak_rms(decoded), VOICE_RMS)
            raise SilentAudioError("No speech detected in the recording")

    async def validate_async(self, audio: bytes, mime_type: str) -> None:
        await asyncio.to_thread(self.validate, audio, mime_type)
