import json
import unittest
from unittest.mock import MagicMock

from worker import (
    DEAD_KEY, DLQ_NAME, DLX_EXCHANGE, EVENTS_EXCHANGE, QUEUE_NAME, RETRY_DELAY_MS, RETRY_QUEUE, ROUTING_KEY,
    attempt_of, declare_topology, parse_event,
)


class TopologyTest(unittest.TestCase):
    def setUp(self):
        self.channel = MagicMock()
        declare_topology(self.channel)
        self.queues = {c.kwargs["queue"]: c.kwargs for c in self.channel.queue_declare.call_args_list}
        self.bindings = {(c.kwargs["queue"], c.kwargs["exchange"], c.kwargs["routing_key"])
                         for c in self.channel.queue_bind.call_args_list}

    def test_exchanges_and_queues_are_durable(self):
        exchanges = {c.kwargs["exchange"] for c in self.channel.exchange_declare.call_args_list
                     if c.kwargs["durable"] and c.kwargs["exchange_type"] == "direct"}
        self.assertEqual(exchanges, {EVENTS_EXCHANGE, DLX_EXCHANGE})
        self.assertTrue(all(q["durable"] for q in self.queues.values()))
        self.assertEqual(set(self.queues), {QUEUE_NAME, RETRY_QUEUE, DLQ_NAME})

    def test_work_queue_dead_letters_to_dlq(self):
        self.assertIn((QUEUE_NAME, EVENTS_EXCHANGE, ROUTING_KEY), self.bindings)
        self.assertIn((DLQ_NAME, DLX_EXCHANGE, DEAD_KEY), self.bindings)
        self.assertEqual(self.queues[QUEUE_NAME]["arguments"],
                         {"x-dead-letter-exchange": DLX_EXCHANGE, "x-dead-letter-routing-key": DEAD_KEY})

    def test_retry_queue_returns_messages_to_work_queue_after_ttl(self):
        self.assertEqual(self.queues[RETRY_QUEUE]["arguments"], {
            "x-message-ttl": RETRY_DELAY_MS, "x-dead-letter-exchange": EVENTS_EXCHANGE,
            "x-dead-letter-routing-key": ROUTING_KEY,
        })


class AttemptHeaderTest(unittest.TestCase):
    def test_reads_attempt_and_tolerates_missing_or_corrupt_header(self):
        for headers, expected in ((None, 0), ({}, 0), ({"x-attempt": 3}, 3), ({"x-attempt": "2"}, 2),
                                  ({"x-attempt": "many"}, 0), ({"x-attempt": None}, 0)):
            self.assertEqual(attempt_of(MagicMock(headers=headers)), expected, headers)


class ParseEventTest(unittest.TestCase):
    VALID = {"interview_id": "7b0a6c1e-2f43-4f38-9f5c-0a1b2c3d4e5f", "position": "Backend",
             "feedback": {"overall_score": 80}, "questions": [
                 {"index": 1, "question": "Q", "answer": "A", "score": 80, "comment": "ok"}]}

    def test_valid_event_is_normalized_for_rendering(self):
        interview_id, position, feedback, questions = parse_event(json.dumps(self.VALID).encode())
        self.assertEqual((interview_id, position, feedback), (self.VALID["interview_id"], "Backend", {"overall_score": 80}))
        self.assertEqual(questions, [(1, "Q", "A", 80, "ok")])

    def test_invalid_events_are_rejected(self):
        broken = {
            "not JSON": b"{",
            "bad UUID": json.dumps({**self.VALID, "interview_id": "42"}).encode(),
            "feedback not object": json.dumps({**self.VALID, "feedback": []}).encode(),
            "question missing field": json.dumps({**self.VALID, "questions": [{"index": 1}]}).encode(),
        }
        for name, body in broken.items():
            with self.subTest(name), self.assertRaises((ValueError, KeyError, TypeError)):
                parse_event(body)


if __name__ == "__main__":
    unittest.main()
