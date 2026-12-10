"""Opt-in real PostgreSQL checks of the repositories; each test uses its own random schema."""
import os
import unittest
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from voice_ai_service.domain.errors import ConversationAlreadyExists
from voice_ai_service.infrastructure.db.repositories.feedback_outbox import FeedbackOutboxRepository
from voice_ai_service.infrastructure.db.repositories.postgresql import PostgreSQL
from voice_ai_service.infrastructure.db.tables import Conversation, FeedbackReport, QuestionRecord


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL for an isolated PostgreSQL test")
class PostgreSQLRepositoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["TEST_DATABASE_URL"]
        if not url.startswith("postgresql+asyncpg://") or "_test" not in url:
            raise ValueError("TEST_DATABASE_URL must be a disposable *_test PostgreSQL/asyncpg database")
        self.schema = "maharych_test_" + uuid.uuid4().hex
        self.admin = create_async_engine(url)
        async with self.admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{self.schema}"'))
        self.engine = create_async_engine(url, connect_args={"server_settings": {"search_path": self.schema}})
        async with self.engine.begin() as connection:
            await connection.run_sync(SQLModel.metadata.create_all)
        self.session = async_sessionmaker(self.engine, class_=AsyncSession, expire_on_commit=False)()
        self.db = PostgreSQL(self.session)

    async def asyncTearDown(self):
        await self.session.close()
        await self.engine.dispose()
        async with self.admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.admin.dispose()

    async def add_interview(self, interview_id: str, feedback: dict | None = None) -> Conversation:
        conversation = await self.db.add_conversation(
            interview_id=interview_id, candidate_email="c@example.com", position_title="Backend",
            feedback_json=feedback)
        for index, question in ((2, "Second"), (1, "First")):
            self.session.add(QuestionRecord(conversation_id=conversation.id, topic_index=index, question=question,
                                            question_type="algorithms", candidate_answer="A", score=80, comment="ok"))
        await self.db.commit()
        return conversation

    async def test_feedback_event_is_self_contained_and_ordered(self):
        interview_id = str(uuid.uuid4())
        with self.assertRaises(LookupError):
            await self.db.build_feedback_event(interview_id)
        await self.add_interview(interview_id, feedback={"overall_score": 80})
        event = await self.db.build_feedback_event(interview_id)
        self.assertEqual(event["position"], "Backend")
        self.assertEqual([q["question"] for q in event["questions"]], ["First", "Second"])
        self.assertEqual(await self.db.find_feedback_by_interview_id(interview_id), {"overall_score": 80})

    async def test_duplicate_interview_is_a_domain_error(self):
        interview_id = str(uuid.uuid4())
        await self.add_interview(interview_id)
        with self.assertRaises(ConversationAlreadyExists):
            await self.db.add_conversation(interview_id=interview_id, candidate_email="c@example.com",
                                           position_title="Backend")
        await self.db.rollback()
        self.session.add(Conversation(interview_id=interview_id, candidate_email="c@example.com", position_title="X"))
        with self.assertRaises(ConversationAlreadyExists):
            await self.db.commit()
        await self.db.rollback()

    async def test_delete_removes_every_row_and_is_idempotent(self):
        interview_id = str(uuid.uuid4())
        conversation = await self.add_interview(interview_id, feedback={"overall_score": 1})
        await self.db.add_outbox(interview_id)
        self.session.add(FeedbackReport(interview_id=interview_id, pdf_data=b"%PDF"))
        await self.db.commit()
        self.assertEqual(await self.db.find_report_pdf_by_interview_id(interview_id), b"%PDF")

        await self.db.delete_interview(interview_id)
        await self.db.commit()
        self.assertIsNone(await self.db.find_conversation(interview_id))
        self.assertIsNone(await self.db.get_outbox(interview_id))
        self.assertIsNone(await self.db.find_report_pdf_by_interview_id(interview_id))
        remaining = await self.session.exec(text(f"SELECT count(*) FROM question_records WHERE conversation_id = {conversation.id}"))
        self.assertEqual(remaining.scalar(), 0)
        await self.db.delete_interview(interview_id)  # nothing left: still succeeds
        await self.db.commit()

    async def test_outbox_failure_is_recorded(self):
        interview_id = str(uuid.uuid4())
        await self.db.add_outbox(interview_id)
        await self.db.commit()
        outbox = FeedbackOutboxRepository(self.session)
        [request] = await outbox.pending()
        await outbox.mark_failed(request, "x" * 2000)
        await outbox.commit()
        [request] = await outbox.pending()
        self.assertEqual((request.attempts, len(request.last_error)), (1, 1000))
        await outbox.mark_published(request)
        await outbox.commit()
        self.assertEqual(list(await outbox.pending()), [])


if __name__ == "__main__":
    unittest.main()
