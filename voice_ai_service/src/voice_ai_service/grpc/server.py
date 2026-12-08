"""gRPC server lifecycle, started alongside FastAPI in the app lifespan."""
from __future__ import annotations

import logging

import grpc.aio
from dishka import AsyncContainer

from voice_ai_service.grpc.genproto.ai_service.v1 import ai_service_pb2_grpc
from voice_ai_service.grpc.servicer import AIServiceServicer

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 10 * 1024 * 1024  # 10 MB for audio chunks


class GrpcServer:
    def __init__(self, container: AsyncContainer, port: int = 50051) -> None:
        self._container = container
        self._port = port
        self._server: grpc.aio.Server | None = None

    async def start(self) -> grpc.aio.Server:
        """Create and start the async gRPC server."""
        server = grpc.aio.server(
            options=[
                ("grpc.max_receive_message_length", MAX_MESSAGE_LENGTH),
                ("grpc.max_send_message_length", MAX_MESSAGE_LENGTH),
            ],
        )
        ai_service_pb2_grpc.add_AIServiceServicer_to_server(AIServiceServicer(self._container), server)
        listen_addr = f"[::]:{self._port}"
        server.add_insecure_port(listen_addr)
        await server.start()
        self._server = server
        logger.info("gRPC server started on %s", listen_addr)
        return server

    async def stop(self, grace: float = 5.0) -> None:
        """Gracefully stop the gRPC server."""
        if self._server is not None:
            logger.info("Stopping gRPC server (grace=%.1fs)…", grace)
            await self._server.stop(grace)
            self._server = None
            logger.info("gRPC server stopped")
