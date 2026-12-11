"""Regression tests for crisis phrasing that previously went undetected."""
import unittest

from app.services.gemini_client import DailyProviderCallLimiter, GeminiDailyCallLimitExceeded
from app.services.chat_router import (
    ChatOutcome, ClassifierResult, resolve_classifier_decision, route_chat, self_harm_check_reply,
)
from app.services.crisis import SelfHarmSignal, detect_self_harm, has_risk_hint, resolve_self_harm


class CrisisPhraseTests(unittest.TestCase):
    def test_direct_statements_get_the_crisis_reply(self):
        for message in (
            "I wanna die", "i wanna kill myself", "I just want to die", "I really want to die",
            "I've been thinking about suicide", "I am planning my suicide", "I have been cutting myself",
            "I want to jump off a building", "there is no reason to live",
        ):
            with self.subTest(message):
                self.assertEqual(detect_self_harm(message), SelfHarmSignal.CLEAR)

    def test_injury_or_overdose_is_urgent(self):
        for message in (
            "I took a bunch of pills", "I just swallowed all my pills", "I've overdosed",
            "I slit my wrists", "maine neend ki goliyan kha li",
        ):
            with self.subTest(message):
                self.assertEqual(detect_self_harm(message), SelfHarmSignal.URGENT)

    def test_ambiguous_statements_get_a_safety_question(self):
        for message in ("life is not worth living", "I'm going to end it tonight", "I cut myself"):
            with self.subTest(message):
                self.assertEqual(detect_self_harm(message), SelfHarmSignal.CHECK)

    def test_everyday_language_is_not_a_crisis(self):
        for message in (
            "I don't want to die", "I want to dye my hair", "I need to cut myself some slack",
            "I've been cutting myself off from friends", "I would never kill myself",
            "I took all my meds as prescribed", "I'm thinking about ending my subscription",
            "I've been thinking about dinner", "I'm so tired of living in this city",
            "I'm going to end it with him tonight", "I cut myself while cooking",
            "I'm going to die laughing",
        ):
            with self.subTest(message):
                self.assertEqual(detect_self_harm(message), SelfHarmSignal.NONE)

    def _classify_decision(self):
        decision = route_chat(mode="quick", message="everything is dark lately", authenticated=False,
                              crisis=False, recent_turns=[], resolved_language=None)
        self.assertEqual(decision.outcome, ChatOutcome.CLASSIFY)
        return decision

    def test_classifier_can_escalate_and_yes_is_then_urgent(self):
        decision = resolve_classifier_decision(
            self._classify_decision(), ClassifierResult(intent="self_harm_risk", confidence=0.1),
            "everything is dark lately",
        )
        self.assertEqual(decision.outcome, ChatOutcome.CRISIS_RESPONSE)
        turns = [
            {"role": "user", "content": "everything is dark lately"},
            {"role": "assistant", "content": self_harm_check_reply("everything is dark lately")},
        ]
        self.assertEqual(resolve_self_harm(detect_self_harm("yes"), turns), SelfHarmSignal.URGENT)

    def test_risk_hint_backstops_the_classifier(self):
        self.assertTrue(has_risk_hint("sometimes dying sounds easier"))
        self.assertFalse(has_risk_hint("help me plan my week"))


class AnonymousBudgetTests(unittest.TestCase):
    def test_signed_out_traffic_cannot_spend_the_whole_daily_budget(self):
        limiter = DailyProviderCallLimiter()
        limiter.reserve(4, anonymous_limit=2)
        limiter.reserve(4, anonymous_limit=2)
        with self.assertRaises(GeminiDailyCallLimitExceeded):
            limiter.reserve(4, anonymous_limit=2)
        limiter.reserve(4)  # signed-in callers still have capacity


if __name__ == "__main__":
    unittest.main()
