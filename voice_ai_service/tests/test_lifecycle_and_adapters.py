"""Interview lifecycle edge cases, broker run loops, FFmpeg adapters and resume validation."""
import asyncio
import io
import subprocess
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from dishka import Provider, Scope, make_async_container

from voice_ai_service.domain.errors import InvalidInterviewID, ReportNotFound
from voice_ai_service.infrastructure.audio.ffmpeg import FFmpegAudioDecoder, FFmpegMp3Encoder
from voice_ai_service.infrastructure.broker import feedback_publisher, finish_consumer
from voice_ai_service.services.interview.lifecycle import InterviewLifecycleService, normalize_interview_id
from voice_ai_service.services.resume import MAX_FILE_BYTES, ResumeService, ResumeTooLarge

INTERVIEW_ID = "628b8e76-c5ab-4d67-854c-70c31b2eca16"


def lifecycle(**overrides):
    store = Mock(lock_interview=AsyncMock(return_value=None), delete_interview=AsyncMock(),
                 commit=AsyncMock(), rollback=AsyncMock())
    reports = Mock(find_feedback_by_interview_id=AsyncMock(return_value=None),
                   find_report_pdf_by_interview_id=AsyncMock(return_value=None))
    storage = Mock(reserve_abandoned=AsyncMock(return_value="conversation"), load=Mock(return_value=None),
                   mark_abandoned=AsyncMock())
    transition = Mock(finish_state=AsyncMock())
    parts = dict(store=store, feedback=reports, storage=storage, transition=transition)
    parts.update(overrides)
    return InterviewLifecycleService(**parts), parts


class LifecycleTest(unittest.IsolatedAsyncioTestCase):
    def test_normalize_rejects_non_uuid(self):
        self.assertEqual(normalize_interview_id(INTERVIEW_ID.upper()), INTERVIEW_ID)
        for value in ("abc", None):
            with self.assertRaises(InvalidInterviewID):
                normalize_interview_id(value)

    async def test_finish_without_saved_state_marks_interview_abandoned(self):
        service, parts = lifecycle()
        self.assertEqual(await service.finish(INTERVIEW_ID), "abandoned")
        parts["storage"].reserve_abandoned.assert_awaited_once_with(INTERVIEW_ID)
        parts["storage"].mark_abandoned.assert_awaited_once_with("conversation")
        parts["transition"].finish_state.assert_not_awaited()

    async def test_finish_existing_state_runs_transition(self):
        service, parts = lifecycle()
        parts["store"].lock_interview.return_value = "locked"
        parts["storage"].load.return_value = {"stage": "finished"}
        self.assertEqual(await service.finish(INTERVIEW_ID), "finished")
        parts["storage"].reserve_abandoned.assert_not_awaited()
        parts["transition"].finish_state.assert_awaited_once()

    async def test_delete_commits_or_rolls_back(self):
        service, parts = lifecycle()
        await service.delete(INTERVIEW_ID)
        parts["store"].commit.assert_awaited_once()
        parts["store"].delete_interview.side_effect = RuntimeError("db down")
        with self.assertRaises(RuntimeError):
            await service.delete(INTERVIEW_ID)
        parts["store"].rollback.assert_awaited_once()

    async def test_missing_reports_raise_not_found_and_found_ones_are_returned(self):
        service, parts = lifecycle()
        with self.assertRaises(ReportNotFound):
            await service.feedback(INTERVIEW_ID)
        with self.assertRaises(ReportNotFound):
            await service.report_pdf(INTERVIEW_ID)
        parts["feedback"].find_feedback_by_interview_id.return_value = {"overall_score": 70}
        parts["feedback"].find_report_pdf_by_interview_id.return_value = b"%PDF"
        self.assertEqual(await service.feedback(INTERVIEW_ID), {"overall_score": 70})
        self.assertEqual(await service.report_pdf(INTERVIEW_ID), b"%PDF")


def fake_channel():
    queue = Mock(bind=AsyncMock(), consume=AsyncMock())
    exchange = Mock()
    return Mock(declare_exchange=AsyncMock(return_value=exchange), declare_queue=AsyncMock(return_value=queue),
                set_qos=AsyncMock()), exchange, queue


