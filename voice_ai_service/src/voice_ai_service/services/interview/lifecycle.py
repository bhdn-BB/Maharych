"""Coordinate interview finalization and retrieval of saved reports."""
import asyncio
import uuid

from voice_ai_service.domain.errors import InvalidInterviewID, ReportNotFound
from voice_ai_service.interfaces.repositories import FeedbackReader, InterviewStore
from voice_ai_service.services.interview.storage import InterviewStorage
from voice_ai_service.services.interview.transition import InterviewTransition

__all__ = ["InterviewLifecycleService", "InvalidInterviewID", "ReportNotFound", "normalize_interview_id"]


def normalize_interview_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise InvalidInterviewID("Invalid interview ID") from exc


class InterviewLifecycleService:
    def __init__(
        self,
        store: InterviewStore,
        feedback: FeedbackReader,
        storage: InterviewStorage,
        transition: InterviewTransition,
    ):
        self.store = store
        self.reports = feedback
        self.storage = storage
        self.transition = transition

    async def finish(self, interview_id: str) -> str:
        interview_id = normalize_interview_id(interview_id)
        async with asyncio.timeout(60):
            conversation = await self.store.lock_interview(interview_id)
            if conversation is None:
                conversation = await self.storage.reserve_abandoned(interview_id)
            state = self.storage.load(conversation)
            if state is None:
                await self.storage.mark_abandoned(conversation)
                return "abandoned"
            await self.transition.finish_state(state)
            return state["stage"]

    async def delete(self, interview_id: str) -> None:
        """Delete the conversation, answers, outbox entry and PDF of an interview (idempotent)."""
        interview_id = normalize_interview_id(interview_id)
        async with asyncio.timeout(60):
            try:
                await self.store.delete_interview(interview_id)
                await self.store.commit()
            except BaseException:
                await self.store.rollback()
                raise

    async def feedback(self, interview_id: str):
        result = await self.reports.find_feedback_by_interview_id(normalize_interview_id(interview_id))
        if result is None:
            raise ReportNotFound("Feedback not available")
        return result

    async def report_pdf(self, interview_id: str):
        result = await self.reports.find_report_pdf_by_interview_id(normalize_interview_id(interview_id))
        if result is None:
            raise ReportNotFound("PDF report not ready")
        return result
