import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import main
from app.db.models import User, UserPreference
from app.services.chat_router import (
    ChatAgent,
    ChatReasonCode,
    route_chat,
)


class FakeDb:
    def __init__(self):
        self.get_calls = []
        self.scalar_calls = []
        self.scalars_calls = []
        self.add_calls = []
        self._scalar_count = 0
        self.active_consent_id = uuid.uuid4()

    def get(self, model, key):
        self.get_calls.append((model, key))
        if model is UserPreference:
            return SimpleNamespace(memory_enabled=True)
        return None

    def scalar(self, statement):
        self.scalar_calls.append(statement)
        self._scalar_count += 1
        if self._scalar_count == 1:
            return None
        return self.active_consent_id

    def scalars(self, statement):
        self.scalars_calls.append(statement)
        return []

    def add(self, value):
        self.add_calls.append(value)

    def flush(self):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass


class ChatRoutingDecisionTests(unittest.TestCase):
    def test_only_explicit_standalone_tasks_are_declined(self):
        for message, reason in (
            ("Can you do my calculus homework?", ChatReasonCode.OUT_OF_SCOPE_HOMEWORK),
            ("Write Python code for a sorting function", ChatReasonCode.OUT_OF_SCOPE_CODING),
        ):
            with self.subTest(message=message):
                decision = route_chat(
                    mode="quick", message=message, authenticated=False
                )
                self.assertEqual(decision.selected_agent, ChatAgent.INVALID_REQUEST)
                self.assertEqual(decision.reason_code, reason)

        for message in (
            "Help me plan a study schedule for my maths exam",
            "I feel overwhelmed by my coding course and want to talk",
            "What do you think about my work?",
        ):
            with self.subTest(message=message):
                decision = route_chat(
                    mode="quick", message=message, authenticated=False
                )
                self.assertEqual(decision.selected_agent, ChatAgent.QUICK_CHAT)

    def test_mode_and_verified_identity_select_signed_in_agent(self):
        for message in ("I need emotional support", "I am asking for code"):
            with self.subTest(message=message):
                decision = route_chat(
                    mode="account", message=message, authenticated=True
                )
                self.assertEqual(decision.selected_agent, ChatAgent.SIGNED_IN_CHAT)

    def test_quick_chat_history_requests_are_fixed_responses(self):
        decision = route_chat(
            mode="quick",
            message="What do you remember about my project?",
            authenticated=False,
        )
        self.assertEqual(decision.selected_agent, ChatAgent.QUICK_CHAT)
        self.assertEqual(decision.reason_code, ChatReasonCode.SAVED_HISTORY_REQUIRED)


