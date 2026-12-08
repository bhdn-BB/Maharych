"""Ports to AI providers and media tooling, implemented in ``infrastructure``."""
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Iterator, Protocol

from voice_ai_service.domain.schemas import AudioEvaluationSchema, LLMArgs


class TextGenerator(Protocol):
    """Text generation used by dialogue nodes."""

    async def generate_response(self, llm_parameters: LLMArgs) -> Any: ...


class DialogueLLM(TextGenerator, Protocol):
    """Text and audio operations used by the dialogue coordinator."""

    async def evaluate_audio(
        self, audio: bytes, mime_type: str, question: str, criteria: str,
    ) -> AudioEvaluationSchema: ...


class BaseLLM(ABC):
    @abstractmethod
    async def generate(self, llm_parameters: LLMArgs) -> str:
        raise NotImplementedError

    @abstractmethod
    def generate_stream(self, llm_parameters: LLMArgs) -> AsyncIterator[str]:
        raise NotImplementedError


class SpeechGateway(Protocol):
    """Raw speech generation provider (returns the provider response payload)."""

    async def generate(self, api_key: str, model: str, text: str, voice: str, style: str) -> dict: ...


class AudioDecoder(Protocol):
    """Decode a recording to 16 kHz mono 16-bit PCM."""

    def decode(self, audio: bytes) -> bytes: ...


class Mp3Encoder(Protocol):
    """Encode WAV audio to MP3."""

    def encode(self, audio: bytes) -> bytes: ...


class DocumentReader(Protocol):
    """Yield text fragments of an uploaded document."""

    def read(self, data: bytes, kind: str) -> Iterator[str]: ...
