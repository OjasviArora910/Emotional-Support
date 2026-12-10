import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app import main
from app.services.chat_router import ClassifierResult, language_directive
from test_chat_routing import FakeDb


class ReplyLanguageTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.db = FakeDb()
        self.user = SimpleNamespace(id=uuid.uuid4(), display_name=None)
        self.now = main._now()
        self.conversation = SimpleNamespace(
            id=uuid.uuid4(), user_id=self.user.id, title="Language test", created_at=self.now,
            updated_at=self.now,
        )
        self.enterContext(patch.dict(main.app.dependency_overrides, {
            main.get_db: lambda: self.db,
            main.optional_chat_user: lambda: self.user,
            main.current_user: lambda: self.user,
        }))
        self.enterContext(patch.dict(os.environ, {"SAVED_CHAT_REDIS_ENABLED": "false"}))
        for name in ("persist_request", "lock_active_user"):
            self.enterContext(patch.object(main, name))
        self.enterContext(patch.object(main, "_owned", return_value=self.conversation))
        self.enterContext(patch.object(main, "_memory_enabled", return_value=False))
        self.enterContext(patch.object(main.saved_chat, "saved_message", return_value=None))
        self.enterContext(patch.object(main, "_consume_chat_message_slot", return_value=True))
        self.classify = self.enterContext(patch.object(
            main, "classify_ambiguous_request",
            new=AsyncMock(side_effect=lambda message, **kwargs: ClassifierResult(
                intent="greeting" if message == "hey mu buddy" else "emotional_support", confidence=1.0,
            )),
        ))
        self.generate = self.enterContext(patch.object(main, "_gemini", new=AsyncMock(
            side_effect=lambda *args, language_preference, **kwargs: {
                "en": "That sounds difficult.", "hi": "यह मुश्किल लग रहा है।",
                "hinglish": "Yeh kaafi mushkil lag raha hai.",
            }[language_preference]
        )))
        self.reset_chat()

    def reset_chat(self):
        self.turns = []
        self.state = None
        self.db.scalars = Mock(side_effect=lambda _: [
            SimpleNamespace(id=uuid.uuid4(), created_at=self.now, **turn)
            for turn in reversed(self.turns)
        ])

    def post(self, mode, message, *, send_state=False):
        body = {"mode": mode, "message": message}
        if mode == "quick":
            body["quick_history"] = self.turns[-12:]
        else:
            body["conversation_id"] = str(self.conversation.id)
        if send_state:
            body["reply_language_state"] = self.state
        response = self.client.post("/chat", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.state = result["reply_language_state"]
        self.turns.extend([{"role": "user", "content": message},
                           {"role": "assistant", "content": result["reply"]}])
        return result["reply"]

    def test_screenshot_sequence_and_romanized_negation(self):
        for mode in ("quick", "account"):
            with self.subTest(mode=mode):
                self.reset_chat()
                self.classify.reset_mock()
                greeting = self.post(mode, "hey mu buddy")
                self.assertEqual(greeting, "Hey, good to hear from you! How's your day going?")
                self.assertEqual(self.post(mode, "don't answer in hindi"), "Sure, I'll reply in English.")
                self.assertEqual(self.state, "not_hi")
                self.assertEqual(self.post(mode, "Hindi mein mat bolo"), "Sure, I'll reply in English.")
                self.assertEqual(self.post(mode, "Don't answer in Hindi, use English"),
                                 "Sure, I'll reply in English in this chat.")
                self.assertLessEqual(self.classify.await_count, 1)

    def test_ongoing_one_reply_clear_and_automatic_switch(self):
        for mode in ("quick", "account"):
            with self.subTest(mode=mode):
                self.reset_chat()
                self.assertEqual(self.post(mode, "reply in Hindi"), "ज़रूर, मैं इस चैट में हिंदी में जवाब दूँगा।")
                self.assertEqual(self.post(mode, "I feel anxious."), "यह मुश्किल लग रहा है।")
                self.assertRegex(self.post(mode, "Write Python code.", send_state=True), r"[\u0900-\u097f]")
                self.assertEqual(self.post(mode, "Reply in English for this reply."), "Sure, in English for this reply.")
                self.assertEqual(self.state, "hi")
                self.assertEqual(self.post(mode, "I feel anxious."), "यह मुश्किल लग रहा है।")
                self.assertEqual(self.post(mode, "Switch back to English."), "Sure, I'll reply in English in this chat.")
                self.assertEqual(self.post(mode, "I feel anxious."), "That sounds difficult.")
                self.post(mode, "Clear my language preference.")
                self.assertEqual(self.state, "auto")
                self.assertEqual(self.post(mode, "मुझे बहुत चिंता हो रही है।"), "यह मुश्किल लग रहा है।")
                self.turns[-1]["content"] = "क्या थोड़ा आराम करने का मौका है?"
                self.assertEqual(self.post(mode, "ok"), "यह मुश्किल लग रहा है।")
                self.assertEqual(self.post(mode, "I feel anxious."), "That sounds difficult.")

    def test_language_mentions_are_not_directives(self):
        for message in ("Hindi", "हिंदी", "I study Hindi."):
            self.assertIsNone(language_directive(message))

    def test_automatic_uses_latest_meaningful_message_in_both_modes(self):
        for mode in ("quick", "account"):
            with self.subTest(mode=mode):
                self.reset_chat()
                self.assertEqual(self.post(mode, "मुझे बहुत चिंता हो रही है।"), "यह मुश्किल लग रहा है।")
                self.assertEqual(self.post(mode, "I feel anxious."), "That sounds difficult.")
                self.assertIsNone(self.state)

    def test_saved_history_restores_preference_before_the_current_page(self):
        self.turns = [{"role": "user", "content": "I feel anxious."},
                      {"role": "assistant", "content": "यह मुश्किल लग रहा है।"}]
        self.db.execute = Mock(return_value=[
            ("Reply in English for this reply.", self.now),
            ("I study Hindi.", self.now),
            ("Reply in Hindi.", self.now),
        ])
        response = self.client.get(f"/conversations/{self.conversation.id}/messages?limit=2")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["X-Buddy-Reply-Language-State"], "hi")
        self.db.execute.assert_called_once()