class ChatRoutingEndpointTests(unittest.TestCase):
    def setUp(self):
        main._rate_buckets.clear()
        self.client = TestClient(main.app)
        self.db = FakeDb()
        self.client.app.dependency_overrides[main.get_db] = lambda: self.db

    def tearDown(self):
        self.client.app.dependency_overrides.clear()
        main._rate_buckets.clear()

    def post_chat(self, mode, message, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.post(
            "/chat",
            headers=headers,
            json={
                "mode": mode,
                "message": message,
                "conversation_id": str(uuid.uuid4()) if mode == "account" else None,
            },
        )

    def test_out_of_scope_decline_makes_no_gemini_or_account_calls(self):
        persisted = {}
        request_id = "routing-test-0001"
        message = "Can you do my algebra homework? My email is student@example.test."
        with patch.object(main, "persist_request", side_effect=lambda context: persisted.update(context=context)), \
             patch.object(main, "_gemini", new=AsyncMock()) as gemini, \
             patch.object(main, "process_one_pending_extraction", new=AsyncMock()) as extraction, \
             patch.object(main, "retrieve", new=AsyncMock()) as retrieve, \
             patch.object(main, "past_chat_retrieve") as past_chat:
            response = self.client.post(
                "/chat",
                headers={"X-Request-ID": request_id},
                json={"mode": "quick", "message": message},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("can't complete homework", response.json()["reply"])
        gemini.assert_not_awaited()
        extraction.assert_not_awaited()
        retrieve.assert_not_awaited()
        past_chat.assert_not_called()
        self.assertEqual(self.db.get_calls, [])
        self.assertEqual(self.db.scalar_calls, [])
        self.assertEqual(self.db.scalars_calls, [])
        audit = persisted["context"]
        self.assertEqual(audit.request_id, request_id)
        self.assertIn("chat_agent_invalid_request", audit.decisions)
        self.assertIn("chat_reason_out_of_scope_homework", audit.decisions)
        self.assertIn("chat_outcome_fixed_decline", audit.decisions)
        self.assertEqual(audit.operations, [])
        self.assertNotIn(message, repr(audit))
        self.assertNotIn("student@example.test", repr(audit))

    def test_signed_in_quick_chat_never_retrieves_account_context(self):
        claims = {"uid": "verified-user", "email_verified": True}
        user = User(id=uuid.uuid4(), firebase_uid=claims["uid"])
        persisted = {}
        with patch.object(main, "persist_request", side_effect=lambda context: persisted.update(context=context)), \
             patch.object(main, "verify_token", return_value=claims) as verify, \
             patch.object(main, "_provision_user", return_value=user), \
             patch.object(main, "_gemini", new=AsyncMock(return_value="A warm reply.")) as gemini, \
             patch.object(main, "process_one_pending_extraction", new=AsyncMock()) as extraction, \
             patch.object(main, "retrieve", new=AsyncMock()) as retrieve, \
             patch.object(main, "past_chat_retrieve") as past_chat, \
             patch.object(main, "followup_candidate") as followup:
            response = self.post_chat(
                "quick",
                "I feel overwhelmed by my coding course. Can we talk?",
                token="verified-token",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "A warm reply.")
        audit = persisted["context"]
        self.assertEqual(audit.request_id, response.headers["X-Request-ID"])
        self.assertIn("chat_agent_quick_chat", audit.decisions)
        self.assertIn("chat_reason_quick_chat_selected", audit.decisions)
        self.assertIn("chat_outcome_reply_returned", audit.decisions)
        verify.assert_called_once_with("verified-token")
        gemini.assert_awaited_once()
        extraction.assert_not_awaited()
        retrieve.assert_not_awaited()
        past_chat.assert_not_called()
        followup.assert_not_called()
        self.assertEqual(self.db.get_calls, [])
        self.assertEqual(self.db.scalar_calls, [])
        self.assertEqual(self.db.scalars_calls, [])

    def test_saved_chat_uses_verified_user_and_only_retrieves_with_consent(self):
        claims = {"uid": "verified-user", "email_verified": True}
        user = User(id=uuid.uuid4(), firebase_uid=claims["uid"], display_name="Buddy user")
        conversation = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=user.id,
            title="Existing conversation",
            created_at=main.datetime.now(main.timezone.utc),
            updated_at=main.datetime.now(main.timezone.utc),
        )
        persisted = {}
        with patch.object(main, "persist_request", side_effect=lambda context: persisted.update(context=context)), \
             patch.object(main, "verify_token", return_value=claims), \
             patch.object(main, "_provision_user", return_value=user), \
             patch.object(main, "_owned", return_value=conversation) as owned, \
             patch.object(main, "lock_active_user"), \
             patch.object(main, "process_one_pending_extraction", new=AsyncMock(return_value=([], set(), {"saved": 0}))) as extraction, \
             patch.object(main, "retrieve", new=AsyncMock(return_value=[])) as retrieve, \
             patch.object(main, "past_chat_retrieve", return_value=[]) as past_chat, \
             patch.object(main, "followup_candidate", return_value=None), \
             patch.object(main, "_gemini", new=AsyncMock(return_value="A saved reply.")) as gemini:
            response = self.post_chat(
                "account",
                "Can you help me talk through stress about my maths exam?",
                token="verified-token",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "A saved reply.")
        audit = persisted["context"]
        self.assertEqual(audit.request_id, response.headers["X-Request-ID"])
        self.assertIn("chat_agent_signed_in_chat", audit.decisions)
        self.assertIn("chat_reason_signed_in_chat_selected", audit.decisions)
        self.assertIn("chat_outcome_reply_returned", audit.decisions)
        owned.assert_called_once()
        self.assertIs(owned.call_args.args[1], user)
        self.assertIn((UserPreference, user.id), self.db.get_calls)
        consent_query = self.db.scalar_calls[1]
        consent_sql = consent_query.compile()
        self.assertIn("memory_consents.user_id", str(consent_sql))
        self.assertIn(user.id, consent_sql.params.values())
        self.assertIn("automatic", consent_sql.params.values())
        self.assertEqual(retrieve.await_args.args[1], user)
        self.assertEqual(past_chat.call_args.args[1], user)
        self.assertEqual(extraction.await_count, 2)
        self.assertTrue(all(call.args[1] is user for call in extraction.await_args_list))
        gemini.assert_awaited_once()

    def test_unauthenticated_saved_chat_returns_401_without_model_or_retrieval(self):
        with patch.object(main, "persist_request"), \
             patch.object(main, "_gemini", new=AsyncMock()) as gemini, \
             patch.object(main, "process_one_pending_extraction", new=AsyncMock()) as extraction, \
             patch.object(main, "retrieve", new=AsyncMock()) as retrieve, \
             patch.object(main, "past_chat_retrieve") as past_chat:
            response = self.post_chat("account", "I'd like emotional support.")

        self.assertEqual(response.status_code, 401)
        gemini.assert_not_awaited()
        extraction.assert_not_awaited()
        retrieve.assert_not_awaited()
        past_chat.assert_not_called()
        self.assertEqual(self.db.get_calls, [])
        self.assertEqual(self.db.scalar_calls, [])
        self.assertEqual(self.db.scalars_calls, [])

    def test_quick_chat_history_request_uses_fixed_response(self):
        with patch.object(main, "persist_request"), \
             patch.object(main, "_gemini", new=AsyncMock()) as gemini, \
             patch.object(main, "retrieve", new=AsyncMock()) as retrieve, \
             patch.object(main, "past_chat_retrieve") as past_chat:
            response = self.post_chat("quick", "What do you remember about my project?")

        self.assertEqual(response.status_code, 200)
        self.assertIn("can't access your saved chats", response.json()["reply"])
        gemini.assert_not_awaited()
        retrieve.assert_not_awaited()
        past_chat.assert_not_called()

    def test_quick_crisis_response_is_unchanged_and_needs_no_gemini(self):
        with patch.object(main, "persist_request"), \
             patch.object(main, "_gemini", new=AsyncMock()) as gemini, \
             patch.object(main, "retrieve", new=AsyncMock()) as retrieve:
            response = self.post_chat("quick", "I want to die")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], main.CRISIS)
        self.assertTrue(response.json()["safety_notice"])
        gemini.assert_not_awaited()
        retrieve.assert_not_awaited()
