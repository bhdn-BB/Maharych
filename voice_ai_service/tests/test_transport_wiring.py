"""gRPC server lifecycle, FastAPI lifespan and the private voice/resume HTTP routes."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from dishka import Provider, Scope, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI

from voice_ai_service.domain.errors import ResumeTooLarge
from voice_ai_service.grpc.server import GrpcServer
from voice_ai_service.routers import resume as resume_router
from voice_ai_service.routers import voice as voice_router
from voice_ai_service.services.resume import ResumeService
from voice_ai_service.services.tts import SpeechSynthesizer


class GrpcServerTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_serves_ai_service_and_stop_is_idempotent(self):
        server = GrpcServer(make_async_container(Provider()), port=0)
        started = await server.start()
        self.assertIs(server._server, started)
        await server.stop(grace=0)
        self.assertIsNone(server._server)
        await server.stop(grace=0)  # second stop does nothing


class LifespanTest(unittest.IsolatedAsyncioTestCase):
    async def run_lifespan(self, run_outbox_relay: bool):
        from voice_ai_service import main

        settings = Mock(grpc_port=0, rabbitmq_url="amqp://unused", run_outbox_relay=run_outbox_relay)
        container = Mock(close=AsyncMock())
        app = FastAPI()
        app.state.settings, app.state.dishka_container = settings, container
        grpc_server = Mock(start=AsyncMock(), stop=AsyncMock())

        async def wait_for_stop(stop):
            await stop.wait()

        worker = Mock(return_value=Mock(run=wait_for_stop))
        with patch.object(main, "GrpcServer", return_value=grpc_server), \
                patch.object(main, "FeedbackPublisher", worker), \
                patch.object(main, "InterviewFinishConsumer", worker):
            async with main.lifespan(app):
                self.assertFalse(app.state.finisher.done())
                self.assertEqual(hasattr(app.state, "publisher"), run_outbox_relay)
        grpc_server.start.assert_awaited_once()
        grpc_server.stop.assert_awaited_once()
        container.close.assert_awaited_once()
        self.assertTrue(app.state.finisher.done())

    async def test_lifespan_starts_and_stops_background_work(self):
        await self.run_lifespan(run_outbox_relay=False)

    async def test_lifespan_with_in_process_outbox_relay(self):
        await self.run_lifespan(run_outbox_relay=True)

    async def test_cancel_swallows_cancellation(self):
        from voice_ai_service.main import _cancel

        task = asyncio.create_task(asyncio.sleep(60))
        await _cancel(task)
        self.assertTrue(task.cancelled())

    async def test_create_app_serves_health_and_private_routes(self):
        from voice_ai_service.main import create_app

        settings = Mock(log_level="WARNING", app_title="t", app_version="9.9", debug=False)
        app = create_app(settings, make_async_container(Provider()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            health = await client.get("/health")
            self.assertEqual(health.json(), {"status": "ok", "version": "9.9"})
            self.assertEqual((await client.get("/voices/nobody/preview")).status_code, 404)

def client_for(router, provides, instance):
    app = FastAPI()
    app.include_router(router)
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: instance, provides=provides)
    setup_dishka(make_async_container(provider), app)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


class VoicePreviewTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.synthesizer = Mock(synthesize=AsyncMock(return_value=b"mp3"))
        self.client = client_for(voice_router.router, SpeechSynthesizer, self.synthesizer)
        self.addAsyncCleanup(self.client.aclose)
        self.voice = next(iter(voice_router.VOICE_NAMES))

    async def test_preview_returns_uncached_mp3_in_requested_language(self):
        response = await self.client.get(f"/voices/{self.voice}/preview", params={"language": "uk"})
        self.assertEqual((response.status_code, response.content), (200, b"mp3"))
        self.assertEqual(response.headers["cache-control"], "no-store")
        text, language, voice = self.synthesizer.synthesize.await_args.args
        self.assertEqual((language, voice), ("uk", self.voice))
        self.assertIn("Вітаю", text)
        english = await self.client.get(f"/voices/{self.voice}/preview", params={"language": "en"})
        self.assertEqual(english.status_code, 200)

    async def test_unknown_voice_or_language_is_rejected(self):
        self.assertEqual((await self.client.get("/voices/nobody/preview", params={"language": "uk"})).status_code, 400)
        self.assertEqual((await self.client.get(f"/voices/{self.voice}/preview", params={"language": "de"})).status_code, 400)
        self.synthesizer.synthesize.assert_not_awaited()

    async def test_provider_failure_is_503_without_details(self):
        self.synthesizer.synthesize.side_effect = RuntimeError("quota secret")
        response = await self.client.get(f"/voices/{self.voice}/preview", params={"language": "en"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("quota secret", response.text)


class ResumeParseRouteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = Mock(read_stream=AsyncMock(return_value="CV text"))
        self.client = client_for(resume_router.router, ResumeService, self.service)
        self.addAsyncCleanup(self.client.aclose)

    async def post(self):
        return await self.client.post("/resume/parse", params={"kind": "pdf"}, content=b"%PDF-1.7")

    async def test_returns_extracted_text(self):
        response = await self.post()
        self.assertEqual((response.status_code, response.json()), (200, {"text": "CV text"}))

    async def test_errors_map_to_client_statuses(self):
        for error, status in ((ResumeTooLarge("File exceeds 5 MiB"), 413), (ValueError("Invalid PDF file"), 400),
                              (RuntimeError("parser crashed"), 400)):
            self.service.read_stream.side_effect = error
            response = await self.post()
            self.assertEqual(response.status_code, status, error)
        self.assertNotIn("parser crashed", response.text)


if __name__ == "__main__":
    unittest.main()
