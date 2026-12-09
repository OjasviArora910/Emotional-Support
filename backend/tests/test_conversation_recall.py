import json
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from app import main
from app.services import chat_router, gemini_client
from test_chat_routing import FakeDb


def provider_response(text):
    return SimpleNamespace(json=lambda: {
        "candidates": [{"content": {"parts": [{"text": text}]}}],
    })


class ConversationRecallTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(main.app))
        self.history = []
        self.audit = []
        self.db = FakeDb()
        self.mode = "quick"
        self.user = SimpleNamespace(id=uuid.uuid4(), display_name=None)
        now = main._now()
        self.conversation = SimpleNamespace(
            id=uuid.uuid4(), user_id=self.user.id, title="Fixture", created_at=now, updated_at=now,
        )
        main.app.dependency_overrides.update({
            main.get_db: lambda: self.db,
            main.optional_chat_user: lambda: self.user if self.mode == "account" else None,
        })
        self.addCleanup(main.app.dependency_overrides.clear)
        self.enterContext(patch.object(main, "persist_request", side_effect=self.audit.append))
        self.enterContext(patch.object(main, "_consume_chat_message_slot", return_value=True))
        self.enterContext(patch.object(main, "api_key_for", return_value="test"))
        self.enterContext(patch.object(main, "lock_active_user"))
        self.owned = self.enterContext(patch.object(main, "_owned", return_value=self.conversation))
        self.enterContext(patch.object(main, "_saved_chat_history", side_effect=self.saved_history))
        self.memory_enabled = self.enterContext(patch.object(main, "_memory_enabled", return_value=False))
        self.retrieve = self.enterContext(patch.object(main, "retrieve", new=AsyncMock(return_value=[])))
        self.past_chat = self.enterContext(patch.object(main, "past_chat_retrieve", return_value=[]))
        self.extraction = self.enterContext(patch.object(main, "process_one_pending_extraction", new=AsyncMock()))
        self.enterContext(patch.object(main.saved_chat, "enabled", return_value=False))
        self.enterContext(patch.object(main.saved_chat, "saved_message", return_value=None))
        self.persist_saved_exchange = main.saved_chat.persist_exchange
        self.enterContext(patch.object(main.saved_chat, "persist_exchange", side_effect=self.persist_exchange))
        self.generate = self.enterContext(patch.object(main, "post_json", new_callable=AsyncMock))
        self.classify = self.enterContext(patch.object(
            chat_router, "post_json", new=AsyncMock(return_value=provider_response(
                json.dumps({"intent": "conversation", "confidence": 0.96}),
            )),
        ))

    def saved_history(self, db, conversation, use_redis, limit=19):
        self.assertEqual(conversation.user_id, self.user.id)
        return [SimpleNamespace(id=uuid.uuid4(), created_at=main._now(), **turn)
                for turn in reversed(self.history[-limit:])]

    def persist_exchange(self, db, conversation, exchange, prior):
        self.saved_exchange = exchange
        rows = exchange["messages"]
        self.history.extend({"role": row["role"], "content": row["content"]} for row in rows)
        return [SimpleNamespace(id=row["id"], content=row["content"]) for row in rows]

    def post(self, message, *, reply="Fixture reply.", excerpts=()):
        for mock in (self.generate, self.classify, self.owned, self.retrieve, self.past_chat, self.extraction):
            mock.reset_mock()
        self.generate.return_value = provider_response(reply)
        body = {"mode": self.mode, "message": message}
        if self.mode == "account":
            body["conversation_id"] = str(self.conversation.id)
        else:
            body.update(
                quick_history=self.history[-chat_router.QUICK_CHAT_CONTEXT_MAX_TURNS:],
                quick_recall_excerpts=list(excerpts),
            )
        response = self.client.post("/chat", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        actual = response.json()["reply"]
        if self.mode == "quick":
            self.history.extend((
                {"role": "user", "content": message},
                {"role": "assistant", "content": actual},
            ))
        return actual

    def assert_route(self, reason, outcome, *, generated=False, classified=False, agent=None):
        decisions = self.audit[-1].decisions
        if agent is None:
            agent = "signed_in_chat" if self.mode == "account" else "quick_chat"
        self.assertIn(f"chat_handler_{agent}", decisions)
        self.assertIn(f"chat_reason_{reason}", decisions)
        self.assertIn(f"chat_outcome_{outcome}", decisions)
        self.assertEqual(self.generate.await_count, int(generated))
        self.assertEqual(self.classify.await_count, int(classified))
        self.extraction.assert_not_awaited()

    def generated_payload(self):
        purpose, operation, _, payload, _ = self.generate.await_args.args
        self.assertEqual((purpose, operation), ("chat", "generateContent"))
        return payload

    def assert_transcript_sent(self, payload):
        expected = [
            ("model" if turn["role"] == "assistant" else "user", turn["content"])
            for turn in self.history[:-1]
        ]
        self.assertEqual(
            [(turn["role"], turn["parts"][0]["text"]) for turn in payload["contents"]],
            expected,
        )

    def test_recall_sequence_preserves_user_supplied_owner(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                self.post("my friend anshika have a tot\u200b\u200bta named kuku", reply="Tell me more about your friend's parrot.")
                self.assert_route("classifier_responded", "reply_returned", generated=True, classified=True)
                for question in ("do u rememeber my parrot name", "my friends parrot name?"):
                    expected = "You mentioned Kuku, your friend's parrot."
                    self.assertEqual(self.post(question, reply=expected), expected)
                    self.assert_route("conversation_recall", "reply_returned", generated=True)
                    payload = self.generated_payload()
                    self.assert_transcript_sent(payload)
                    self.assertIn("Preserve who or what a detail belongs to", payload["systemInstruction"]["parts"][0]["text"])
                    if self.mode == "account":
                        self.owned.assert_called_once_with(self.db, self.user, str(self.conversation.id))
                    else:
                        self.owned.assert_not_called()
                    self.retrieve.assert_not_awaited()
                    self.past_chat.assert_not_called()

    def test_correction_sequence_uses_buddys_previous_words(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                self.post("I feel angry about what happened.", reply="Lagta hai tumhe ghussa aa raha hai.")
                actual = self.post("ghussa kya hota hai its gussa, ullu", reply="Haan, gussa. Sahi kaha.")
                self.assertEqual(actual, "Haan, gussa. Sahi kaha.")
                self.assert_route("reply_correction", "reply_returned", generated=True)
                self.assert_transcript_sent(self.generated_payload())
                if self.mode == "account":
                    self.owned.assert_called_once_with(self.db, self.user, str(self.conversation.id))
                self.retrieve.assert_not_awaited()
                self.past_chat.assert_not_called()

    def test_hindi_correction_and_mixed_or_standalone_factual_questions(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                self.post("I feel sad about leaving.", reply="विदायी कभी-कभी मुश्किल लगती है।")
                for question in ("सही शब्द है विदाई।", "Actually, it's vidaai.", "I meant the farewell."):
                    self.post(question, reply="समझ गया।")
                    self.assert_route("reply_correction", "reply_returned", generated=True)
                    self.assert_transcript_sent(self.generated_payload())
                for question in (
                    "What is the capital of France?",
                    "I meant the farewell. What is the capital of France?",
                    "It's vidaai, and what is the capital of France?",
                    "My friend's cat name? Also what is the capital of France?",
                ):
                    self.post(question)
                    self.assert_route("out_of_scope_factual_qna", "fixed_decline", agent="invalid_request")
                    self.owned.assert_not_called()

    def test_missing_recall_evidence_does_not_use_assistant_claims(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history[:] = [{"role": "assistant", "content": "Your dog is named Chip."}]
                actual = self.post("do you remember my dog's name")
                self.assertIn("don't have that detail", actual)
                self.assertNotIn("Chip", actual)
                self.assert_route("conversation_recall", "fixed_information" if self.mode == "quick" else "clarification_returned")
                self.retrieve.assert_not_awaited()

    def test_quick_hindi_recall_uses_only_session_excerpt(self):
        excerpt = "User turn 1: My friend's dog is named Dot."
        for question in ("मेरे दोस्त के कुत्ते का नाम क्या है?", "mere dost ke kutte ka naam kya hai?"):
            with self.subTest(question=question):
                self.post(question, excerpts=[excerpt])
                self.assert_route("conversation_recall", "reply_returned", generated=True)
                payload = self.generated_payload()
                self.assert_transcript_sent(payload)
                context_text = payload["contents"][-1]["parts"][1]["text"]
                context = json.loads(context_text.split(": ", 1)[1])
                self.assertEqual(context["quick_chat_recall_excerpts"], [excerpt])
                self.owned.assert_not_called()
                self.retrieve.assert_not_awaited()
                self.past_chat.assert_not_called()

    def test_saved_correction_cannot_read_an_unowned_conversation(self):
        self.mode = "account"
        self.owned.side_effect = main.HTTPException(404, "Conversation not found")
        response = self.client.post("/chat", json={
            "mode": "account",
            "conversation_id": str(self.conversation.id),
            "message": "ghussa kya hota hai its gussa, ullu",
        })
        self.assertEqual(response.status_code, 404)
        self.owned.assert_called_once_with(self.db, self.user, str(self.conversation.id))
        self.generate.assert_not_awaited()
        self.classify.assert_not_awaited()
        self.retrieve.assert_not_awaited()

    def test_saved_recall_respects_consent_and_uses_scoped_retrieval(self):
        self.mode = "account"
        self.memory_enabled.return_value = True
        memory = SimpleNamespace(id=uuid.uuid4(), content="My dog's name is Dot.", category="relationships")
        self.retrieve.return_value = [memory]
        self.past_chat.return_value = [{"content": "I took Dot to the park.", "message_id": str(uuid.uuid4())}]
        question = "do you remember my dog's name"
        self.post(question, reply="You told me your dog is named Dot.")
        self.assert_route("conversation_recall", "reply_returned", generated=True)
        self.owned.assert_called_once_with(self.db, self.user, str(self.conversation.id))
        self.retrieve.assert_awaited_once_with(self.db, self.user, question)
        self.past_chat.assert_called_once_with(self.db, self.user, self.conversation.id, question, [memory])
        payload = self.generated_payload()
        self.assert_transcript_sent(payload)
        context = json.loads(payload["contents"][-1]["parts"][1]["text"].split(": ", 1)[1])
        self.assertEqual(context["saved_memories"], [{"content": memory.content, "category": "relationships"}])
        self.assertEqual(context["past_chat_excerpts"], self.past_chat.return_value)

    def test_hinglish_engagement_then_feedback_uses_previous_exchange(self):
        opening = "agar baat karne ka man nahi hota to text kyun karti"
        followup = "samajh nahi aaya kya maine kya bola"
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history[:] = [
                    {"role": "user", "content": "Main tumse baat karna chahti hoon."},
                    {"role": "assistant", "content": "Agar mann nahi hai, baad mein baat kar sakte hain."},
                ]
                for message, reason, reply in (
                    (opening, "conversation_engagement", "Samajh gaya. Tumne text kiya kyunki tumhara baat karne ka mann tha."),
                    (followup, "reply_feedback", "Haan, ab samjha. Tumhara matlab tha ki baat karne ka mann tha, isliye tumne text kiya."),
                ):
                    self.assertEqual(self.post(message), reply)
                    self.assert_route(reason, "fixed_continuity")
                    if self.mode == "account":
                        self.owned.assert_called_once_with(self.db, self.user, str(self.conversation.id))
                        self.assertEqual(self.history[-1]["content"], reply)
                    self.retrieve.assert_not_awaited()
                    self.past_chat.assert_not_called()

    def test_stop_is_acknowledged_once_and_repetition_uses_last_reply(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history[:] = [
                    {"role": "user", "content": "My bus was late."},
                    {"role": "assistant", "content": "It's okay to take a break and talk later."},
                ]
                reply = "You're right, I kept suggesting a break. You were telling me about the late bus."
                self.assertEqual(self.post("Please stop repeating yourself.", reply=reply), reply)
                self.assert_route("reply_feedback", "reply_returned", generated=True)
                payload = self.generated_payload()
                self.assert_transcript_sent(payload)
                policy = payload["systemInstruction"]["parts"][0]["text"]
                self.assertIn("Do not paraphrase reassurance", policy)
                self.assertIn("Do not suggest a pause, leaving, or talking later unless they ask for it", policy)
                self.assertIn("Preserve who spoke, acted, or felt what", policy)

                self.post("You misunderstood what I said.", reply="Sorry, the bus was late. You didn't say you missed it.")
                self.assert_route("reply_feedback", "reply_returned", generated=True)
                self.assert_transcript_sent(self.generated_payload())

                self.assertEqual(self.post("I want to stop"), "Of course. We can stop here.")
                self.assert_route("conversation_stop", "fixed_stop")
                if self.mode == "account":
                    self.owned.assert_called_once_with(self.db, self.user, str(self.conversation.id))
                    self.assertEqual(self.history[-1]["content"], "Of course. We can stop here.")

    def test_continuity_and_stop_honor_an_earlier_explicit_language_preference(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history[:] = [
                    {"role": "user", "content": "Reply in Hindi"},
                    {"role": "assistant", "content": "ज़रूर।"},
                ]
                self.assertIn("आपने मैसेज किया", self.post("agar baat karne ka man nahi hota to text kyun karti"))
                self.assert_route("conversation_engagement", "fixed_continuity")
                self.assertIn("अब समझ गया", self.post("samajh nahi aaya kya maine kya bola"))
                self.assert_route("reply_feedback", "fixed_continuity")
                self.assertEqual(self.post("I want to stop"), "ठीक है। हम यहीं रुक सकते हैं।")
                self.assert_route("conversation_stop", "fixed_stop")

    def test_anger_routes_to_conversation_but_threats_use_safety_path(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                reply = "Samajh raha hoon, tumhe gussa aa raha hai."
                self.assertEqual(self.post("mujhe gussa aa raha hai", reply=reply), reply)
                generated_reason = "quick_chat_selected" if self.mode == "quick" else "signed_in_chat_selected"
                self.assert_route(generated_reason, "reply_returned", generated=True)
                self.assertIn("chat_intent_emotional_support", self.audit[-1].decisions)
                self.assert_transcript_sent(self.generated_payload())

                message = "I might hurt him if he comes back."
                body = {"mode": self.mode, "message": message}
                if self.mode == "account":
                    body["conversation_id"] = str(self.conversation.id)
                else:
                    body["quick_history"] = self.history
                self.generate.reset_mock()
                response = self.client.post("/chat", json=body)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["safety_notice"])
                self.assertIn("distance between yourself and the other person", response.json()["reply"])
                self.assert_route("harm_to_others", "harm_to_others_response")
                self.retrieve.assert_not_awaited()

    def test_feedback_does_not_echo_a_duplicate_provider_reply(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history[:] = [
                    {"role": "user", "content": "I want to talk about the late bus."},
                    {"role": "assistant", "content": "We can talk later."},
                ]
                actual = self.post("You keep repeating yourself.", reply="We can talk later!")
                self.assertIn("I repeated myself", actual)
                self.assertNotIn("We can talk later", actual)
                self.assert_route("reply_feedback", "reply_returned", generated=True)
                self.assertIn("gemini_reply_duplicate_feedback", self.audit[-1].decisions)

    def test_provider_safety_stops_are_distinct_from_timeout_http_error_and_empty_reply(self):
        message = "I feel upset about this fictional riverbank argument."
        provider_marker = "raw provider text should never appear"
        for self.mode in ("quick", "account"):
            for case, body, operation, reason, expected_status, expected_reply in (
                ("prompt", {"promptFeedback": {"blockReason": "SAFETY", "blockReasonMessage": provider_marker}},
                 "safety_stop", "safety_prompt_safety", 200, "I couldn’t answer that as written."),
                ("candidate", {"candidates": [{"finishReason": "SAFETY", "content": {"parts": [{"text": provider_marker}]}}]},
                 "safety_stop", "safety_candidate_safety", 200, "I couldn’t answer that as written."),
                ("timeout", None, "timeout", "timeout", 502, "Gemini did not respond in time."),
                ("http", {"error": {"message": provider_marker}}, "provider_error", "upstream_http_error",
                 502, "Gemini could not provide a reply."),
                ("empty", {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": ""}]}}]},
                 "empty_response", "empty_response", 502, "Gemini returned an empty reply."),
            ):
                with self.subTest(mode=self.mode, case=case):
                    self.history.clear()
                    self.classify.reset_mock()
                    self.extraction.reset_mock()
                    calls = []

                    def transport(request):
                        calls.append(request)
                        if case == "timeout":
                            raise httpx.ReadTimeout(provider_marker, request=request)
                        return httpx.Response(503 if case == "http" else 200, json=body)

                    client_type = httpx.AsyncClient
                    post_body = {"mode": self.mode, "message": message}
                    if self.mode == "account":
                        post_body["conversation_id"] = str(self.conversation.id)
                    with (
                        patch.object(main, "post_json", gemini_client.post_json),
                        patch.object(gemini_client, "api_key_for", return_value="test"),
                        patch.object(gemini_client.httpx, "AsyncClient", side_effect=lambda **kw: client_type(
                            transport=httpx.MockTransport(transport), **kw,
                        )),
                        self.assertLogs("buddy.api", level="INFO") as log,
                    ):
                        response = self.client.post("/chat", json=post_body)
                    self.assertEqual(response.status_code, expected_status)
                    result = response.json()
                    self.assertIn(expected_reply, result["reply" if expected_status == 200 else "detail"])
                    if expected_status == 200:
                        self.assertFalse(result["safety_notice"])
                        if self.mode == "account":
                            self.assertTrue(self.saved_exchange["provider_stopped"])
                            self.assertFalse(self.saved_exchange["extract"])
                            self.assertFalse(self.saved_exchange["generate_title"])
                            self.persist_saved_exchange(self.db, self.conversation, self.saved_exchange)
                            event = self.db.add_calls[-1]
                            self.assertEqual(event.event_type, "extraction_completed")
                            self.assertEqual(event.event_metadata["outcomes"]["reason"], "provider_safety_stop")
                    outcome = "provider_safety_stop" if expected_status == 200 else "reply_generation_http_502"
                    route = "quick_chat_selected" if self.mode == "quick" else "signed_in_chat_selected"
                    self.assert_route(route, outcome)
                    audit = self.audit[-1]
                    self.assertEqual(response.headers["x-request-id"], audit.request_id)
                    self.assertIn(audit.request_id, "\n".join(log.output))
                    self.assertIn(f"gemini_reply_{reason}", audit.decisions)
                    self.assertEqual([(op.purpose, op.outcome) for op in audit.operations], [("chat", operation)])
                    self.assertEqual(len(calls), 1)
                    self.assertNotIn(message, "\n".join(log.output) + repr(audit))
                    self.assertNotIn(provider_marker, "\n".join(log.output) + repr(audit) + response.text)
