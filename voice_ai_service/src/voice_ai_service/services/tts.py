"""Server-only Gemini TTS, converted to MP3 for the interview stream."""
import asyncio
import base64

from voice_ai_service.core.config import Settings
from voice_ai_service.interfaces.llm import Mp3Encoder, SpeechGateway
from voice_ai_service.services.prompts import render_prompt

VOICE_NAMES = {"anna": "Kore", "sophia": "Aoede", "daniel": "Charon", "alex": "Puck"}


class SpeechSynthesizer:
    """Request speech from the provider and convert the returned WAV for streaming."""

    def __init__(self, settings: Settings, gateway: SpeechGateway, encoder: Mp3Encoder) -> None:
        self.settings = settings
        self.gateway = gateway
        self.encoder = encoder

    async def synthesize(self, text: str, language: str, voice_id: str = "") -> bytes:
        settings = self.settings
        key = settings.gemini_api_key.strip()
        if not key or key.lower().startswith(("your", "replace", "placeholder")):
            raise RuntimeError("Gemini TTS is not configured")
        if language not in {"uk", "en"}:
            raise ValueError("Unsupported TTS language")
        if not text.strip() or len(text.encode("utf-8")) > 5000:
            raise ValueError("TTS input exceeds provider limit")

        if voice_id and voice_id not in VOICE_NAMES:
            raise ValueError("Unsupported TTS voice")
        voice = VOICE_NAMES[voice_id] if voice_id else (settings.tts_voice_uk if language == "uk" else settings.tts_voice_en)
        spoken_language = "Ukrainian" if language == "uk" else "English"
        response = await self.gateway.generate(
            key, settings.gemini_tts_model, text, voice,
            render_prompt("tts_style", language=spoken_language).strip(),
        )
        audio = self._extract_audio(response)
        return await asyncio.to_thread(self.encoder.encode, audio)

    @staticmethod
    def _extract_audio(response: dict) -> bytes:
        blocks = [
            content
            for step in response.get("steps", [])
            if step.get("type") == "model_output"
            for content in step.get("content", [])
            if content.get("type") == "audio"
        ]
        if not blocks or blocks[-1].get("mime_type") != "audio/wav":
            raise RuntimeError("Gemini TTS returned no WAV audio")
        audio = base64.b64decode(blocks[-1].get("data", ""), validate=True)
        if not audio or len(audio) > 16 * 1024 * 1024:
            raise RuntimeError("Gemini TTS returned empty or oversized audio")
        return audio
