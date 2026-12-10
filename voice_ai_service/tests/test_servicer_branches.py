"""Remaining servicer branches: finished and intermediate stages, failed recovery, skipped answers."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from voice_ai_service.domain.errors import LLMProviderError
from voice_ai_service.grpc import servicer as servicer_module
from voice_ai_service.grpc.genproto.ai_service.v1 import ai_service_pb2 as pb
from test_grpc_servicer import ID, StubTransition, collect, startup_request

QUESTIONING = {"stage": "questioning", "scenario_version": 2, "question_id": "q1", "current_topic": None,
               "speech_text": "Next question?"}


class ServicerBranchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        StubTransition.calls = []
        StubTransition.outcomes = {"start": (dict(QUESTIONING), "Question?")}
        for p in (patch.object(servicer_module, "options_to_candidate", lambda opts: SimpleNamespace(email="c@example.com")),
                  patch.object(servicer_module, "options_to_position", lambda opts: SimpleNamespace(title="Backend"))):
            p.start()
            self.addCleanup(p.stop)

    async def test_finish_command_reports_the_end_of_the_interview(self):
        StubTransition.outcomes["finish"] = ({"stage": "finished", "scenario_version": 2}, "", "Thank you!")
        events = await collect([startup_request(), pb.AudioStreamRequest(command="finish")])
        types = [e.type for e in events]
        self.assertIn(pb.AudioStreamResponse.INTERVIEW_FINISHED, types)
        self.assertIn("Thank you!", [e.ai_text for e in events])

    async def test_intermediate_stage_is_reported_without_speech(self):
        StubTransition.outcomes["start_recording"] = (dict(QUESTIONING, stage="recording"), "", "")
        events = await collect([startup_request(), pb.AudioStreamRequest(command="start_recording", question_id="q1", answer_id=ID)])
        last = events[-1]
        self.assertEqual((last.type, last.stage), (pb.AudioStreamResponse.STAGE_UPDATE, "recording"))

    async def test_failed_release_after_provider_outage_reports_an_error(self):
        quota = LLMProviderError("Gemini API error 429: RESOURCE_EXHAUSTED", retryable=True)
        try:
            raise RuntimeError("evaluation failed") from quota
        except RuntimeError as wrapped:
            StubTransition.outcomes["answer"] = wrapped
        StubTransition.outcomes["release_recording"] = RuntimeError("database is down")
        answer = pb.AudioStreamRequest(audio_data=b"webm", question_id="q1", answer_id=ID)
        events = await collect([startup_request(), answer])
        self.assertEqual(StubTransition.calls, ["answer", "release_recording"])
        self.assertEqual(events[-1].type, pb.AudioStreamResponse.ERROR)

    async def test_skipped_answer_moves_to_the_next_question_with_speech(self):
        StubTransition.outcomes["answer"] = RuntimeError("provider returned nonsense")
        StubTransition.outcomes["skip_recording"] = (dict(QUESTIONING, question_id="q2"), "", "Next question?")
        answer = pb.AudioStreamRequest(audio_data=b"webm", question_id="q1", answer_id=ID)
        events = await collect([startup_request(), answer])
        types = [e.type for e in events]
        self.assertEqual(StubTransition.calls, ["answer", "skip_recording"])
        self.assertIn("Next question?", [e.ai_text for e in events])
        self.assertEqual(types[-1], pb.AudioStreamResponse.AI_AUDIO)

    async def test_no_speech_outside_questioning(self):
        synthesizer = SimpleNamespace(synthesize=AsyncMock())
        events = [e async for e in servicer_module.audio_events({"stage": "finished"}, synthesizer)]
        self.assertEqual(events, [])
        synthesizer.synthesize.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
