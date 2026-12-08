"""Persistence ports used by services, implemented in ``infrastructure.db``."""
from typing import Optional, Protocol, Sequence, TypeVar

ConversationT = TypeVar("ConversationT")


class QuestionRecordWriter(Protocol):
    """Persistence operation used by dialogue evaluation."""

    async def add_question_record(
        self, conversation_id: int, topic_index: int, question: str,
        question_type: str, candidate_answer: str, score: Optional[int] = None,
        comment: Optional[str] = None,
    ): ...

    async def list_question_bank(self, focus: str, language: str) -> list[dict]: ...

    async def recent_bank_question_keys(
        self, candidate_email: str, focus: str, exclude_conversation_id: int | None, interviews: int,
    ) -> set[str]: ...


class InterviewStore(Protocol[ConversationT]):
    """Operations needed to restore and commit a locked interview transition.

    ``commit`` raises ``ConversationAlreadyExists`` when a concurrent insert won the unique key.
    """

    async def find_conversation(self, interview_id: str) -> ConversationT | None: ...

    async def add_conversation(self, **fields) -> ConversationT: ...

    async def get_conversation(self, conversation_id: int) -> ConversationT | None: ...

    async def update_conversation(self, conversation: ConversationT) -> None: ...

    async def lock_interview(self, interview_id: str) -> ConversationT | None: ...

    async def get_outbox(self, interview_id: str): ...

    async def add_outbox(self, interview_id: str) -> None: ...

    async def delete_interview(self, interview_id: str) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


class FeedbackReader(Protocol):
    """Read committed interview results."""

    async def find_feedback_by_interview_id(self, interview_id: str) -> dict | None: ...

    async def find_report_pdf_by_interview_id(self, interview_id: str) -> bytes | None: ...

    async def build_feedback_event(self, interview_id: str) -> dict: ...


class OutboxRepository(Protocol):
    """Claim and settle pending feedback export requests."""

    async def pending(self, limit: int = 25) -> Sequence: ...

    async def mark_published(self, request) -> None: ...

    async def mark_failed(self, request, error: str) -> None: ...

    async def commit(self) -> None: ...
