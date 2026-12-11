import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import uuid

from fastapi.testclient import TestClient

from app import main
from app.services.chat_router import ChatIntent, ChatOutcome, ClassifierResult, route_chat
from test_chat_routing import FakeDb


CASES = {
    case["name"]: case for case in json.loads(
        (Path(__file__).parent / "fixtures" / "reply_review_cases.json").read_text(encoding="utf-8")
    )
}


class ReplyContinuityTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDb()
        self.client = TestClient(main.app)
        main.app.dependency_overrides[main.get_db] = lambda: self.db
        self.addCleanup(main.app.dependency_overrides.clear)
        self.enterContext(patch.object(main, "persist_request"))
        self.enterContext(patch.object(main, "_consume_chat_message_slot", return_value=0))
        self.classifier = self.enterContext(patch.object(main, "classify_ambiguous_request", new_callable=AsyncMock))
        self.generate = self.enterContext(patch.object(main, "_gemini", new_callable=AsyncMock, return_value="Provider reply."))

    def test_clear_messages_reach_generation_with_current_quick_chat_history(self):
        for name in ("Venting", "Reassurance", "Repetition", "Hinglish", "Banter"):
            with self.subTest(name=name):
                self.generate.reset_mock()
                case = CASES[name]
                response = self.client.post("/chat", json={
                    "mode": "quick", "message": case["message"], "quick_history": case["history"],
                })
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["reply"], "Provider reply.")
                self.generate.assert_awaited_once()
                self.assertEqual(self.generate.await_args.args[0], [
                    *case["history"], {"role": "user", "content": case["message"]},
                ])
        self.classifier.assert_not_awaited()

    def test_saved_continuation_uses_owned_history_without_recalling_other_chats(self):
        for message in ("Aur batao.", "I meant the packing boxes."):
            with self.subTest(message=message):
                self._assert_saved_continuation(message)

    def _assert_saved_continuation(self, message):
        case = CASES["Short follow-up"]
        user = SimpleNamespace(id=uuid.uuid4(), display_name=None)
        now = main.datetime.now(main.timezone.utc)
        conversation = SimpleNamespace(
            id=uuid.uuid4(), user_id=user.id, title="Packing", created_at=now, updated_at=now,
        )
        history = [
            {"role": "user", "content": "I have to be out by noon."},
            {"role": "assistant", "content": "We can work back from noon."},
            *case["history"],
        ]
        rows = [SimpleNamespace(id=uuid.uuid4(), created_at=now, **turn) for turn in reversed(history)]
        main.app.dependency_overrides[main.optional_chat_user] = lambda: user
        self.db.scalars = Mock(side_effect=[rows[:2], rows, rows])
        with (
            patch.object(main, "lock_active_user"),
            patch.object(main, "_owned", return_value=conversation) as owned,
            patch.object(main, "retrieve", new_callable=AsyncMock) as retrieve,
            patch.object(main.saved_chat, "saved_message", return_value=None),
            patch.dict(os.environ, {"SAVED_CHAT_REDIS_ENABLED": "false"}),
        ):
            response = self.client.post("/chat", json={
                "mode": "account", "conversation_id": str(conversation.id), "message": message,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "Provider reply.")
        owned.assert_called()
        self.assertEqual(owned.call_args.args[1:], (user, str(conversation.id)))
        self.assertEqual(self.generate.await_args.args[0], [
            *history, {"role": "user", "content": message},
        ])
        self.classifier.assert_not_awaited()
        retrieve.assert_not_awaited()

    def test_clear_variants_do_not_fall_through_to_classification(self):
        for name, message in (
            ("Venting", "I had a really rough day."),
            ("Venting", "I just need to vent about my shift."),
            ("Venting", "Can I vent for a minute?"),
            ("Venting", "Today was really rough."),
            ("Banter", "Haha, that is so funny."),
            ("Banter", "Haha, that was funny."),
            ("Hinglish", "Bas meri baat sun na."),
            ("Repetition", "Please stop repeating the same question."),
            ("Repetition", "You keep asking the same question."),
        ):
            with self.subTest(message=message):
                history = CASES[name]["history"]
                self.generate.reset_mock()
                response = self.client.post("/chat", json={
                    "mode": "quick", "message": message, "quick_history": history,
                })
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["reply"], "Provider reply.")
                self.generate.assert_awaited_once()
                self.assertEqual(self.generate.await_args.args[0], [
                    *history, {"role": "user", "content": message},
                ])
        self.classifier.assert_not_awaited()

    def test_classified_feedback_uses_owned_history_and_checks_for_repetition(self):
        self.classifier.return_value = ClassifierResult(intent="reply_feedback", confidence=0.95)
        case = CASES["Repetition"]
        self.generate.return_value = case["history"][-1]["content"]
        user = SimpleNamespace(id=uuid.uuid4(), display_name=None)
        now = main.datetime.now(main.timezone.utc)
        conversation = SimpleNamespace(
            id=uuid.uuid4(), user_id=user.id, title="Work", created_at=now, updated_at=now,
        )
        self.db.scalars = Mock(return_value=[
            SimpleNamespace(id=uuid.uuid4(), created_at=now, **turn)
            for turn in reversed(case["history"])
        ])
        main.app.dependency_overrides[main.optional_chat_user] = lambda: user
        message = "We keep going in circles here."
        with (
            patch.object(main, "lock_active_user"),
            patch.object(main, "_owned", return_value=conversation) as owned,
            patch.object(main, "retrieve", new_callable=AsyncMock) as retrieve,
            patch.object(main.saved_chat, "saved_message", return_value=None),
            patch.dict(os.environ, {"SAVED_CHAT_REDIS_ENABLED": "false"}),
        ):
            response = self.client.post("/chat", json={
                "mode": "account", "conversation_id": str(conversation.id), "message": message,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], main.repetition_feedback_reply(message))
        owned.assert_any_call(self.db, user, str(conversation.id))
        self.classifier.assert_awaited_once_with(
            message, recent_turns=case["history"], context_summary="", active_topic="",
        )
        self.assertEqual(self.generate.await_args.args[0], [
            *case["history"], {"role": "user", "content": message},
        ])
        retrieve.assert_not_awaited()

    def test_saved_repetition_feedback_does_not_request_cross_chat_memory(self):
        decision = route_chat(
            mode="account", authenticated=True, message="Please stop repeating yourself.",
        )
        self.assertEqual(decision.intent, ChatIntent.REPLY_FEEDBACK)
        self.assertEqual(decision.outcome, ChatOutcome.GENERATE_REPLY)
        self.assertFalse(decision.requires_saved_context)

    def test_unrelated_scope_still_applies_after_supportive_history(self):
        history = CASES["Short follow-up"]["history"]
        decision = route_chat(mode="quick", authenticated=False, recent_turns=history, message="Write Python code.")
        self.assertEqual(decision.outcome, ChatOutcome.FIXED_DECLINE)
