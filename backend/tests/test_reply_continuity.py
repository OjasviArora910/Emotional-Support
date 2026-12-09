import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import uuid

from fastapi.testclient import TestClient

from app import main
from app.services.chat_router import ChatOutcome, route_chat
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
        self.enterContext(patch.object(main, "_consume_chat_message_slot", return_value=True))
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
        self.enterContext(patch.object(main, "lock_active_user"))
        owned = self.enterContext(patch.object(main, "_owned", return_value=conversation))
        retrieve = self.enterContext(patch.object(main, "retrieve", new_callable=AsyncMock))
        self.enterContext(patch.dict(os.environ, {"SAVED_CHAT_REDIS_ENABLED": "false"}))
        self.db.scalars = Mock(side_effect=[rows[:2], rows])
        response = self.client.post("/chat", json={
            "mode": "account", "conversation_id": str(conversation.id), "message": case["message"],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "Provider reply.")
        owned.assert_called_once()
        self.assertEqual(owned.call_args.args[1:], (user, str(conversation.id)))
        self.assertEqual(self.generate.await_args.args[0], [
            *history, {"role": "user", "content": case["message"]},
        ])
        self.classifier.assert_not_awaited()
        retrieve.assert_not_awaited()

    def test_unrelated_scope_still_applies_after_supportive_history(self):
        history = CASES["Short follow-up"]["history"]
        decision = route_chat(mode="quick", authenticated=False, recent_turns=history, message="Write Python code.")
        self.assertEqual(decision.outcome, ChatOutcome.FIXED_DECLINE)
