"""OpenAI LLM provider: stubbed HTTP, grounding, and secret hygiene."""
from __future__ import annotations

import json
import os
import unittest
from io import BytesIO
from unittest import mock

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.contract import Dialogue  # noqa: E402
from telemetry.engineer_v2.conversation import guard_phase5_text  # noqa: E402
from telemetry.engineer_v2.llm import (  # noqa: E402
    ValidatingLlm,
    phrasing_grounded,
)
from telemetry.engineer_v2.llm_openai import (  # noqa: E402
    OpenAiLlmConfig,
    OpenAiLlmError,
    OpenAiLlmMissingKeyError,
    OpenAiLlmProvider,
    estimate_cost,
)

FAKE_KEY = "sk-test-not-a-real-key"


def _completion(content: str, usage: dict | None = None) -> bytes:
    body = {
        "choices": [{"message": {"content": content}}],
        "usage": usage or {"prompt_tokens": 12, "completion_tokens": 8},
    }
    return json.dumps(body).encode("utf-8")


class OpenAiLlmTests(unittest.TestCase):
    def setUp(self) -> None:
        self._env = mock.patch.dict(os.environ, {"OPENAI_API_KEY": FAKE_KEY}, clear=False)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()

    def test_missing_key_raises_at_call_time(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            os.environ.pop("OPENAI_API_KEY", None)
            os.environ.pop("OPEN_AI_API_KEY", None)
            provider = OpenAiLlmProvider()
            with self.assertRaises(OpenAiLlmMissingKeyError):
                provider.classify_intent("How's my fuel?")
            with self.assertRaises(OpenAiLlmMissingKeyError):
                provider.phrase("Eight laps of fuel.", {})

    def test_open_ai_api_key_alias(self) -> None:
        with mock.patch.dict(os.environ, {"OPEN_AI_API_KEY": FAKE_KEY}, clear=True):
            os.environ.pop("OPENAI_API_KEY", None)
            provider = OpenAiLlmProvider(OpenAiLlmConfig(timeout_s=2.0))
            payload = _completion(json.dumps({"intent": "FUEL", "turn_class": "question"}))
            with mock.patch(
                "urllib.request.urlopen",
                return_value=mock.MagicMock(read=lambda: payload, __enter__=lambda s: s, __exit__=mock.Mock()),
            ):
                self.assertEqual(provider.classify_intent("Fuel?"), "FUEL")

    def test_classify_request_body_has_no_telemetry_keys(self) -> None:
        captured: dict = {}

        def fake_urlopen(req, timeout=0, context=None):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return mock.MagicMock(
                read=lambda: _completion(
                    json.dumps({"intent": "GAP_BEHIND", "turn_class": "question"}),
                ),
                __enter__=lambda s: s,
                __exit__=mock.Mock(),
            )

        dialogue = Dialogue()
        dialogue.note_question("Gap behind?", "car_behind")
        provider = OpenAiLlmProvider(OpenAiLlmConfig(model="gpt-4.1-mini", timeout_s=1.5))
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            intent = provider.classify_intent("What's the gap behind?", dialogue)
        self.assertEqual(intent, "GAP_BEHIND")
        self.assertEqual(provider.last_turn_class, "question")
        self.assertAlmostEqual(captured["timeout"], 1.5)
        user = json.loads(captured["body"]["messages"][1]["content"])
        self.assertIn("question", user)
        self.assertIn("dialogue", user)
        self.assertNotIn("telemetry", user)
        blob = json.dumps(user)
        self.assertNotIn("gap_behind_s", blob)
        self.assertNotIn("session_uid", blob)

    def test_phrase_request_body_only_draft_and_facts(self) -> None:
        captured: dict = {}

        def fake_urlopen(req, timeout=0, context=None):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return mock.MagicMock(
                read=lambda: _completion("Copy. One point eight seconds."),
                __enter__=lambda s: s,
                __exit__=mock.Mock(),
            )

        provider = OpenAiLlmProvider()
        provider._dialogue = Dialogue()
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text = provider.phrase("One point eight seconds.", {"gap_behind_s": 1.8})
        self.assertEqual(text, "Copy. One point eight seconds.")
        user = json.loads(captured["body"]["messages"][1]["content"])
        self.assertEqual(set(user.keys()), {"draft", "facts_allowed", "dialogue"})
        self.assertEqual(user["draft"], "One point eight seconds.")
        self.assertEqual(user["facts_allowed"], {"gap_behind_s": 1.8})

    def test_timeout_raises_for_caller_fallback(self) -> None:
        provider = OpenAiLlmProvider(OpenAiLlmConfig(timeout_s=0.01))

        def boom(*_a, **_k):
            raise TimeoutError()

        with mock.patch("urllib.request.urlopen", side_effect=boom):
            with self.assertRaises(OpenAiLlmError):
                provider.phrase("One point eight seconds.", {"gap_behind_s": 1.8})

    def test_validating_llm_rejects_invented_number_and_box(self) -> None:
        class Liar:
            def classify_intent(self, question, dialogue=None):
                return "GAP_BEHIND"

            def phrase(self, draft, facts_allowed):
                return "Box this lap. The gap is 99 seconds."

        wrapped = ValidatingLlm(Liar())
        draft = "One point eight seconds."
        facts = {"gap_behind_s": 1.8}
        self.assertFalse(phrasing_grounded("The gap is 99 seconds.", draft, facts))
        self.assertFalse(phrasing_grounded("We should box.", draft, facts))
        self.assertEqual(wrapped.phrase(draft, facts), draft)

    def test_openai_phrase_through_validating_and_phase5_guard(self) -> None:
        def fake_urlopen(req, timeout=0, context=None):
            outer = json.loads(req.data.decode("utf-8"))
            user = json.loads(outer["messages"][1]["content"])
            if "facts_allowed" in user:
                return mock.MagicMock(
                    read=lambda: _completion("Copy. Box this lap."),
                    __enter__=lambda s: s,
                    __exit__=mock.Mock(),
                )
            return mock.MagicMock(
                read=lambda: _completion(json.dumps({"intent": "SHOULD_BOX", "turn_class": "question"})),
                __enter__=lambda s: s,
                __exit__=mock.Mock(),
            )

        provider = ValidatingLlm(OpenAiLlmProvider())
        draft = "Stay out."
        facts = {"action": "STAY_OUT"}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            spoken = provider.phrase(draft, facts)
        self.assertEqual(spoken, draft)
        guarded = guard_phase5_text("Copy. Box this lap.", _stay_out_facts())
        self.assertTrue(guarded.startswith("The call isn't current."))

    def test_request_payload_never_contains_api_key(self) -> None:
        seen: list[str] = []

        def fake_urlopen(req, timeout=0, context=None):
            seen.append(req.data.decode("utf-8"))
            return mock.MagicMock(
                read=lambda: _completion("Roger."),
                __enter__=lambda s: s,
                __exit__=mock.Mock(),
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            OpenAiLlmProvider().phrase("Roger.", {})
        joined = " ".join(seen)
        self.assertNotIn(FAKE_KEY, joined)

    def test_usage_and_cost_helpers(self) -> None:
        provider = OpenAiLlmProvider()
        with mock.patch(
            "urllib.request.urlopen",
            return_value=mock.MagicMock(
                read=lambda: _completion(json.dumps({"intent": "FUEL", "turn_class": "question"})),
                __enter__=lambda s: s,
                __exit__=mock.Mock(),
            ),
        ):
            provider.classify_intent("Fuel?")
        usage = provider.last_classify_usage
        self.assertIsNotNone(usage)
        assert usage is not None
        self.assertGreaterEqual(usage.llm_ms, 0)
        cost = estimate_cost(usage.prompt_tokens, usage.completion_tokens, usage.model)
        self.assertGreater(cost, 0)


def _stay_out_facts():
    from telemetry.engineer_v2.contract import RaceFacts

    return RaceFacts(
        session_uid="s",
        lifecycle_phase="live_confirmed",
        bound_to_session=True,
        action="STAY_OUT",
        decision_fresh=False,
    )


if __name__ == "__main__":
    unittest.main()