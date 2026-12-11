"""PostgreSQL regression tests: chat must never leave or wait on a lock in a way that freezes the server."""
import asyncio
import os
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from app import main
from app.auth import firebase_auth
from app.db.models import User
from app.db.session import make_engine
from app.services.chat_router import ClassifierResult


class ChatLockingTests(unittest.TestCase):
    def setUp(self):
        try:
            self.engine = make_engine()
            with self.engine.connect() as connection:
                ready = connection.execute(text("SELECT to_regclass('public.deletion_tombstones') IS NOT NULL")).scalar()
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable ({type(exc).__name__})")
        if not ready:
            self.skipTest("PostgreSQL schema is not migrated.")
        self.uid = "locking-" + uuid.uuid4().hex
        claims = {"uid": self.uid, "email_verified": True}
        for target in (main, firebase_auth):
            self.enterContext(patch.object(target, "verify_token", return_value=claims))
        self.enterContext(patch.dict(os.environ, {"PGVECTOR_ENABLED": "false", "SAVED_CHAT_REDIS_ENABLED": "false"}))
        self.enterContext(patch.object(main, "_generate_conversation_title", new=AsyncMock(return_value="A chat")))
        main._rate_buckets.clear()
        self.addCleanup(self._delete_user)

    def _delete_user(self):
        with Session(self.engine) as db:
            db.execute(delete(User).where(User.firebase_uid == self.uid))
            db.commit()

    def _send(self, *messages, concurrently):
        async def run():
            transport = httpx.ASGITransport(app=main.app)
            headers = {"Authorization": "Bearer locking-test"}
            async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
                conversation = (await client.post("/conversations", json={"title": "Locking"})).json()["id"]
                calls = [
                    client.post("/chat", json={"mode": "account", "conversation_id": conversation, "message": message})
                    for message in messages
                ]
                if concurrently:
                    return await asyncio.gather(*calls)
                return [await call for call in calls]
        return asyncio.run(asyncio.wait_for(run(), timeout=30))

    def test_two_messages_at_once_are_both_answered(self):
        async def slow_reply(*_args, **_kwargs):
            await asyncio.sleep(1)
            return "A short reply."

        classified = AsyncMock(return_value=ClassifierResult(intent="conversation", confidence=0.99))
        with patch.object(main, "_gemini", new=slow_reply), \
             patch.object(main, "classify_ambiguous_request", new=classified):
            responses = self._send("My day was long.", "And my week too.", concurrently=True)
        self.assertEqual([response.status_code for response in responses], [200, 200])

    def test_fixed_reply_releases_the_user_lock(self):
        with patch.object(main, "classify_ambiguous_request", new=AsyncMock(side_effect=ValueError("unusable output"))):
            responses = self._send("Please be concise", "Please be concise", concurrently=False)
        self.assertEqual([response.status_code for response in responses], [200, 200])
        with self.engine.connect() as connection:
            connection.execute(text("SELECT id FROM users WHERE firebase_uid = :uid FOR UPDATE NOWAIT"), {"uid": self.uid})


if __name__ == "__main__":
    unittest.main()
