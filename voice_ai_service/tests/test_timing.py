import asyncio
import unittest

from voice_ai_service.services.timing import format_timings, stage, start_timings


class StageTimingTest(unittest.TestCase):
    def test_stage_is_noop_outside_a_request(self):
        async def outside():
            with stage("orphan"):
                await asyncio.sleep(0)
        asyncio.run(outside())  # must not raise

    def test_repeated_stages_accumulate_across_awaits(self):
        async def request():
            timings = start_timings()
            for _ in range(2):
                with stage("generate_question"):
                    await asyncio.sleep(0.01)
            return timings

        timings = asyncio.run(request())
        self.assertEqual(list(timings), ["generate_question"])
        self.assertGreaterEqual(timings["generate_question"], 15)

    def test_explicit_target_and_failure_still_recorded(self):
        timings = {}
        with self.assertRaises(RuntimeError):
            with stage("tts", timings):
                raise RuntimeError("provider down")
        self.assertIn("tts", timings)

    def test_format_has_only_names_and_rounded_milliseconds(self):
        self.assertEqual(format_timings({"tts": 12.6, "total": 100.2}), "tts_ms=13 total_ms=100")


if __name__ == "__main__":
    unittest.main()
