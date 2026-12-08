import unittest
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from dishka import Provider, Scope, make_async_container

from voice_ai_service.infrastructure.broker.feedback_publisher import (
    FeedbackPublisher, ROUTING_KEY, publish_request,
)
from voice_ai_service.interfaces.repositories import FeedbackReader, OutboxRepository

MODULE = "voice_ai_service.infrastructure.broker.feedback_publisher"


def make_db(pending):
    return SimpleNamespace(build_feedback_event=AsyncMock(side_effect=lambda i: {"interview_id": i, "feedback": {}, "questions": []}),
                           outbox=SimpleNamespace(
        pending=AsyncMock(return_value=pending), mark_published=AsyncMock(),
        mark_failed=AsyncMock(), commit=AsyncMock(),
    ))


def container_for(db):
    """Each REQUEST scope yields the same fake reader/outbox pair (one shared session in production)."""
    provider = Provider(scope=Scope.REQUEST)
    provider.provide(lambda: db, provides=FeedbackReader)
    provider.provide(lambda: db.outbox, provides=OutboxRepository)
    return make_async_container(provider)


class FeedbackPublisherTest(unittest.IsolatedAsyncioTestCase):
    async def test_marks_only_after_successful_publication(self):
        request = SimpleNamespace(interview_id="628b8e76-c5ab-4d67-854c-70c31b2eca16")
        publish = AsyncMock(side_effect=RuntimeError("broker unavailable"))
        db = make_db([])
        exchange = SimpleNamespace(publish=publish)

        with self.assertRaises(RuntimeError):
            await publish_request(exchange, db, db.outbox, request)
        db.outbox.mark_published.assert_not_awaited()

        publish.side_effect = None
        await publish_request(exchange, db, db.outbox, request)
        self.assertEqual(publish.await_args.kwargs["routing_key"], ROUTING_KEY)
        db.outbox.mark_published.assert_awaited_once_with(request)

    async def test_failing_row_does_not_block_rest_of_batch(self):
        bad, good = SimpleNamespace(interview_id="bad"), SimpleNamespace(interview_id="good")
        db = make_db([bad, good])
        publish = AsyncMock(side_effect=[RuntimeError("nack"), None])

        container = container_for(db)
        self.addAsyncCleanup(container.close)
        await FeedbackPublisher(container, "amqp://example")._publish_batch(SimpleNamespace(publish=publish))

        db.outbox.mark_published.assert_awaited_once_with(good)
        self.assertEqual(db.outbox.mark_failed.await_args.args[0], bad)
        db.outbox.commit.assert_awaited_once()

    async def test_publishes_pending_batch_and_closes_connection_on_stop(self):
        stop = asyncio.Event()
        request = SimpleNamespace(interview_id="interview-id")
        db = make_db([request])

        async def publish(*args, **kwargs):
            stop.set()

        exchange = SimpleNamespace(publish=AsyncMock(side_effect=publish))
        channel = SimpleNamespace()
        connection = SimpleNamespace(channel=AsyncMock(return_value=channel), close=AsyncMock())

        container = container_for(db)
        self.addAsyncCleanup(container.close)
        topology = AsyncMock(return_value=exchange)
        connect = AsyncMock(return_value=connection)
        with patch(f"{MODULE}.aio_pika.connect_robust", connect), patch(f"{MODULE}.declare_topology", topology):
            await FeedbackPublisher(container, "amqp://example").run(stop)

        self.assertEqual(connect.await_args.args[0], "amqp://example")
        topology.assert_awaited_once_with(channel)
        db.outbox.mark_published.assert_awaited_once_with(request)
        connection.close.assert_awaited_once()


class HealthEndpointTest(unittest.IsolatedAsyncioTestCase):
    async def test_health_reports_a_dead_relay(self):
        from fastapi import Response
        from voice_ai_service.main import app
        from voice_ai_service.routers.health import health_check

        request = SimpleNamespace(app=app)

        async def stopped():
            return None

        task = asyncio.ensure_future(stopped())
        await task
        app.state.publisher = task
        response = Response()
        body = await health_check(request, response)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(body["status"], "publisher_stopped")

        app.state.publisher = asyncio.ensure_future(asyncio.sleep(10))
        try:
            response = Response()
            self.assertEqual((await health_check(request, response))["status"], "ok")
            self.assertNotEqual(response.status_code, 503)
        finally:
            app.state.publisher.cancel()
            del app.state.publisher


class RelayProcessTest(unittest.IsolatedAsyncioTestCase):
    async def test_relay_exits_nonzero_when_publisher_dies_and_zero_on_clean_stop(self):
        from voice_ai_service import relay

        def publisher(run):
            return lambda container, url: SimpleNamespace(run=run)

        with patch.object(relay, "FeedbackPublisher", publisher(AsyncMock(side_effect=RuntimeError("boom")))):
            self.assertEqual(await relay.run(), 1)

        async def until_stopped(stop):
            asyncio.get_running_loop().call_later(0.05, stop.set)
            await stop.wait()

        with patch.object(relay, "FeedbackPublisher", publisher(until_stopped)):
            self.assertEqual(await relay.run(), 0)

    def test_heartbeat_touches_file(self):
        import os, tempfile
        from voice_ai_service import relay

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "hb")
            relay.touch(path)
            self.assertTrue(os.path.exists(path))
