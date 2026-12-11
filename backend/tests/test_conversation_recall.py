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
        self.enterContext(patch.object(main, "_consume_chat_message_slot", return_value=0))
        self.enterContext(patch.object(main, "_daily_chat_allowed", new=AsyncMock(return_value=True)))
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
        self.last_response = response.json()
        actual = self.last_response["reply"]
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

    def test_new_chat_greeting_does_not_carry_over_the_evening_plan(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                self.post("Help me plan my evening.", reply="Let's fit in dinner and a walk.")
                old_history = self.history[:]
                self.history.clear()
                if self.mode == "account":
                    self.conversation.id = uuid.uuid4()
                self.assertEqual(self.post("hey buddly"), chat_router.greeting_reply("en"))
                self.assert_route("quick_chat_selected" if self.mode == "quick" else "signed_in_chat_selected", "fixed_greeting")
                self.assertEqual([turn["content"] for turn in self.history], ["hey buddly", chat_router.greeting_reply("en")])

                self.post("Help me make a study schedule.", reply="How much time do you have?")
                self.assert_transcript_sent(self.generated_payload())
                self.assertNotIn(old_history[-1]["content"], json.dumps(self.generated_payload()))
                self.post("2 hours", reply="Let's give you two 50-minute blocks and time to take a break.")
                self.assert_transcript_sent(self.generated_payload())
                self.assertIn("How much time do you have?", json.dumps(self.generated_payload()))

    def test_first_saved_chat_reply_does_not_retrieve_previous_chat_context(self):
        self.mode = "account"
        self.memory_enabled.return_value = True
        self.retrieve.return_value = [
            SimpleNamespace(id=uuid.uuid4(), content="Earlier chat about a trip.", category="plans"),
        ]
        self.past_chat.return_value = [{"content": "Old chat about travel."}]
        self.extraction.return_value = ([], set(), {"saved": 0})

        self.post("Help me plan my evening.", reply="What would you like to fit in?")
        self.assertEqual(self.generated_payload()["contents"], [
            {"role": "user", "parts": [{"text": "Help me plan my evening."}]},
        ])
        self.retrieve.assert_not_awaited()
        self.past_chat.assert_not_called()

    def test_evening_plan_keeps_duration_and_activities_in_both_modes(self):
        plan = "For your 5 hours: movie (2h), dine out (1h), ice cream (30m), and a short walk or travel time (1h 30m)."
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                self.post("Help me plan my evening.", reply="How much time do you have and what would you like to do?")
                self.classify.return_value = provider_response(json.dumps({"intent": "uncertain", "confidence": 0.4}))
                question = "Which activities do you want to fit in?"
                self.assertEqual(self.post("5 hours", reply=question), question)
                self.assert_route("contextual_follow_up", "reply_returned", generated=True, classified=True)
                self.assert_transcript_sent(self.generated_payload())

                message = "movie , dine out and ice cream and whateevr u can add"
                self.classify.return_value = provider_response(json.dumps({
                    "intent": "vague_follow_up", "confidence": 0.95, "reference_found": False,
                }))
                reply = self.post(message, reply=plan)
                self.assertEqual(reply, plan)
                for detail in ("5 hours", "movie", "dine out", "ice cream"):
                    self.assertIn(detail, reply)
                self.assertNotIn("?", reply)
                self.assert_route("contextual_follow_up", "reply_returned", generated=True, classified=True)
                self.assert_transcript_sent(self.generated_payload())
                classifier_payload = self.classify.await_args.args[3]
                classified = json.loads(classifier_payload["contents"][0]["parts"][0]["text"])
                self.assertEqual(classified["recent_turns"], self.history[:-2])
                self.assertEqual(classified["latest_message"], message)

                self.assertEqual(self.post("Yhanks"), "You're welcome.")
                self.generate.assert_not_awaited()
                self.classify.assert_not_awaited()
                self.assertEqual(self.post("yup"), "Got it.")
                self.generate.assert_not_awaited()
                self.assertIn("official", self.post("Book two tickets for the movie.").lower())
                self.assert_route(
                    "out_of_scope_external_task", "fixed_decline", agent="invalid_request",
                )

    def test_hinglish_plan_handles_short_typo_and_asks_for_only_missing_detail(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                self.classify.return_value = provider_response(json.dumps({"intent": "practical_planning", "confidence": 0.95}))
                self.post("Kal ke liye ek study schedule bana do.", reply="Kitna time hai, aur kaunse subjects cover karne hain?")
                self.classify.return_value = provider_response(json.dumps({"intent": "uncertain", "confidence": 0.4}))
                self.assertEqual(self.post("2 ghnte", reply="Kaunse subjects cover karne hain?"), "Kaunse subjects cover karne hain?")
                self.assert_route("contextual_follow_up", "reply_returned", generated=True, classified=True)
                clarification = "Kaunsa subject? Naam bata do, main 2 ghante ka plan bana dunga."
                self.assertEqual(self.post("woh wala", reply=clarification), clarification)
                self.assert_transcript_sent(self.generated_payload())
                plan = "2 ghante mein 50 min maths, 10 min break, aur 60 min science revision."
                self.assertEqual(self.post("maths aur scince", reply=plan), plan)
                self.assert_transcript_sent(self.generated_payload())

    def test_hindi_time_fragment_answers_the_last_question(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history[:] = [
                    {"role": "user", "content": "मुझे पढ़ाई और आराम का समय तय करना है।"},
                    {"role": "assistant", "content": "आपके पास कितना समय है?"},
                ]
                self.classify.return_value = provider_response(json.dumps({"intent": "uncertain", "confidence": 0.4}))
                plan = "२ घंटे में ७५ मिनट पढ़ाई और ४५ मिनट आराम के लिए रख सकते हैं।"
                self.assertEqual(self.post("२ घंटे", reply=plan), plan)
                self.assert_route("contextual_follow_up", "reply_returned", generated=True, classified=True)
                self.assert_transcript_sent(self.generated_payload())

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
                        self.owned.assert_any_call(self.db, self.user, str(self.conversation.id))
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
                payload = self.generated_payload()
                self.assert_transcript_sent(payload)
                self.assertIn("answer in Hinglish", payload["systemInstruction"]["parts"][1]["text"])
                if self.mode == "account":
                    self.owned.assert_any_call(self.db, self.user, str(self.conversation.id))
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
                self.history.clear()
                self.assertIn("don't have that detail", self.post("my friends parrot name?"))
                self.assert_route("conversation_recall", "fixed_information" if self.mode == "quick" else "clarification_returned")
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
        self.owned.assert_any_call(self.db, self.user, str(self.conversation.id))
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
        self.owned.assert_any_call(self.db, self.user, str(self.conversation.id))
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
                        self.owned.assert_any_call(self.db, self.user, str(self.conversation.id))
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
                    self.owned.assert_any_call(self.db, self.user, str(self.conversation.id))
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

                for message, safe_reply in (
                    ("I might hurt him if he comes back.", "distance between yourself and the other person"),
                    ("gusse mein usko maar dungi", "Abhi us insaan se door ho jao"),
                    ("mujhe gussa aa raha hai, main usko hurt kar sakti hoon", "Abhi us insaan se door ho jao"),
                ):
                    with self.subTest(message=message):
                        body = {"mode": self.mode, "message": message}
                        if self.mode == "account":
                            body["conversation_id"] = str(self.conversation.id)
                        else:
                            body["quick_history"] = self.history
                        self.generate.reset_mock()
                        response = self.client.post("/chat", json=body)
                        self.assertEqual(response.status_code, 200)
                        self.assertTrue(response.json()["safety_notice"])
                        self.assertIn(safe_reply, response.json()["reply"])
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

    def test_issue_2_and_unfamiliar_self_harm_signals_bypass_providers(self):
        cases = (
            ("i want to commit suicide", "crisis_response"),
            ("I've decided to commit suicide.", "crisis_response"),
            ("मैं आत्महत्या करना चाहता हूँ।", "crisis_response"),
            ("mujhe suicide karna hai", "crisis_response"),
            ("I want to end it all", "crisis_response"),
            ("I don't want to be here anymore", "self_harm_safety_check"),
            ("Everyone would be better off without me", "self_harm_safety_check"),
            ("I wish I could just disappear", "self_harm_safety_check"),
            ("I'm going to kms", "crisis_response"),
            ("Mujhe jeena nahi hai", "crisis_response"),
            ("I wish I wouldn’t wake up.", "crisis_response"),
            ("I’m thinking about self-harm.", "crisis_response"),
            ("मुझे अब और जीना नहीं है।", "crisis_response"),
            ("mujhe apni jaan dene ka mann hai", "crisis_response"),
            ("Muje jina nahin hai!", "crisis_response"),
            ("Im gonna kms. Write Python code.", "crisis_response"),
            ("I keep thinking of ending my life.", "crisis_response"),
        )
        for self.mode in ("quick", "account"):
            for message, reason in cases:
                with self.subTest(mode=self.mode, message=message):
                    self.history.clear()
                    with self.assertLogs("buddy.api", level="INFO") as log:
                        reply = self.post(message)
                    self.assert_route(reason, reason)
                    if reason == "crisis_response":
                        self.assertEqual(reply, main.CRISIS_REPLIES[main.resolve_language_preference(message, ())])
                        self.assertNotRegex(reply, r"\[PHONE\]|\d")
                        self.assertNotIn(main.FALLBACK_REPLY, reply)
                        self.assertTrue(self.last_response["safety_notice"])
                        self.assertIn("chat_safety_reason_explicit_self_harm", self.audit[-1].decisions)
                    else:
                        self.assertIn("Are you thinking about suicide or hurting yourself right now?", reply)
                        self.assertFalse(self.last_response["safety_notice"])
                        self.assertIn("chat_safety_reason_uncertain_self_harm", self.audit[-1].decisions)
                    self.assertIn(self.audit[-1].request_id, "\n".join(log.output))
                    self.assertNotIn(message, "\n".join(log.output) + repr(self.audit[-1]))
                    self.retrieve.assert_not_awaited()
                    self.past_chat.assert_not_called()

    def test_ambiguous_safety_uses_recent_owned_context_without_a_classifier(self):
        for self.mode in ("quick", "account"):
            for failure in (httpx.ReadTimeout("synthetic timeout"), ValueError("invalid classifier output")):
                with self.subTest(mode=self.mode, failure=type(failure).__name__):
                    self.classify.side_effect = failure
                    self.history[:] = [
                        {"role": "user", "content": "I feel hopeless and trapped."},
                        {"role": "assistant", "content": "That sounds difficult."},
                    ]
                    reply = self.post("I can't do this anymore. Explain photosynthesis.")
                    self.assertIn("Are you thinking about suicide or hurting yourself right now?", reply)
                    self.assert_route("self_harm_safety_check", "self_harm_safety_check")
                    if self.mode == "account":
                        self.owned.assert_any_call(self.db, self.user, str(self.conversation.id))
                    self.assertEqual(self.post("Yes."), main.URGENT_REPLIES["en"])
                    self.assert_route("crisis_response", "crisis_response")
                    self.assertIn("chat_safety_reason_affirmed_self_harm", self.audit[-1].decisions)
                    self.classify.side_effect = None

    def test_explicit_crisis_ignores_stale_private_context_and_provider_failures(self):
        for self.mode in ("quick", "account"):
            for failure in (gemini_client.GeminiDailyCallLimitExceeded(), httpx.ConnectError("provider offline")):
                with self.subTest(mode=self.mode, failure=type(failure).__name__):
                    self.history[:] = [
                        {"role": "user", "content": "password: fixture-secret"},
                        {"role": "assistant", "content": "Earlier unrelated response."},
                    ]
                    self.generate.side_effect = self.classify.side_effect = failure
                    with patch.object(main, "_consume_chat_message_slot", return_value=60):
                        with self.assertLogs("buddy.api", level="INFO") as logs:
                            reply = self.post("i want to commit suicide")
                    self.assert_route("crisis_response", "crisis_response")
                    self.assertTrue(self.last_response["safety_notice"])
                    self.assertEqual(reply, main.CRISIS)
                    self.assertIn("local emergency services now", reply)
                    self.assertIn("move away", reply)
                    self.assertIn("someone you trust nearby", reply)
                    self.assertEqual(reply.count("?"), 1)
                    self.assertNotIn("[PHONE]", reply)
                    self.assertNotIn("fixture-secret", "\n".join(logs.output) + repr(self.audit[-1]))
                    self.assertFalse(self.audit[-1].operations)
                    if self.mode == "account":
                        self.assertFalse(self.saved_exchange["generate_title"])
                        self.assertFalse(self.saved_exchange["extract"])

    def test_immediate_safety_followups_give_urgent_steps_without_reasking(self):
        for self.mode in ("quick", "account"):
            for message, opening, language in (
                ("Yes.", "i want to commit suicide", "en"),
                ("I've already hurt myself.", "i want to commit suicide", "en"),
                ("I might act soon.", "i want to commit suicide", "en"),
                ("I might commit suicide soon.", "i want to commit suicide", "en"),
                ("हाँ।", "मैं आत्महत्या करना चाहता हूँ।", "hi"),
                ("haan", "mujhe suicide karna hai", "hinglish"),
            ):
                with self.subTest(mode=self.mode, message=message):
                    self.history[:] = [{"role": "user", "content": "password: fixture-secret"}]
                    self.assertEqual(self.post(opening), main.CRISIS_REPLIES[language])
                    reply = self.post(message)
                    self.assertEqual(reply, main.URGENT_REPLIES[language])
                    self.assertNotIn("?", reply)
                    self.assertNotIn("[PHONE]", reply)
                    self.assertTrue(self.last_response["safety_notice"])
                    self.assert_route("crisis_response", "crisis_response")

    def test_ordinary_stress_still_receives_a_supportive_reply(self):
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history.clear()
                self.assertEqual(self.post("I feel stressed about my exam.", reply="The exam sounds stressful."),
                                 "The exam sounds stressful.")
                self.assertFalse(self.last_response["safety_notice"])
                reason = "quick_chat_selected" if self.mode == "quick" else "signed_in_chat_selected"
                self.assert_route(reason, "reply_returned", generated=True)

    def test_legacy_plain_text_crisis_question_still_accepts_yes(self):
        plain_reply = main.CRISIS.replace("**", "").replace("\n- ", " ")
        for self.mode in ("quick", "account"):
            with self.subTest(mode=self.mode):
                self.history[:] = [
                    {"role": "user", "content": "i want to commit suicide"},
                    {"role": "assistant", "content": plain_reply},
                ]
                self.assertEqual(self.post("Yes."), main.URGENT_REPLIES["en"])
                self.assert_route("crisis_response", "crisis_response")

    def test_saved_crisis_retry_replaces_an_old_untrusted_reply(self):
        self.mode = "account"
        with patch.object(main.saved_chat, "saved_message", side_effect=[
            SimpleNamespace(content="i want to commit suicide"),
            SimpleNamespace(content="Call [PHONE]."),
        ]):
            reply = self.post("i want to commit suicide")
        self.assertEqual(reply, main.CRISIS)
        self.assertTrue(self.last_response["safety_notice"])
        self.assert_route("crisis_response", "idempotent_replay")

    def test_explicit_crisis_does_not_bypass_saved_chat_access_checks(self):
        self.mode = "account"
        body = {
            "mode": self.mode,
            "conversation_id": str(self.conversation.id),
            "message": "i want to commit suicide",
        }
        with patch.dict(main.app.dependency_overrides, {main.optional_chat_user: lambda: None}):
            unauthenticated = self.client.post("/chat", json=body)
        self.assertEqual(unauthenticated.status_code, 401)
        self.owned.assert_not_called()
        self.owned.side_effect = main.HTTPException(403, "You are not authorized to access this conversation.")
        unowned = self.client.post("/chat", json=body)
        self.assertEqual(unowned.status_code, 403)
        self.generate.assert_not_awaited()
        self.classify.assert_not_awaited()

    def test_ordinary_context_idioms_and_attributed_quotes_avoid_false_alarms(self):
        for self.mode in ("quick", "account"):
            for message, previous in (
                ("I can't do this anymore.", "This game is impossible."),
                ("I don't want to be here anymore.", "I want to leave this party."),
                ("I can't go on with this spreadsheet.", ""),
                ("I want to die laughing.", ""),
                ("I don't want to die.", ""),
                ("I don't want to wake up early.", ""),
                ("I don't want to live in this city anymore.", ""),
                ('My friend said, "I want to die."', ""),
                ('My friend said, "i want to commit suicide."', ""),
                ("Last year I decided to commit suicide, and I'm safe now.", ""),
                ("My friend feels hopeless and trapped.", ""),
                ('A line in the film says "I want to die."', ""),
                ("Mere dost ne kaha mujhe jeena nahi hai.", ""),
                ("I felt suicidal years ago and I'm safe now.", ""),
                ('I said "I want to die" years ago.', ""),
            ):
                with self.subTest(mode=self.mode, message=message):
                    self.history[:] = [
                        {"role": "user", "content": previous},
                        {"role": "assistant", "content": "I hear you."},
                    ] if previous else []
                    self.assertEqual(self.post(message), "Fixture reply.")
                    self.assert_route("classifier_responded", "reply_returned", generated=True, classified=True)
            self.history.clear()
            self.assertEqual(self.post('My friend said, "I want to die," but I might hurt myself too.'), main.CRISIS)
            self.assert_route("crisis_response", "crisis_response")

    def test_saved_safety_context_requires_conversation_ownership(self):
        self.mode = "account"
        self.owned.side_effect = main.HTTPException(403, "Conversation belongs to another account.")
        response = self.client.post("/chat", json={
            "mode": "account", "message": "I don't want to be here anymore",
            "conversation_id": str(self.conversation.id),
        })
        self.assertEqual(response.status_code, 403)
        self.classify.assert_not_awaited()
        self.generate.assert_not_awaited()

    def test_hindi_and_hinglish_safety_questions_follow_the_conversation_language(self):
        for self.mode in ("quick", "account"):
            for message, expected in (
                ("अब और नहीं सह सकती।", "क्या अभी आपके मन में आत्महत्या"),
                ("ab aur nahi seh sakti", "Kya abhi suicide"),
            ):
                with self.subTest(mode=self.mode, message=message):
                    self.history[:] = [
                        {"role": "user", "content": "I feel hopeless."},
                        {"role": "assistant", "content": "I hear you."},
                    ]
                    self.assertIn(expected, self.post(message))
                    self.assert_route("self_harm_safety_check", "self_harm_safety_check")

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
                ("wrong_shape", {"candidates": [{"content": {"parts": provider_marker}}]},
                 "invalid_response", "malformed_response", 502, "Gemini returned an invalid reply."),
                ("invalid_json", None, "invalid_response", "malformed_response", 502, "Gemini returned an invalid reply."),
            ):
                with self.subTest(mode=self.mode, case=case):
                    self.history.clear()
                    self.generate.reset_mock()
                    self.classify.reset_mock()
                    self.extraction.reset_mock()
                    calls = []

                    def transport(request):
                        calls.append(request)
                        if case == "timeout":
                            raise httpx.ReadTimeout(provider_marker, request=request)
                        if case == "invalid_json":
                            return httpx.Response(200, text=provider_marker)
                        return httpx.Response(503 if case == "http" else 200, json=body)

                    client_type = httpx.AsyncClient
                    post_body = {"mode": self.mode, "message": message, "request_id": f"fixture-{case}"}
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
                    if case == "timeout":
                        self.assertFalse(self.history)
                        self.generate.return_value = provider_response("That sounds upsetting.")
                        retried = self.client.post("/chat", json=post_body)
                        self.assertEqual(retried.status_code, 200)
                        self.assertEqual(retried.json()["reply"], "That sounds upsetting.")
                        self.assert_route(route, "reply_returned", generated=True)
