"""Selection invariants independent of database and model providers."""
import unittest
from unittest.mock import AsyncMock, patch

from voice_ai_service.services.interview.question_bank import QuestionBankService, QuestionBankUnavailable
from voice_ai_service.infrastructure.db.seeds.question_bank import question_bank_rows


def bank_rows():
    return question_bank_rows()


class QuestionBankServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_seeded_bank_has_291_distinct_questions_covering_every_topic(self):
        rows = bank_rows()
        self.assertEqual(len({row["key"] for row in rows}), 291)
        self.assertEqual(len({(row["key"], row["language"]) for row in rows}), len(rows))
        self.assertEqual(len({row["question"] for row in rows}), len(rows))
        for focus in ("behavioral", "algorithms", "system-design"):
            for language in ("en", "uk"):
                for topic in range(5):
                    with self.subTest(focus=focus, language=language, topic=topic):
                        general = [row for row in rows if (row["focus"], row["language"], row["topic_index"], row["role"])
                                   == (focus, language, topic, "*")]
                        self.assertGreaterEqual(len(general), 10)

    async def test_specific_role_is_selected_with_its_own_source(self):
        rows = [row.copy() for row in bank_rows()
                if row["focus"] == "system-design" and row["language"] == "en"]
        specific = next(row for row in rows if row["key"] == "design-data")
        store = type("Store", (), {"list_question_bank": AsyncMock(return_value=rows)})()
        with patch("voice_ai_service.services.interview.question_bank.secrets.choice",
                   side_effect=lambda options: next((r for r in options if r["role"] == "Data Science"), options[0])):
            selected = await QuestionBankService(store).select("system-design", "en", "data science", "middle")
        self.assertEqual(selected[0]["key"], "design-data")
        self.assertEqual(selected[0]["question"], specific["question"])
        self.assertEqual(selected[0]["source_url"], specific["source_url"])
        self.assertEqual(len({item["key"] for item in selected}), 5)
        self.assertEqual([item["key"].split("-")[1] for item in selected[1:]], ["components", "change", "storage", "ops"])
        store.list_question_bank.assert_awaited_once_with("system-design", "en")

    async def test_missing_topic_fails_without_returning_partial_selection(self):
        rows = [row for row in bank_rows() if row["focus"] == "algorithms"
                and row["language"] == "uk" and row["topic_index"] != 3]
        store = type("Store", (), {"list_question_bank": AsyncMock(return_value=rows)})()
        with self.assertRaisesRegex(QuestionBankUnavailable, "topic 4"):
            await QuestionBankService(store).select("algorithms", "uk", "Backend", "junior")


class LevelAndRepeatSelectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_topic_has_two_questions_per_specific_level(self):
        rows = [row for row in bank_rows() if row["level"] != "*"]
        for focus in ("behavioral", "algorithms", "system-design"):
            for language in ("en", "uk"):
                for topic in range(5):
                    for level in ("junior", "senior", "lead"):
                        with self.subTest(focus=focus, language=language, topic=topic, level=level):
                            matching = [row for row in rows if (row["focus"], row["language"], row["topic_index"],
                                                                row["level"]) == (focus, language, topic, level)]
                            self.assertEqual(len(matching), 2)
        self.assertTrue(all(row["source_url"].startswith("https://") for row in rows))

    async def test_level_question_outweighs_a_general_one_and_other_levels_are_excluded(self):
        rows = [row for row in bank_rows() if row["focus"] == "algorithms" and row["language"] == "en"]
        store = type("Store", (), {"list_question_bank": AsyncMock(return_value=rows)})()
        offered = []
        def choose(options):
            offered.append(options)
            return options[0]
        with patch("voice_ai_service.services.interview.question_bank.secrets.choice", side_effect=choose):
            await QuestionBankService(store).select("algorithms", "en", "Backend", "senior")
        first = offered[0]
        self.assertEqual({row["level"] for row in first}, {"*", "senior"})
        senior = [row for row in first if row["level"] == "senior"]
        general = [row for row in first if row["level"] == "*"]
        self.assertEqual(len(senior), 2 * 5)  # two questions, weight 1 + 4
        self.assertEqual(len(general), len({row["key"] for row in general}))  # weight 1 each

    async def test_recently_seen_questions_are_skipped_until_a_topic_runs_out(self):
        rows = [row for row in bank_rows() if row["focus"] == "behavioral" and row["language"] == "uk"]
        unseen = {topic: next(row["key"] for row in rows if row["topic_index"] == topic and row["level"] == "*")
                  for topic in range(5)}
        seen = {row["key"] for row in rows} - set(unseen.values())
        store = type("Store", (), {"list_question_bank": AsyncMock(return_value=rows),
                                   "recent_bank_question_keys": AsyncMock(return_value=seen)})()
        selected = await QuestionBankService(store).select("behavioral", "uk", "Backend", "middle",
                                                           candidate_email="c@example.com", conversation_id=7)
        self.assertEqual([row["key"] for row in selected], [unseen[topic] for topic in range(5)])
        store.recent_bank_question_keys.assert_awaited_once_with("c@example.com", "behavioral", 7, 10)

        store.recent_bank_question_keys = AsyncMock(return_value={row["key"] for row in rows})
        selected = await QuestionBankService(store).select("behavioral", "uk", "Backend", "middle",
                                                           candidate_email="c@example.com", conversation_id=7)
        self.assertEqual(len({row["key"] for row in selected}), 5)
