"""The production dishka graph resolves and scopes dependencies the way transports rely on."""
import tempfile
import unittest
from pathlib import Path

from voice_ai_service.core.config import Settings
from voice_ai_service.di.container import make_container
from voice_ai_service.infrastructure.db.repositories.postgresql import PostgreSQL
from voice_ai_service.interfaces.repositories import FeedbackReader, OutboxRepository
from voice_ai_service.services.interview.lifecycle import InterviewLifecycleService
from voice_ai_service.services.interview.transition import InterviewTransition
from voice_ai_service.services.resume import ResumeService
from voice_ai_service.services.tts import SpeechSynthesizer


class ContainerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        url = f"sqlite+aiosqlite:///{Path(directory.name, 'di.db').as_posix()}"
        self.container = make_container(Settings(DATABASE_URL=url, gemini_api_key="test-key"))
        self.addAsyncCleanup(self.container.close)

    async def test_app_scope_services_are_singletons(self):
        self.assertIs(await self.container.get(SpeechSynthesizer), await self.container.get(SpeechSynthesizer))
        self.assertIsInstance(await self.container.get(ResumeService), ResumeService)

    async def test_one_request_scope_shares_a_single_database_session(self):
        async with self.container() as request:
            transition = await request.get(InterviewTransition)
            lifecycle = await request.get(InterviewLifecycleService)
            db = await request.get(PostgreSQL)
            self.assertIs(transition.db, db)
            self.assertIs(transition.session.db, db, "records must be written in the transition's transaction")
            self.assertIs(transition.storage.repository, db)
            self.assertIs(lifecycle.transition, transition)
            self.assertIs(lifecycle.store, db)
            reader, outbox = await request.get(FeedbackReader), await request.get(OutboxRepository)
            self.assertIs(reader.session, outbox._session, "outbox commit must release the rows it locked")

    async def test_each_request_scope_gets_its_own_session(self):
        async with self.container() as first:
            db1 = await first.get(PostgreSQL)
        async with self.container() as second:
            db2 = await second.get(PostgreSQL)
        self.assertIsNot(db1, db2)
        self.assertIsNot(db1.session, db2.session)
