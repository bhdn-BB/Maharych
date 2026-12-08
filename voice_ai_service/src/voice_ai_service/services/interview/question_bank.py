"""Select a stable set of curated anchors for an interview."""
import secrets

from voice_ai_service.domain.errors import QuestionBankUnavailable
from voice_ai_service.interfaces.repositories import QuestionRecordWriter

__all__ = ["QuestionBankService", "QuestionBankUnavailable"]

# Selection weight: a general question counts once; a match on role or level adds weight,
# so a level-specific question is picked about half the time while general ones keep variety.
ROLE_WEIGHT = 2
LEVEL_WEIGHT = 4
# Questions the candidate saw in this many latest interviews of the same type are skipped when possible.
RECENT_INTERVIEWS = 10


class QuestionBankService:
    def __init__(self, repository: QuestionRecordWriter):
        self.repository = repository

    async def select(
        self, focus: str, language: str, role: str, level: str, count: int = 5,
        candidate_email: str = "", conversation_id: int | None = None,
    ) -> list[dict]:
        rows = await self.repository.list_question_bank(focus, language)
        seen = set()
        if candidate_email:
            seen = await self.repository.recent_bank_question_keys(
                candidate_email, focus, conversation_id, RECENT_INTERVIEWS)
        role, level = role.strip().casefold(), level.strip().casefold()
        selected, used_keys = [], set()
        for topic in range(count):
            candidates = [row for row in rows if row["topic_index"] == topic
                          and row["key"] not in used_keys and row["role"].casefold() in ("*", role)
                          and row["level"].casefold() in ("*", level)]
            if not candidates:
                raise QuestionBankUnavailable(f"Question bank has no {focus}/{language} entry for topic {topic + 1}")
            # Prefer questions the candidate has not answered recently; repeat only when all were used.
            candidates = [row for row in candidates if row["key"] not in seen] or candidates
            weighted = [row for row in candidates for _ in range(
                1 + ROLE_WEIGHT * (row["role"] != "*") + LEVEL_WEIGHT * (row["level"] != "*"))]
            row = secrets.choice(weighted)
            used_keys.add(row["key"])
            selected.append({key: row[key] for key in
                             ("key", "language", "question", "criteria", "source_url", "provenance")})
        return selected
