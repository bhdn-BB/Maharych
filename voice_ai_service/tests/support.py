"""Builders that assemble services the way ``voice_ai_service.di.providers`` does, for unit tests."""
from unittest.mock import AsyncMock, Mock

from voice_ai_service.services.interview.generation import InterviewGeneration
from voice_ai_service.services.interview.lifecycle import InterviewLifecycleService
from voice_ai_service.services.interview.session import InterviewSession
from voice_ai_service.services.interview.storage import InterviewStorage
from voice_ai_service.services.interview.transition import InterviewTransition


def accepting_validator():
    """An AudioValidator stand-in that accepts every recording."""
    validator = Mock()
    validator.validate_async = AsyncMock()
    return validator


def build_session(llm, db, validator=None) -> InterviewSession:
    return InterviewSession(llm, db, InterviewGeneration(llm), validator or accepting_validator())


def build_transition(db, session) -> InterviewTransition:
    return InterviewTransition(db, session, InterviewStorage(db))


def build_lifecycle(db, session) -> InterviewLifecycleService:
    return InterviewLifecycleService(db, db, InterviewStorage(db), build_transition(db, session))


def fake_synthesizer(audio: bytes = b"mp3"):
    """A SpeechSynthesizer stand-in returning fixed MP3 bytes."""
    return Mock(synthesize=AsyncMock(return_value=audio))


def stub_container(transition_factory, synthesizer=None):
    """A dishka container for transport tests: each REQUEST scope gets ``transition_factory()``."""
    from dishka import Provider, Scope, make_async_container

    from voice_ai_service.services.tts import SpeechSynthesizer

    provider = Provider()
    provider.provide(lambda: transition_factory(), scope=Scope.REQUEST, provides=InterviewTransition)
    synthesizer = synthesizer or fake_synthesizer()
    provider.provide(lambda: synthesizer, scope=Scope.APP, provides=SpeechSynthesizer)
    return make_async_container(provider)
