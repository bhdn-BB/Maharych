"""Guards of InterviewTransition that protect the saved state from stale or unsupported commands."""
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from voice_ai_service.services.interview.transition import InterviewTransition

INTERVIEW_ID = str(uuid.uuid4())
ANSWER_ID = str(uuid.uuid4())


def transition(state=None, stage="greeting"):
    db = Mock(lock_interview=AsyncMock(return_value=SimpleNamespace(id=1, stage=stage)), rollback=AsyncMock())
    storage = Mock(ensure_conversation=AsyncMock(), load=Mock(return_value=state), save=AsyncMock())
    session = Mock(create_state=Mock(return_value={"stage": "questioning"}), ask=AsyncMock(), skip=AsyncMock(return_value="next"),
                   finish=AsyncMock(return_value="bye"), current_text=Mock(return_value="text"))
    return InterviewTransition(db, session, storage), db, storage, session


CANDIDATE, POSITION = SimpleNamespace(email="c@example.com"), SimpleNamespace(title="Backend")


class StartTest(unittest.IsolatedAsyncioTestCase):
    async def start(self, t, version=2, language="uk", focus="algorithms"):
        return await t.start(INTERVIEW_ID, CANDIDATE, POSITION, version, language, focus)

    async def test_abandoned_interview_is_not_restarted(self):
        t, db, storage, _ = transition(None, stage="abandoned")
        state, _ = await self.start(t)
        self.assertEqual(state["stage"], "abandoned")
        db.rollback.assert_awaited_once()
        storage.save.assert_not_awaited()

    async def test_unsupported_new_interview_is_rejected(self):
        for kwargs in ({"version": 1}, {"language": "de"}, {"focus": "frontend"}):
            t, *_ = transition(None)
            with self.subTest(**kwargs), self.assertRaisesRegex(ValueError, "Unsupported"):
                await self.start(t, **kwargs)

    async def test_new_interview_asks_first_question(self):
        t, _, storage, session = transition(None)
        state, text = await self.start(t)
        session.ask.assert_awaited_once()
        storage.save.assert_awaited_once_with(state)
        self.assertEqual(text, "text")

    async def test_resume_skips_interrupted_recording_or_rolls_back(self):
        t, db, storage, session = transition({"scenario_version": 2, "stage": "recording"})
        await self.start(t)
        session.skip.assert_awaited_once()
        storage.save.assert_awaited_once()
        t, db, storage, _ = transition({"scenario_version": 2, "stage": "questioning"})
        await self.start(t)
        db.rollback.assert_awaited_once()
        t, *_ = transition({"scenario_version": 1, "stage": "questioning"})
        with self.assertRaisesRegex(ValueError, "Legacy"):
            await self.start(t)


class ApplyGuardTest(unittest.IsolatedAsyncioTestCase):
    async def apply(self, state, command, question_id="q1", answer_id=ANSWER_ID, audio=None):
        t, db, storage, session = transition(state)
        result = await t.apply(INTERVIEW_ID, command, question_id, answer_id, audio, "audio/webm")
        return result, db, storage, session

    async def test_replay_requires_current_question(self):
        with self.assertRaisesRegex(ValueError, "Question changed"):
            await self.apply({"question_id": "q2"}, "replay_audio")
        (_, _, text), db, storage, _ = await self.apply({"question_id": "q1"}, "replay_audio")
        self.assertEqual(text, "")
        db.rollback.assert_awaited_once()

    async def test_recording_commands_require_matching_attempt(self):
        questioning = {"stage": "questioning", "question_id": "q1", "scenario_version": 2}
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await self.apply(dict(questioning, question_id="q2"), "start_recording")
        (state, _, _), *_ = await self.apply(dict(questioning), "start_recording")
        self.assertEqual((state["stage"], state["attempt_id"]), ("recording", ANSWER_ID))
        for command in ("skip_recording", "release_recording"):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, "unavailable"):
                await self.apply(dict(questioning), command)

    async def test_finish_rejects_legacy_and_unknown_commands_fail(self):
        with self.assertRaisesRegex(ValueError, "Legacy"):
            await self.apply({"scenario_version": 1}, "finish")
        (_, _, text), *_ = await self.apply({"scenario_version": 2, "stage": "questioning"}, "finish")
        self.assertEqual(text, "bye")
        with self.assertRaisesRegex(ValueError, "Expected audio"):
            await self.apply({"scenario_version": 2}, "dance")


if __name__ == "__main__":
    unittest.main()


class RemainingApplyTest(unittest.IsolatedAsyncioTestCase):
    async def test_skip_recording_records_the_attempt(self):
        state = {"stage": "recording", "question_id": "q1", "attempt_id": ANSWER_ID, "scenario_version": 2}
        t, _, storage, session = transition(state)
        _, _, text = await t.apply(INTERVIEW_ID, "skip_recording", "q1", ANSWER_ID, None, "audio/webm")
        self.assertEqual(text, "next")
        session.skip.assert_awaited_once()
        storage.save.assert_awaited_once()

    async def test_audio_for_a_legacy_interview_is_rejected(self):
        t, *_ = transition({"scenario_version": 1, "stage": "recording"})
        with self.assertRaisesRegex(ValueError, "Legacy"):
            await t.apply(INTERVIEW_ID, "", "q1", ANSWER_ID, b"webm", "audio/webm")


class SessionGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_answers_after_the_end_and_incomplete_scores_are_rejected(self):
        from support import build_session

        session = build_session(Mock(), Mock())
        with self.assertRaisesRegex(ValueError, "already ended"):
            await session.answer({"processed_answers": {}, "stage": "finished"}, b"x", "audio/webm", "a", "q")
        incomplete = SimpleNamespace(correctness=None, completeness=80, reasoning=80, is_on_topic=True)
        with self.assertRaisesRegex(RuntimeError, "scoring dimensions"):
            await session._record_answer({}, incomplete, "answer", "q", "a", refused=False)
