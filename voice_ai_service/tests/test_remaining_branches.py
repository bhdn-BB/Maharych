"""Small guard branches across the service: input limits, provider fallbacks and storage invariants."""
import asyncio
import base64
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from dishka import Provider, make_async_container

from voice_ai_service import relay
from voice_ai_service.domain.errors import ConversationAlreadyExists, LLMProviderError
from voice_ai_service.domain.schemas import AudioEvaluationSchema, LLMArgs, LLMPrompt
from voice_ai_service.infrastructure.broker import feedback_publisher, finish_consumer
from voice_ai_service.infrastructure.llm.gemini_client import GeminiClient
from voice_ai_service.services.audio_validation import AudioValidator
from voice_ai_service.services.interview.dialogue_model import DialogueModel
from voice_ai_service.services.interview.storage import InterviewStorage
from voice_ai_service.services.prompts import load_prompt
from voice_ai_service.services.tts import SpeechSynthesizer

GEMINI = "voice_ai_service.infrastructure.llm.gemini_client.genai.Client"


def gemini_with(models):
    client = MagicMock()
    client.aio.models = models
    client.aio.__aenter__ = AsyncMock(return_value=client.aio)
    client.aio.__aexit__ = AsyncMock(return_value=None)
    return client


def quota_error():
    return LLMProviderError("Gemini API error 429: RESOURCE_EXHAUSTED", retryable=True)


class GeminiClientBranchTest(unittest.IsolatedAsyncioTestCase):
    def args(self, streaming=False):
        return LLMArgs(prompt=LLMPrompt(system_prompt="s", user_prompt="u"), streaming=streaming)

    async def test_stream_falls_back_to_the_next_model_before_the_first_token(self):
        async def chunks():
            yield SimpleNamespace(text="")  # keep-alive event without text
            yield SimpleNamespace(text="Hi")

        calls = []

        async def generate_content_stream(model, **kwargs):
            calls.append(model)
            if model == "gemini-a":
                raise quota_error()
            return chunks()

        client = GeminiClient("key", "gemini-a, gemini-b")
        with patch(GEMINI, return_value=gemini_with(SimpleNamespace(generate_content_stream=generate_content_stream))):
            text = "".join([part async for part in client.generate_stream(self.args(streaming=True))])
        self.assertEqual((text, calls, client._model_name), ("Hi", ["gemini-a", "gemini-b"], "gemini-b"))

    async def test_stream_error_after_the_first_token_is_not_retried(self):
        async def chunks():
            yield SimpleNamespace(text="Hel")
            raise quota_error()

        models = SimpleNamespace(generate_content_stream=AsyncMock(return_value=chunks()))
        with patch(GEMINI, return_value=gemini_with(models)):
            with self.assertRaises(LLMProviderError):
                [part async for part in GeminiClient("key", "gemini-a,gemini-b").generate_stream(self.args(True))]
        models.generate_content_stream.assert_awaited_once()

    async def test_audio_evaluation_parses_text_or_fails_without_output(self):
        payload = AudioEvaluationSchema(transcript="t", is_on_topic=True, score_percent=50, comment="c")
        responses = [SimpleNamespace(parsed=None, text=payload.model_dump_json()), SimpleNamespace(parsed=None, text="")]
        models = SimpleNamespace(generate_content=AsyncMock(side_effect=responses))
        with patch(GEMINI, return_value=gemini_with(models)):
            client = GeminiClient("key")
            result = await client.generate_audio(b"x", "audio/webm", "sys", ["q"], AudioEvaluationSchema)
            self.assertEqual(result.transcript, "t")
            with self.assertRaisesRegex(RuntimeError, "no audio evaluation"):
                await client.generate_audio(b"x", "audio/webm", "sys", ["q"], AudioEvaluationSchema)


class InputGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_dialogue_model_rejects_unsupported_or_empty_audio(self):
        model = DialogueModel(Mock(generate_audio=AsyncMock()))
        with self.assertRaisesRegex(ValueError, "MIME"):
            await model.evaluate_audio(b"x", "video/mp4", "q", "c")
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            await model.evaluate_audio(b"", "audio/webm", "q", "c")
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            await model.evaluate_audio(b"x" * (8 * 1024 * 1024 + 1), "audio/webm", "q", "c")

    def test_prompt_names_cannot_escape_the_prompt_directory(self):
        with self.assertRaises(ValueError):
            load_prompt("../secrets")

    async def test_tts_rejects_empty_audio_from_the_provider(self):
        settings = SimpleNamespace(gemini_api_key="real-key", gemini_tts_model="tts", tts_voice_uk="Kore", tts_voice_en="Puck")
        empty = {"steps": [{"type": "model_output", "content": [
            {"type": "audio", "mime_type": "audio/wav", "data": base64.b64encode(b"").decode()}]}]}
        synthesizer = SpeechSynthesizer(settings, Mock(generate=AsyncMock(return_value=empty)), Mock())
        with self.assertRaisesRegex(RuntimeError, "empty or oversized"):
            await synthesizer.synthesize("Hello", "en")

    async def test_async_validation_runs_the_same_checks(self):
        with self.assertRaisesRegex(ValueError, "WebM"):
            await AudioValidator(Mock()).validate_async(b"x", "audio/ogg")


class StorageInvariantTest(unittest.IsolatedAsyncioTestCase):
    def repository(self, **overrides):
        repo = Mock(find_conversation=AsyncMock(return_value=None), add_conversation=AsyncMock(),
                    commit=AsyncMock(), rollback=AsyncMock(), lock_interview=AsyncMock(return_value=None),
                    get_conversation=AsyncMock(return_value=None))
        for name, value in overrides.items():
            setattr(repo, name, value)
        return repo

    async def test_conflict_without_a_conversation_is_raised(self):
        conflict = ConversationAlreadyExists("duplicate")
        repo = self.repository(add_conversation=AsyncMock(side_effect=conflict))
        with self.assertRaises(ConversationAlreadyExists):
            await InterviewStorage(repo).ensure_conversation("i", "c@example.com", "Backend")
        with self.assertRaises(ConversationAlreadyExists):
            await InterviewStorage(repo).reserve_abandoned("i")

    async def test_reservation_that_disappeared_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "Unable to reserve"):
            await InterviewStorage(self.repository()).reserve_abandoned("i")

    async def test_saving_a_deleted_conversation_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            await InterviewStorage(self.repository()).save({"conversation_id": 1})


class BackgroundLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_cancellation_is_not_swallowed_by_retry_loops(self):
        container = make_async_container(Provider())
        self.addAsyncCleanup(container.close)
        for module, worker in ((finish_consumer, finish_consumer.InterviewFinishConsumer(container, "amqp://x")),
                               (feedback_publisher, feedback_publisher.FeedbackPublisher(container, "amqp://x"))):
            with patch.object(module.aio_pika, "connect_robust", AsyncMock(side_effect=asyncio.CancelledError)):
                with self.assertRaises(asyncio.CancelledError):
                    await worker.run(asyncio.Event())

    async def test_cancellation_while_publishing_a_batch_is_propagated(self):
        request = SimpleNamespace(interview_id=str(uuid.uuid4()))
        outbox = Mock(pending=AsyncMock(return_value=[request]), commit=AsyncMock())
        provider = Provider()
        from dishka import Scope
        from voice_ai_service.interfaces.repositories import FeedbackReader, OutboxRepository
        provider.provide(lambda: Mock(), scope=Scope.REQUEST, provides=FeedbackReader)
        provider.provide(lambda: outbox, scope=Scope.REQUEST, provides=OutboxRepository)
        container = make_async_container(provider)
        self.addAsyncCleanup(container.close)
        publisher = feedback_publisher.FeedbackPublisher(container, "amqp://x")
        with patch.object(feedback_publisher, "publish_request", AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await publisher._publish_batch(Mock())
        outbox.commit.assert_not_awaited()

    async def test_relay_heartbeat_tolerates_unwritable_file_and_waits_between_beats(self):
        with patch("builtins.open", side_effect=OSError("read-only")):
            relay.touch("/readonly/heartbeat")
        stop = asyncio.Event()
        touched = []
        with patch.object(relay, "HEARTBEAT_INTERVAL", 0.01), patch.object(relay, "touch", touched.append):
            task = asyncio.create_task(relay.beat(stop, "beat"))
            while len(touched) < 2:
                await asyncio.sleep(0.01)
            stop.set()
            await asyncio.wait_for(task, 2)
        self.assertGreaterEqual(len(touched), 2)


if __name__ == "__main__":
    unittest.main()
