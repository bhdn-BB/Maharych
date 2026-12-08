"""dishka providers: how every layer is assembled.

Scopes:
- ``APP`` — process-wide singletons: settings, DB engine/pool, provider clients, stateless services.
- ``REQUEST`` — one unit of work (HTTP request, gRPC stream message, broker message, outbox batch):
  a single database session and everything that must share it.
"""
from collections.abc import AsyncIterator

from dishka import AnyOf, Provider, Scope, from_context, provide
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from voice_ai_service.core.config import Settings
from voice_ai_service.infrastructure.audio.ffmpeg import FFmpegAudioDecoder, FFmpegMp3Encoder
from voice_ai_service.infrastructure.db.repositories.feedback_outbox import FeedbackOutboxRepository
from voice_ai_service.infrastructure.db.repositories.postgresql import PostgreSQL
from voice_ai_service.infrastructure.documents.resume_loader import ResumeDocumentRepository
from voice_ai_service.infrastructure.llm.gemini_client import GeminiClient
from voice_ai_service.infrastructure.llm.gemini_speech import GeminiSpeechRepository
from voice_ai_service.interfaces.llm import (
    AudioDecoder, BaseLLM, DialogueLLM, DocumentReader, Mp3Encoder, SpeechGateway,
)
from voice_ai_service.interfaces.repositories import (
    FeedbackReader, InterviewStore, OutboxRepository, QuestionRecordWriter,
)
from voice_ai_service.services.audio_validation import AudioValidator
from voice_ai_service.services.interview.dialogue_model import DialogueModel
from voice_ai_service.services.interview.generation import InterviewGeneration
from voice_ai_service.services.interview.lifecycle import InterviewLifecycleService
from voice_ai_service.services.interview.session import InterviewSession
from voice_ai_service.services.interview.storage import InterviewStorage
from voice_ai_service.services.interview.transition import InterviewTransition
from voice_ai_service.services.resume import ResumeService
from voice_ai_service.services.tts import SpeechSynthesizer


class ConfigProvider(Provider):
    settings = from_context(provides=Settings, scope=Scope.APP)


class DatabaseProvider(Provider):
    @provide(scope=Scope.APP)
    async def engine(self, settings: Settings) -> AsyncIterator[AsyncEngine]:
        # Each in-flight answer holds a connection for the duration of its Gemini calls, so size the
        # pool for concurrent interviews, drop dead connections and fail fast instead of hanging.
        engine = create_async_engine(
            settings.DATABASE_URL, echo=False,
            pool_size=10, max_overflow=10, pool_timeout=30, pool_pre_ping=True, pool_recycle=1800,
        )
        yield engine
        await engine.dispose()

    @provide(scope=Scope.APP)
    def session_factory(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    @provide(scope=Scope.REQUEST)
    async def session(self, factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    postgresql = provide(
        PostgreSQL, scope=Scope.REQUEST,
        provides=AnyOf[PostgreSQL, InterviewStore, QuestionRecordWriter, FeedbackReader],
    )
    outbox = provide(
        FeedbackOutboxRepository, scope=Scope.REQUEST,
        provides=AnyOf[FeedbackOutboxRepository, OutboxRepository],
    )


class GatewayProvider(Provider):
    scope = Scope.APP

    @provide(provides=AnyOf[GeminiClient, BaseLLM])
    def gemini(self, settings: Settings) -> GeminiClient:
        return GeminiClient(api_key=settings.gemini_api_key, model_name=settings.gemini_model)

    speech = provide(GeminiSpeechRepository, provides=AnyOf[GeminiSpeechRepository, SpeechGateway])
    decoder = provide(FFmpegAudioDecoder, provides=AnyOf[FFmpegAudioDecoder, AudioDecoder])
    encoder = provide(FFmpegMp3Encoder, provides=AnyOf[FFmpegMp3Encoder, Mp3Encoder])
    documents = provide(ResumeDocumentRepository, provides=AnyOf[ResumeDocumentRepository, DocumentReader])


class ServiceProvider(Provider):
    @provide(scope=Scope.APP, provides=AnyOf[DialogueModel, DialogueLLM])
    def dialogue_model(self, client: GeminiClient) -> DialogueModel:
        return DialogueModel(client)

    @provide(scope=Scope.APP)
    def generation(self, llm: DialogueLLM) -> InterviewGeneration:
        # The LangChain agent is stateless per call, so it is built once per process.
        return InterviewGeneration(llm)

    audio_validator = provide(AudioValidator, scope=Scope.APP)
    synthesizer = provide(SpeechSynthesizer, scope=Scope.APP)
    resume = provide(ResumeService, scope=Scope.APP)

    session = provide(InterviewSession, scope=Scope.REQUEST)
    storage = provide(InterviewStorage, scope=Scope.REQUEST)
    transition = provide(InterviewTransition, scope=Scope.REQUEST)
    lifecycle = provide(InterviewLifecycleService, scope=Scope.REQUEST)


def app_providers() -> list[Provider]:
    return [ConfigProvider(), DatabaseProvider(), GatewayProvider(), ServiceProvider()]
