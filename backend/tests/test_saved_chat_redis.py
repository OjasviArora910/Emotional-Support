"""Opt-in integration tests against disposable PostgreSQL and Redis databases."""
import asyncio
import os
import statistics
import subprocess
import sys
import time
import unittest
import uuid
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError, TimeoutError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import main
from app.auth.firebase_auth import verified_firebase_claims
from app.db.models import DeletionJob, DeletionTombstone, Message, SavedChatPurge, User
from app.db.session import make_engine
from app.services import saved_chat_cache as cache, saved_chat_worker as worker
from app.services.deletion import process_deletion_job, start_deletion, subject_hash


@unittest.skipUnless(os.getenv("BUDDY_SAVED_CHAT_TESTS") == "1", "requires disposable Redis and PostgreSQL")
class SavedChatRedisTests(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine()
        with self.engine.connect() as db:
            db.execute(text("SELECT conversation_id FROM saved_chat_purges LIMIT 1"))
        self.redis = cache.client()
        self.assertTrue(self.redis.ping())
        self.assertIsNone(cache.queued_member(self.redis), "use a dedicated Redis database")

        self.uid = "saved-chat-test-" + uuid.uuid4().hex
        self.claims = {"uid": self.uid, "email": None, "name": None, "email_verified": True}
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "SAVED_CHAT_REDIS_ENABLED": "true",
            "SAVED_CHAT_CONTEXT_TTL_SECONDS": "1800",
            "ACCOUNT_CHAT_MESSAGES_PER_MINUTE": "500",
            "PGVECTOR_ENABLED": "false",
        }))
        self.stack.enter_context(patch.object(main, "verify_token", side_effect=lambda _: self.claims))
        self.stack.enter_context(patch.dict(main.app.dependency_overrides, {
            verified_firebase_claims: lambda: self.claims,
        }))
        self.gemini = self.stack.enter_context(patch.object(
            main, "_gemini", new=AsyncMock(return_value="Let's take it one step at a time."),
        ))
        self.stack.enter_context(patch.object(
            main, "_generate_conversation_title", new=AsyncMock(return_value="Exam stress"),
        ))
        self.client = self.stack.enter_context(TestClient(main.app))
        self.headers = {"Authorization": "Bearer saved-chat-test"}
        self.scopes = []
        self.uids = [self.uid]
        self.addCleanup(self.cleanup_subjects)
        self.create()

    def create(self, title="Exam chat"):
        created = self.client.post("/conversations", json={"title": title})
        self.assertEqual(created.status_code, 200, created.text)
        self.cid = created.json()["id"]
        self.owner = created.json()["user_id"]
        self.scopes.append((self.owner, self.cid))
        self.context_key, self.pending_key = cache._keys(cache._scope(self.owner, self.cid))

    def cleanup_subjects(self):
        with Session(self.engine) as db:
            for owner, cid in self.scopes:
                cache.purge(self.redis, owner, cid)
                db.execute(delete(SavedChatPurge).where(SavedChatPurge.conversation_id == uuid.UUID(cid)))
            for uid in self.uids:
                db.execute(delete(User).where(User.firebase_uid == uid))
                db.execute(delete(DeletionJob).where(DeletionJob.subject_hash == subject_hash(uid)))
                db.execute(delete(DeletionTombstone).where(DeletionTombstone.subject_hash == subject_hash(uid)))
            db.commit()

    def send(self, rid="saved-request-1", message="I feel anxious about my exam."):
        return self.client.post("/chat", headers=self.headers, json={
            "mode": "account", "conversation_id": self.cid, "message": message, "request_id": rid,
        })

    def sent(self, *args):
        reply = self.send(*args)
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()

    def history(self, **params):
        response = self.client.get(f"/conversations/{self.cid}/messages", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def committed(self):
        with Session(self.engine) as db:
            return cache.recent(db, uuid.UUID(self.cid), limit=200)

    def work(self):
        return asyncio.run(worker.persist_one(self.redis, self.engine))

    def test_warm_cache_and_miss_rebuild_from_postgres_and_pending(self):
        self.sent()
        with patch.object(cache, "recent", wraps=cache.recent) as recent:
            self.sent("saved-request-2")
            recent.assert_not_called()
        self.assertTrue(self.work())
        self.redis.delete(self.context_key)
        self.sent("saved-request-3")
        turns = self.gemini.await_args.args[0]
        self.assertEqual([turn["role"] for turn in turns],
                         ["user", "assistant", "user", "assistant", "user"])

    def test_refresh_before_commit_and_paginate_across_commit(self):
        initial = datetime.fromisoformat(self.client.get("/conversations").json()[0]["updated_at"])
        self.sent()
        self.sent("saved-request-2")
        self.assertEqual(self.committed(), [])
        updated = datetime.fromisoformat(self.client.get("/conversations").json()[0]["updated_at"])
        self.assertGreater(updated, initial)
        current = self.history()
        latest_page = self.history(limit=2)
        self.assertEqual(latest_page, current[2:])
        self.assertTrue(self.work())
        self.assertEqual(self.history(before=latest_page[0]["created_at"], limit=2), current[:2])
        self.assertTrue(self.work())
        self.assertEqual(self.history(), current)
        self.assertEqual(self.client.get("/conversations").json()[0]["title"], "Exam chat")

    def test_worker_restart_after_commit_before_ack(self):
        self.sent()
        with patch.object(cache, "acknowledge", side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                self.work()
        self.assertEqual(len(self.committed()), 2)
        self.assertEqual(len(self.history()), 2)
        self.sent()
        self.assertEqual(self.gemini.await_count, 1)
        self.assertTrue(self.work())
        self.assertFalse(self.work())
        self.assertEqual(len(self.committed()), 2)

    def test_worker_command_drains_the_queue_without_another_chat_request(self):
        self.sent()
        with subprocess.Popen(
            [sys.executable, "-m", "app.services.saved_chat_worker"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as process:
            try:
                deadline = time.monotonic() + 8
                while cache.queued_member(self.redis) is not None and time.monotonic() < deadline:
                    self.assertIsNone(process.poll(), "Saved Chat worker exited prematurely")
                    time.sleep(0.05)
                self.assertIsNone(cache.queued_member(self.redis))
                self.assertEqual(len(self.committed()), 2)
            finally:
                process.terminate()

    def test_redis_outage_uses_postgres(self):
        with patch.dict(os.environ, {"REDIS_URL": "redis://127.0.0.1:1/0"}):
            self.sent()
            self.assertEqual(len(self.history()), 2)
        self.sent()
        self.assertEqual(self.gemini.await_count, 1)
        self.assertEqual(len(self.committed()), 2)
        self.assertFalse(self.work())

    def test_uncertain_enqueue_recovers_original_acceptance(self):
        enqueue = cache.enqueue

        def lost_reply(*args, **kwargs):
            enqueue(*args, **kwargs)
            raise TimeoutError

        with patch.object(cache, "enqueue", side_effect=lost_reply),              patch.object(cache, "resolve_enqueue", side_effect=ConnectionError):
            response = self.send()
            self.assertEqual(response.status_code, 503)
            self.assertIn("same request ID", response.json()["detail"])
        self.sent()
        self.assertEqual(self.gemini.await_count, 1)
        self.assertEqual(len(self.history()), 2)
        self.assertTrue(self.work())
        self.assertEqual(len(self.committed()), 2)

    def test_both_stores_unavailable_returns_save_error(self):
        with patch.object(cache, "client", side_effect=ConnectionError),              patch.object(cache, "persist_exchange", side_effect=OperationalError(None, None, Exception())):
            self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.committed(), [])

    def test_pending_survives_context_expiry(self):
        with patch.dict(os.environ, {"SAVED_CHAT_CONTEXT_TTL_SECONDS": "1"}):
            self.sent()
            self.assertGreater(self.redis.pttl(self.context_key), 0)
            deadline = time.monotonic() + 3
            while self.redis.exists(self.context_key) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(self.redis.exists(self.context_key))
            self.assertEqual(self.redis.ttl(self.pending_key), -1)
            self.assertEqual(len(self.history()), 2)
            self.assertTrue(self.work())
            self.assertEqual(len(self.committed()), 2)

    def test_other_account_never_touches_redis(self):
        self.sent()
        self.claims["uid"] = self.uid + "-other"
        self.uids.append(self.claims["uid"])
        with patch.object(cache, "client", wraps=cache.client) as connect:
            self.assertEqual(self.send("intruder").status_code, 403)
            self.assertEqual(self.client.get(f"/conversations/{self.cid}/messages").status_code, 403)
            connect.assert_not_called()

    def test_conversation_deletion_with_pending_exchange(self):
        self.sent()
        member = cache.queued_member(self.redis)
        with patch.object(cache, "client", side_effect=ConnectionError):
            response = self.client.delete(f"/conversations/{self.cid}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(cache.queued_member(self.redis), member)
        self.assertTrue(worker.purge_one(self.redis, self.engine))
        self.assertFalse(self.redis.exists(self.context_key, self.pending_key))
        with patch.object(cache, "queued_member", return_value=member):
            self.assertTrue(self.work())
        self.assertFalse(self.work())
        self.assertEqual(self.committed(), [])
        self.assertEqual(self.send("saved-request-2").status_code, 404)

    def test_account_deletion_with_pending_exchange(self):
        self.sent()
        with Session(self.engine) as db:
            job, _ = start_deletion(db, db.get(User, uuid.UUID(self.owner)), "test-delete-account")
            job_id = job.id
        process_deletion_job(job_id, firebase_delete=lambda _: None, engine=self.engine)
        self.assertFalse(self.redis.exists(self.context_key, self.pending_key))
        self.assertFalse(self.work())
        self.assertEqual(self.committed(), [])
        self.assertEqual(self.send().status_code, 410)

    def test_flag_off_saves_synchronously_and_sets_title(self):
        with patch.dict(os.environ, {"SAVED_CHAT_REDIS_ENABLED": "false"}):
            self.create(main.DEFAULT_CONVERSATION_TITLE)
            with patch.object(cache, "client", wraps=cache.client) as connect:
                self.sent()
                connect.assert_not_called()
        self.assertEqual(len(self.committed()), 2)
        self.assertEqual(self.client.get("/conversations").json()[0]["title"], "Exam stress")
        self.assertFalse(self.work())

    def test_queued_title_is_generated_after_commit(self):
        self.create(main.DEFAULT_CONVERSATION_TITLE)
        self.assertEqual(self.sent()["conversation"]["title"], main.DEFAULT_CONVERSATION_TITLE)
        self.assertTrue(self.work())
        self.assertEqual(self.client.get("/conversations").json()[0]["title"], "Exam stress")

    def test_worker_extracts_only_after_commit_and_with_consent(self):
        self.assertEqual(self.client.put("/memory-settings", json={"automatic_enabled": True}).status_code, 200)

        async def extract(db, user, **kwargs):
            self.assertEqual(len(self.committed()), 2)
            return [], set(), {"saved": 0}

        with patch.object(main, "process_one_pending_extraction", side_effect=extract) as extraction:
            self.sent()
            extraction.assert_not_awaited()
            self.assertTrue(self.work())
            extraction.assert_awaited_once()
            self.sent("saved-request-2")
            self.assertEqual(self.client.put("/memory-settings", json={"automatic_enabled": False}).status_code, 200)
            self.assertTrue(self.work())
            self.assertEqual(extraction.await_count, 1)

    @unittest.skipUnless(os.getenv("BUDDY_SAVED_CHAT_BENCHMARK") == "1", "optional timing run")
    def test_mocked_latency(self):
        for label, flag, cold in (
            ("postgres_sync", "false", False),
            ("redis_warm", "true", False),
            ("redis_miss", "true", True),
        ):
            self.create()
            samples = {"context": [], "accept": [], "total": [], "worker_commit": []}

            def timed(stat, function):
                def call(*args, **kwargs):
                    start = time.perf_counter()
                    ret = function(*args, **kwargs)
                    samples[stat].append((time.perf_counter() - start) * 1000)
                    return ret
                return call

            with patch.dict(os.environ, {"SAVED_CHAT_REDIS_ENABLED": flag}),                  patch.object(main, "_saved_chat_history", side_effect=timed("context", main._saved_chat_history)),                  patch.object(cache, "enqueue", side_effect=timed("accept", cache.enqueue)),                  patch.object(cache, "persist_exchange", side_effect=timed("accept", cache.persist_exchange)):
                for index in range(12):
                    self.sent(f"seed-{index}")
                for points in samples.values():
                    points.clear()
                for index in range(30):
                    if cold:
                        self.redis.delete(self.context_key)
                    started = time.perf_counter()
                    self.sent(f"sample-{index}")
                    samples["total"].append((time.perf_counter() - started) * 1000)
            with patch.object(cache, "persist_exchange", side_effect=timed("worker_commit", cache.persist_exchange)):
                while self.work():
                    pass
            print("MOCKED", label, {
                name: round(statistics.median(values), 3) for name, values in samples.items() if values
            })