class BrokerTopologyTest(unittest.IsolatedAsyncioTestCase):
    async def test_finish_topology_has_retry_queue_and_dead_letters(self):
        channel, exchange, queue = fake_channel()
        events, declared = await finish_consumer.declare_topology(channel)
        self.assertIs(events, exchange)
        self.assertIs(declared, queue)
        queues = {call.args[0]: call.kwargs.get("arguments") for call in channel.declare_queue.await_args_list}
        self.assertEqual(queues[finish_consumer.FINISH_RETRY_QUEUE]["x-message-ttl"], finish_consumer.RETRY_DELAY_MS)
        self.assertEqual(queues[finish_consumer.FINISH_QUEUE]["x-dead-letter-exchange"], finish_consumer.DLX_EXCHANGE)

    async def test_feedback_topology_matches_worker(self):
        channel, exchange, _ = fake_channel()
        self.assertIs(await feedback_publisher.declare_topology(channel), exchange)
        names = [call.args[0] for call in channel.declare_queue.await_args_list]
        self.assertEqual(set(names), {feedback_publisher.DLQ_NAME, feedback_publisher.RETRY_QUEUE, feedback_publisher.QUEUE_NAME})

    def test_attempt_header_and_event_encoding(self):
        self.assertEqual(finish_consumer.attempt_of(SimpleNamespace(headers={"x-attempt": "bad"})), 0)
        self.assertEqual(finish_consumer.attempt_of(SimpleNamespace(headers=None)), 0)
        self.assertEqual(feedback_publisher.encode_feedback_request(INTERVIEW_ID), f'{{"interview_id": "{INTERVIEW_ID}"}}'.encode())


