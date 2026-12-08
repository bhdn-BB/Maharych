from contextlib import asynccontextmanager
import asyncio
import logging

from dishka import AsyncContainer
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI

from voice_ai_service.core.config import Settings, get_settings
from voice_ai_service.di.container import make_container
from voice_ai_service.grpc.server import GrpcServer
from voice_ai_service.infrastructure.broker.feedback_publisher import FeedbackPublisher
from voice_ai_service.infrastructure.broker.finish_consumer import InterviewFinishConsumer
from voice_ai_service.routers import health, interview, resume, voice

logger = logging.getLogger(__name__)


async def _cancel(task: asyncio.Task) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    container: AsyncContainer = app.state.dishka_container
    grpc_server = GrpcServer(container, port=settings.grpc_port)
    logger.info("Starting gRPC server on port %d", settings.grpc_port)
    await grpc_server.start()
    stop = asyncio.Event()
    # The outbox relay normally runs as a separate process (voice_ai_service.relay); keep the
    # in-process task only as a single-container fallback.
    publisher = (
        asyncio.create_task(FeedbackPublisher(container, settings.rabbitmq_url).run(stop))
        if settings.run_outbox_relay
        else None
    )
    if publisher is not None:
        app.state.publisher = publisher
    finisher = asyncio.create_task(InterviewFinishConsumer(container, settings.rabbitmq_url).run(stop))
    app.state.finisher = finisher
    try:
        yield
    finally:
        stop.set()
        for task in (t for t in (publisher, finisher) if t is not None):
            await _cancel(task)
        logger.info("Stopping gRPC server")
        await grpc_server.stop()
        await container.close()


def create_app(settings: Settings | None = None, container: AsyncContainer | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    app = FastAPI(
        title=settings.app_title,
        version=settings.app_version,
        debug=settings.debug,
        lifespan=lifespan,
    )
    app.state.settings = settings
    # No CORS: this service is private to the Compose network (browsers reach it only via the Go API).
    app.include_router(health.router)
    app.include_router(interview.router, prefix="/api/v1")
    app.include_router(resume.router, prefix="/api/v1")
    app.include_router(voice.router, prefix="/api/v1")
    setup_dishka(container or make_container(settings), app)
    return app


app = create_app()
