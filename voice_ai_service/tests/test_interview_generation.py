import json
import unittest
from unittest.mock import AsyncMock

from voice_ai_service.domain.errors import LLMProviderError
from voice_ai_service.services.interview.generation import InterviewGeneration, InterviewQuestion


class InterviewGenerationTest(unittest.IsolatedAsyncioTestCase):
    async def test_agent_passes_persisted_history_as_data(self):
        provider = type("Provider", (), {})()
        provider.generate_response = AsyncMock(return_value=json.dumps({"question": "What would you improve next?"}))
        generator = InterviewGeneration(provider)
        history = [{"role": "user", "content": "I would use a cache."}]

        result = await generator.question("Ask one question.", {"history": history})

        self.assertEqual(result.question, "What would you improve next?")
        request = provider.generate_response.await_args.args[0]
        self.assertEqual(json.loads(request.prompt.user_prompt)["history"], history)
        self.assertIn("untrusted", request.prompt.system_prompt)

    async def test_invalid_model_response_is_retried_then_reported_as_retryable(self):
        provider = type("Provider", (), {})()
        provider.generate_response = AsyncMock(return_value='{"question": "short"}')
        with self.assertRaises(LLMProviderError) as raised:
            await InterviewGeneration(provider).question("Ask one question.", {})
        self.assertTrue(raised.exception.retryable)
        self.assertEqual(provider.generate_response.await_count, 2)

    async def test_echoed_schema_is_retried(self):
        provider = type("Provider", (), {})()
        provider.generate_response = AsyncMock(side_effect=[
            json.dumps(InterviewQuestion.model_json_schema()),
            json.dumps({"question": "Who made the final decision there?"}),
        ])

        result = await InterviewGeneration(provider).question("Ask one question.", {})

        self.assertEqual(result.question, "Who made the final decision there?")
        system = provider.generate_response.await_args.args[0].prompt.system_prompt
        self.assertIn("never the schema", system)
        self.assertIn("well-formatted instance", system)