class BrokerRunLoopTest(unittest.IsolatedAsyncioTestCase):
    async def run_until_stopped(self, worker, module):
        stop = asyncio.Event()
        attempts = 0

        async def failing_connect(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            stop.set()  # the retry wait returns at once because stop is set
            raise ConnectionError("broker down")

        with patch.object(module.aio_pika, "connect_robust", failing_connect):
            await asyncio.wait_for(worker.run(stop), 5)
        self.assertEqual(attempts, 1)

    async def test_consumer_and_publisher_retry_after_connection_errors(self):
        container = make_async_container(Provider())
        await self.run_until_stopped(finish_consumer.InterviewFinishConsumer(container, "amqp://x"), finish_consumer)
        await self.run_until_stopped(feedback_publisher.FeedbackPublisher(container, "amqp://x"), feedback_publisher)

    async def test_consumer_declares_topology_and_consumes_until_stopped(self):
        channel, _, queue = fake_channel()
        connection = Mock(channel=AsyncMock(return_value=channel), close=AsyncMock())
        stop = asyncio.Event()
        consumer = finish_consumer.InterviewFinishConsumer(make_async_container(Provider()), "amqp://x")
        with patch.object(finish_consumer.aio_pika, "connect_robust", AsyncMock(return_value=connection)):
            task = asyncio.create_task(consumer._consume_until_stopped(stop))
            while not queue.consume.await_count:
                await asyncio.sleep(0.01)
            on_message = queue.consume.await_args.args[0]
            message = Mock(body=b"not json", reject=AsyncMock())
            await on_message(message)
            message.reject.assert_awaited_once_with(requeue=False)
            stop.set()
            await asyncio.wait_for(task, 5)
        channel.set_qos.assert_awaited_once_with(prefetch_count=2)
        connection.close.assert_awaited_once()

    async def test_finalize_uses_request_scoped_lifecycle(self):
        service = Mock(finish=AsyncMock(return_value="finished"))
        provider = Provider(scope=Scope.REQUEST)
        provider.provide(lambda: service, provides=InterviewLifecycleService)
        container = make_async_container(provider)
        self.addAsyncCleanup(container.close)
        consumer = finish_consumer.InterviewFinishConsumer(container, "amqp://x")
        self.assertEqual(await consumer.finalize(INTERVIEW_ID), "finished")

    async def test_publisher_drains_outbox_until_stopped(self):
        channel, exchange, _ = fake_channel()
        connection = Mock(channel=AsyncMock(return_value=channel), close=AsyncMock())
        stop = asyncio.Event()
        publisher = feedback_publisher.FeedbackPublisher(make_async_container(Provider()), "amqp://x")

        async def batch(_exchange):
            self.assertIs(_exchange, exchange)
            stop.set()

        with patch.object(feedback_publisher.aio_pika, "connect_robust", AsyncMock(return_value=connection)), \
                patch.object(publisher, "_publish_batch", side_effect=batch):
            await asyncio.wait_for(publisher._publish_until_stopped(stop), 5)
        connection.close.assert_awaited_once()

    async def test_wait_returns_after_timeout(self):
        await finish_consumer.InterviewFinishConsumer._wait(asyncio.Event(), 0.01)
        await feedback_publisher.FeedbackPublisher._wait(asyncio.Event(), 0.01)


class FFmpegAdapterTest(unittest.TestCase):
    MODULE = "voice_ai_service.infrastructure.audio.ffmpeg"

    def test_missing_binary(self):
        with patch(f"{self.MODULE}.shutil.which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                FFmpegAudioDecoder().decode(b"x")
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                FFmpegMp3Encoder().encode(b"x")

    def test_timeouts_and_failures(self):
        with patch(f"{self.MODULE}.shutil.which", return_value="ffmpeg"):
            with patch(f"{self.MODULE}.subprocess.run", side_effect=subprocess.TimeoutExpired("ffmpeg", 10)):
                with self.assertRaisesRegex(ValueError, "timed out"):
                    FFmpegAudioDecoder().decode(b"x")
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    FFmpegMp3Encoder().encode(b"x")
            with patch(f"{self.MODULE}.subprocess.run", return_value=SimpleNamespace(returncode=1, stdout=b"")):
                with self.assertRaisesRegex(ValueError, "invalid"):
                    FFmpegAudioDecoder().decode(b"x")
                with self.assertRaisesRegex(RuntimeError, "Could not encode"):
                    FFmpegMp3Encoder().encode(b"x")
            with patch(f"{self.MODULE}.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"pcm")):
                self.assertEqual(FFmpegAudioDecoder().decode(b"x"), b"pcm")
                self.assertEqual(FFmpegMp3Encoder().encode(b"x"), b"pcm")


def docx(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class ResumeServiceTest(unittest.IsolatedAsyncioTestCase):
    def service(self, parts=("CV text",)):
        return ResumeService(Mock(read=Mock(return_value=list(parts))))

    async def test_stream_over_limit_is_rejected_early(self):
        async def chunks():
            for _ in range(6):
                yield b"x" * (1024 * 1024)

        with self.assertRaises(ResumeTooLarge):
            await self.service().read_stream(chunks(), "pdf")

    async def test_stream_is_extracted(self):
        async def chunks():
            yield b"%PDF-"
            yield b"1.7"

        self.assertEqual(await self.service().read_stream(chunks(), "pdf"), "CV text")

    def test_invalid_inputs(self):
        cases = [
            (b"", "pdf", "between 1 byte"),
            (b"x" * (MAX_FILE_BYTES + 1), "pdf", "between 1 byte"),
            (b"not a pdf", "pdf", "Invalid PDF"),
            (b"not a zip", "docx", "Invalid DOCX"),
            (docx({"other.xml": "x"}), "docx", "Invalid or oversized DOCX"),
            (b"%PDF-1.7", "txt", "Only PDF and DOCX"),
        ]
        for data, kind, message in cases:
            with self.subTest(kind=kind, message=message), self.assertRaisesRegex(ValueError, message):
                self.service().extract(data, kind)

    def test_text_limits(self):
        with self.assertRaisesRegex(ValueError, "exceeds 10,000"):
            self.service(["x" * 6000, "y" * 6000]).extract(b"%PDF-1.7", "pdf")
        with self.assertRaisesRegex(ValueError, "No readable text"):
            self.service(["  ", ""]).extract(b"%PDF-1.7", "pdf")
        self.assertEqual(self.service([" a ", "", "b"]).extract(docx({"word/document.xml": "x"}), "docx"), "a\nb")


if __name__ == "__main__":
    unittest.main()
