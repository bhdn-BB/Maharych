"""Shared wiring for the LLM evaluation: the production adapters, prompts and seed questions.

Everything here reuses voice_ai_service code paths instead of re-implementing them, so a
change to a prompt or to the Gemini adapter is measured by the next run:

- prompts:    services/interview/policy.py (question_instruction, assessment_criteria)
- generation: services/interview/generation.py (InterviewGeneration.question/summary)
- scoring:    services/interview/dialogue_model.py (DialogueModel.evaluate_audio)
- context:    services/interview/session.py (InterviewSession.context)
- provider:   infrastructure/llm/gemini_client.py, infrastructure/llm/gemini_speech.py
- settings:   core/config.py, read from voice_ai_service/.env
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
SERVICE_SRC = ROOT / "voice_ai_service" / "src"
if str(SERVICE_SRC) not in sys.path:
    sys.path.insert(0, str(SERVICE_SRC))

from voice_ai_service.core.config import Settings  # noqa: E402
from voice_ai_service.domain.models import Candidate, Grade, Position  # noqa: E402
from voice_ai_service.infrastructure.db.seeds.question_bank import question_bank_rows  # noqa: E402
from voice_ai_service.services.interview.policy import assessment_criteria, question_instruction  # noqa: E402
from voice_ai_service.services.interview.session import InterviewSession  # noqa: E402

AUDIO_DIR = Path(__file__).resolve().parent / "audio"
OUT = ROOT / "artifacts" / "test-report"
PLACEHOLDER_PREFIXES = ("your", "replace", "placeholder")


def settings(model_override: str | None = None, key_override: str | None = None) -> Settings:
    values = {}
    if model_override:
        values["gemini_model"] = model_override
    if key_override is not None:
        values["gemini_api_key"] = key_override
    return Settings(**values)


def has_real_key(cfg: Settings | None = None) -> bool:
    key = (cfg or settings()).gemini_api_key.strip()
    return bool(key) and not key.lower().startswith(PLACEHOLDER_PREFIXES)


# --------------------------------------------------------------------------- providers

def dialogue(cfg: Settings):
    """The same DialogueModel + InterviewGeneration pair the DI container builds (di/providers.py)."""
    from voice_ai_service.infrastructure.llm.gemini_client import GeminiClient
    from voice_ai_service.services.interview.dialogue_model import DialogueModel
    from voice_ai_service.services.interview.generation import InterviewGeneration

    model = DialogueModel(GeminiClient(api_key=cfg.gemini_api_key, model_name=cfg.gemini_model))
    return model, InterviewGeneration(model)


async def synthesize_wav(cfg: Settings, text: str, language: str, voice_id: str = "anna") -> bytes:
    """Gemini TTS as SpeechSynthesizer does it, but keeping the WAV (no MP3 step, no ffmpeg)."""
    from voice_ai_service.infrastructure.llm.gemini_speech import GeminiSpeechRepository
    from voice_ai_service.services.prompts import render_prompt
    from voice_ai_service.services.tts import VOICE_NAMES, SpeechSynthesizer

    response = await GeminiSpeechRepository().generate(
        cfg.gemini_api_key.strip(), cfg.gemini_tts_model, text, VOICE_NAMES[voice_id],
        render_prompt("tts_style", language="Ukrainian" if language == "uk" else "English").strip(),
    )
    return SpeechSynthesizer._extract_audio(response)


def silent_wav(seconds: float = 4.0, rate: int = 16000) -> bytes:
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(seconds * rate))
    return buffer.getvalue()


# --------------------------------------------------------------------------- interview inputs

def bank_rows() -> list[dict]:
    return question_bank_rows()


def bank_question(key: str, language: str) -> dict:
    for row in bank_rows():
        if row["key"] == key and row["language"] == language:
            return row
    raise KeyError(f"question bank key {key!r} ({language}) not found in the seeds")


def bank_for_topics(focus: str, language: str, role: str = "Backend") -> list[dict]:
    """First seed question per topic, preferring a role-specific one: what QuestionBankService would offer."""
    picked = {}
    for row in bank_rows():
        if row["focus"] != focus or row["language"] != language or row["role"] not in {"*", role}:
            continue
        current = picked.get(row["topic_index"])
        if current is None or (current["role"] == "*" and row["role"] == role):
            picked[row["topic_index"]] = row
    return [picked[index] for index in sorted(picked)]


PROFILE = {
    "name": "Eval", "surname": "Candidate", "email": "eval@example.com", "phone_number": "+380501234567",
    "years_of_experience": 3, "tech_stack": ["Go", "PostgreSQL", "Docker", "RabbitMQ"],
    "resume": "Backend engineer, 3 years: Go REST services, PostgreSQL, Docker, RabbitMQ.",
}


def state(focus: str, language: str, level: str = "middle", history=None) -> dict:
    """Minimal InterviewState with the keys the prompt builders and InterviewSession.context read."""
    title = "Backend"
    return {
        "focus": focus, "language": language, "clarification": False, "first_answer": "", "topic_answers": [],
        "candidate": Candidate(**PROFILE),
        "position": Position(title=title, description=f"{title} position", grade=Grade(level),
                             department="Engineering", required_experience=3),
        "conversation_history": list(history or []),
        "current_bank_question": None,
    }


def context(st: dict) -> dict:
    return InterviewSession.context(st)


def criteria_for(st: dict, reference: dict | None) -> str:
    st = {**st, "current_bank_question": reference}
    return assessment_criteria(st, context(st))


def question_prompt(st: dict, topic_index: int, reference: dict | None, clarification=False, follow_up=1):
    instruction = question_instruction(st["focus"], topic_index, clarification, bool(reference), follow_up, 2)
    ctx = context(st)
    if reference:
        ctx["question_bank_reference"] = {"question": reference["question"], "criteria": reference["criteria"]}
    return instruction, ctx


# --------------------------------------------------------------------------- pacing and timing

class RateLimiter:
    """At most ``rpm`` provider calls per minute (0 disables it); free-tier quotas are per minute."""

    def __init__(self, rpm: int) -> None:
        self.interval = 60.0 / rpm if rpm > 0 else 0.0
        self._next = 0.0

    async def wait(self) -> None:
        if not self.interval:
            return
        now = time.monotonic()
        if now < self._next:
            await asyncio.sleep(self._next - now)
        self._next = max(now, self._next) + self.interval


async def timed(limiter: RateLimiter, coro_factory):
    """Return (result, milliseconds, error string or None)."""
    await limiter.wait()
    started = time.perf_counter()
    try:
        result = await coro_factory()
        return result, round((time.perf_counter() - started) * 1000, 1), None
    except Exception as exc:  # the report records failures instead of aborting the run
        return None, round((time.perf_counter() - started) * 1000, 1), f"{type(exc).__name__}: {exc}"[:300]


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").lower() in {"1", "true", "yes"}
