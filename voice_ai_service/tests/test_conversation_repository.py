import unittest

from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from voice_ai_service.infrastructure.db.repositories.postgresql import PostgreSQL
from voice_ai_service.domain.models import Candidate, Grade, InterviewFeedback, InterviewTask, Position, Topic
from voice_ai_service.infrastructure.db.tables import Conversation, FeedbackOutbox, FeedbackReport, QuestionRecord
from voice_ai_service.services.interview.storage import InterviewStorage


class ConversationRepositoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(SQLModel.metadata.create_all)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_published_outbox_request_is_not_returned_again(self) -> None:
        interview_id = "628b8e76-c5ab-4d67-854c-70c31b2eca16"
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            session.add(FeedbackOutbox(interview_id=interview_id))
            await session.commit()
            repository = PostgreSQL(session)
            pending = await repository.outbox.pending()
            self.assertEqual([request.interview_id for request in pending], [interview_id])
            await repository.outbox.mark_published(pending[0])
            await repository.outbox.commit()

        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            self.assertEqual(await PostgreSQL(session).outbox.pending(), [])

    async def test_delete_interview_removes_only_that_interviews_rows(self) -> None:
        kept, removed = "11111111-1111-4111-8111-111111111111", "628b8e76-c5ab-4d67-854c-70c31b2eca16"
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            for interview_id in (kept, removed):
                conversation = await InterviewStorage(repository).ensure_conversation(
                    interview_id, "candidate@example.com", "Backend",
                )
                session.add(QuestionRecord(conversation_id=conversation.id, topic_index=1, question="Why us?",
                                           question_type="behavioral", candidate_answer="Because."))
                session.add(FeedbackOutbox(interview_id=interview_id))
                session.add(FeedbackReport(interview_id=interview_id, pdf_data=b"%PDF-1.4"))
            await session.commit()

        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            await repository.delete_interview(removed)
            await repository.delete_interview(removed)  # idempotent
            await repository.commit()

        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            conversations = (await session.exec(select(Conversation.interview_id))).all()
            self.assertEqual(conversations, [kept])
            self.assertEqual(len((await session.exec(select(QuestionRecord))).all()), 1)
            self.assertEqual((await session.exec(select(FeedbackOutbox.interview_id))).all(), [kept])
            self.assertEqual((await session.exec(select(FeedbackReport.interview_id))).all(), [kept])

    async def test_rollback_discards_uncommitted_conversation_changes(self) -> None:
        interview_id = "628b8e76-c5ab-4d67-854c-70c31b2eca16"
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            conversation = await InterviewStorage(repository).ensure_conversation(
                interview_id, "candidate@example.com", "Backend",
            )
            conversation.stage = "abandoned"
            session.add(conversation)
            await session.flush()
            await repository.rollback()

        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            restored = await PostgreSQL(session).lock_interview(interview_id)
            self.assertEqual(restored.stage, "greeting")

    async def test_interview_reconnect_reuses_conversation(self) -> None:
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            first = await InterviewStorage(repository).ensure_conversation(
                "628b8e76-c5ab-4d67-854c-70c31b2eca16",
                "candidate@example.com",
                "Backend",
            )
            second = await InterviewStorage(repository).ensure_conversation(
                "628b8e76-c5ab-4d67-854c-70c31b2eca16",
                "candidate@example.com",
                "Backend",
            )
            conversations = (await session.exec(select(Conversation))).all()

        self.assertEqual(first.id, second.id)
        self.assertEqual(len(conversations), 1)

    async def test_interview_id_cannot_be_reused_with_different_context(self) -> None:
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            await InterviewStorage(repository).ensure_conversation(
                "628b8e76-c5ab-4d67-854c-70c31b2eca16",
                "candidate@example.com",
                "Backend",
            )
            with self.assertRaises(ValueError):
                await InterviewStorage(repository).ensure_conversation(
                    "628b8e76-c5ab-4d67-854c-70c31b2eca16",
                    "another@example.com",
                    "Backend",
                )

    async def test_state_and_feedback_survive_new_database_session(self) -> None:
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            conversation = await InterviewStorage(repository).ensure_conversation(
                "628b8e76-c5ab-4d67-854c-70c31b2eca16",
                "candidate@example.com", "Backend",
            )
            state = {
                "session_id": "2b54a812-c290-477b-a816-93a6550e487f",
                "conversation_id": conversation.id,
                "stage": "questioning",
                "candidate": Candidate(
                    name="Oksana", surname="Shevchenko", email="candidate@example.com",
                    phone_number="+380501234567", years_of_experience=3,
                    resume="Backend developer",
                ),
                "position": Position(
                    title="Backend Developer", description="Backend work",
                    grade=Grade.MIDDLE, department="Engineering", required_experience=2,
                ),
                "task": InterviewTask(
                    title="Two Sum", description="Find two distinct indices whose values add up to a target.",
                    evaluation_criteria="Correctness and complexity",
                ),
                "current_topic": Topic(index=1, main_question="What is an index?"),
                "topic_index": 0,
                "completed_topics": [],
                "conversation_history": [{"role": "assistant", "content": "What is an index?"}],
                "evaluations": [],
                "warning_count": 0,
                "input_message": None,
                "audio_evaluation": None,
                "last_audio_sha256": None,
                "last_transcript": None,
                "eval_score": None,
                "eval_comment": None,
                "feedback": None,
                "error": None,
            }
            await InterviewStorage(repository).save(state)
            self.assertEqual((await session.exec(select(FeedbackOutbox))).all(), [])

        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            restored = InterviewStorage(repository).load(await repository.find_conversation("628b8e76-c5ab-4d67-854c-70c31b2eca16"))
            self.assertEqual(restored["current_topic"].main_question, "What is an index?")
            self.assertEqual(restored["candidate"].name, "Oksana")

        state["stage"] = "finished"
        state["feedback"] = InterviewFeedback(
            overall_score=8.2, recommendation="consider", summary="Good fundamentals",
        )
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            await InterviewStorage(repository).save(state)
            await InterviewStorage(repository).save(state)
            requests = (await session.exec(select(FeedbackOutbox))).all()
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0].interview_id, "628b8e76-c5ab-4d67-854c-70c31b2eca16")
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            repository = PostgreSQL(session)
            report = await repository.find_feedback_by_interview_id(
                "628b8e76-c5ab-4d67-854c-70c31b2eca16"
            )
            self.assertEqual(report["overall_score"], 8.2)

    async def test_recent_bank_keys_cover_only_the_candidates_latest_interviews_of_that_type(self) -> None:
        def state(focus, *keys):
            return {"focus": focus, "bank_questions": [{"key": key} for key in keys]}
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            rows = [
                ("c@example.com", state("behavioral", "old-1")),
                ("c@example.com", state("behavioral", "a", "b")),
                ("c@example.com", state("algorithms", "algo")),
                ("other@example.com", state("behavioral", "foreign")),
                ("c@example.com", state("behavioral", "current")),
            ]
            for index, (email, state_json) in enumerate(rows, start=1):
                session.add(Conversation(id=index, interview_id=f"i{index}", candidate_email=email,
                                         position_title="Backend", state_json=state_json))
            await session.commit()
            repository = PostgreSQL(session)
            self.assertEqual(await repository.recent_bank_question_keys("c@example.com", "behavioral", 5, 1), {"a", "b"})
            self.assertEqual(await repository.recent_bank_question_keys("c@example.com", "behavioral", 5, 10),
                             {"a", "b", "old-1"})


if __name__ == "__main__":
    unittest.main()
