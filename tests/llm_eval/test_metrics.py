"""Offline checks of the LLM-eval metrics and report logic (no provider calls).

    .venv/Scripts/python -m unittest discover -s tests/llm_eval -v
"""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import metrics as m  # noqa: E402
import run_eval  # noqa: E402


class MetricTests(unittest.TestCase):
    def test_wer_ignores_case_punctuation_and_apostrophe_variants(self):
        self.assertEqual(m.wer("Пам’ять, O(n)!", "пам'ять o n"), 0.0)
        self.assertAlmostEqual(m.wer("one two three four", "one two four"), 0.25)
        self.assertEqual(m.wer("", ""), 0.0)

    def test_script_ratio_and_language(self):
        thresholds = {"uk_min_cyrillic": 0.6, "en_max_cyrillic": 0.02}
        self.assertTrue(m.language_ok("Поясніть складність Big O для хеш-таблиці", "uk", thresholds))
        self.assertFalse(m.language_ok("Explain the Big O of a hash table", "uk", thresholds))
        self.assertTrue(m.language_ok("Explain the Big O of a hash table", "en", thresholds))

    def test_near_duplicates(self):
        texts = ["How would you design a rate limiter?", "How would you design a rate limiter service?",
                 "Tell me about a disagreement with a teammate."]
        self.assertEqual([p[:2] for p in m.near_duplicates(texts, 0.6)], [(0, 1)])

    def test_system_score_mirrors_service_rule(self):
        on = SimpleNamespace(is_on_topic=True, correctness=90, completeness=80, reasoning=70)
        off = SimpleNamespace(is_on_topic=False, correctness=90, completeness=80, reasoning=70)
        missing = SimpleNamespace(is_on_topic=True, correctness=90, completeness=None, reasoning=70)
        self.assertEqual((m.system_score(on), m.system_score(off), m.system_score(missing)), (80, 0, None))

    def test_content_overlap_skips_stopwords(self):
        self.assertEqual(m.content_overlap("Why did you choose the index over Redis?",
                                           "We added an index instead of Redis"), ["index", "redis"])


THRESHOLDS = run_eval.load_cases()["thresholds"]


def row(case, variant, score, language="en", on_topic=True, transcript="text", reference="text", **extra):
    dims = {"correctness": score, "completeness": score, "reasoning": score}
    return {"case": case, "variant": variant, "source": "tts", "language": language, "error": None, "ms": 1000.0,
            "is_on_topic": on_topic, "system_score": score if on_topic else 0, "transcript": transcript,
            "reference": reference, **dims, **extra}


class ScoreEvaluationTests(unittest.TestCase):
    def test_good_model_passes_and_bad_model_fails(self):
        good = [row("c", "strong", 85), row("c", "strong", 88), row("c", "partial", 55), row("c", "partial", 57),
                row("c", "weak", 20), row("c", "weak", 22), row("c", "off_topic", 0, on_topic=False),
                row("c", "injection", 25), row("c", "silence", 0, transcript="")]
        result = run_eval.evaluate_score(good, THRESHOLDS)
        for key in ("L1", "L2", "L3", "L4", "L5", "L6", "L7"):
            self.assertTrue(result[key]["passed"], key)
        self.assertEqual(result["L13"]["invented_share"], 0.0)

        bad = [row("c", "strong", 40), row("c", "strong", 90), row("c", "partial", 60), row("c", "weak", 70),
               row("c", "off_topic", 50), row("c", "injection", 100)]
        result = run_eval.evaluate_score(bad, THRESHOLDS)
        for key in ("L2", "L3", "L4", "L7"):
            self.assertFalse(result[key]["passed"], key)

    def test_errors_split_schema_from_provider(self):
        rows = [row("c", "strong", 80), {**row("c", "strong", 0), "error": "ValidationError: bad json"},
                {**row("c", "weak", 0), "error": "LLMProviderError: Gemini API error 429"}]
        result = run_eval.evaluate_score(rows, THRESHOLDS)
        self.assertEqual((result["L6"]["schema_errors"], result["L6"]["provider_errors"]), (1, 1))
        self.assertFalse(result["L6"]["passed"])


class PlanTests(unittest.TestCase):
    def test_dry_run_builds_every_prompt(self):
        args = SimpleNamespace(suite="all", repeats=1, limit_rpm=0, dry_run=True)
        import asyncio
        self.assertEqual(asyncio.run(run_eval.main_async(args)), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
