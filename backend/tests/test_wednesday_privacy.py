import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app import main
from app.auth.firebase_auth import verified_firebase_claims, verified_firebase_uid
from app.db.base import Base
from app.db.models import (
    AuditOperation,
    AuditRequest,
    AuditSource,
    Conversation,
    DeletionJob,
    DeletionTombstone,
    Memory,
    MemoryConsent,
    MemoryEvent,
    Message,
    User,
    UserPreference,
)
from app.db.session import make_engine
from app.services import audit as audit_service
from app.services import deletion as deletion_service
from app.services import memory as memory_service
from app.services import retention as retention_service
from app.services.retention import cleanup_expired_records
from app.services.pii import sanitize_audit_summary, sanitize_text


class PiiPolicyTests(unittest.TestCase):
    def test_masks_email_and_phone_in_english_hindi_and_hinglish(self):
        examples = (
            ("Email me at synthetic.person@example.test and call +1 415 555 0136.", "[EMAIL]", "[PHONE]"),
            ("मेरा ईमेल test@example.in है और फोन ९८७६५४३२१० है।", "[EMAIL]", "[PHONE]"),
            ("Mera number +91 98765 43210 hai, email buddy.test@example.com.", "[EMAIL]", "[PHONE]"),
        )
        for text_value, email_marker, phone_marker in examples:
            with self.subTest(text=text_value):
                result = sanitize_text(text_value)
                self.assertFalse(result.blocked)
                self.assertIn(email_marker, result.value)
                self.assertIn(phone_marker, result.value)
                self.assertNotRegex(result.value, r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")

    def test_preserves_non_pii_indic_digits_and_masks_email_phone_overlap_once(self):
        self.assertEqual(sanitize_text("मैंने १२ पौधे लगाए").value, "मैंने १२ पौधे लगाए")
        result = sanitize_text("Use user@1234567890123.example for updates.")
        self.assertIn("[EMAIL]", result.value)
        self.assertNotIn("[PHONE]", result.value)

    def test_blocks_selected_identifiers_credentials_and_audit_names(self):
        high_risk_values = (
            "Aadhaar: 2345 6789 0123",
            "SSN 123-45-6789",
            "PAN ABCDE1234F",
            "Card 4111 1111 1111 1111",
            "password is synthetic-secret",
            "-----BEGIN PRIVATE KEY-----",
        )
        for value in high_risk_values:
            with self.subTest(value=value):
                self.assertTrue(sanitize_text(value).blocked)
        summary = sanitize_audit_summary("GET /profile Asha Rao", ("Asha Rao",))
        self.assertNotIn("Asha Rao", summary)
        self.assertIn("[PERSON]", summary)
        self.assertEqual(sanitize_audit_summary("Name is Asha"), "name: [PERSON]")


def _migration_module():
    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0007_privacy_audit_deletion.py"
    spec = importlib.util.spec_from_file_location("privacy_deletion_migration", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load the privacy migration module.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IsolatedPostgreSQLPrivacyTests(unittest.TestCase):
    """Run the migration and destructive cases in a throwaway schema only."""

    def setUp(self):
        try:
            self.base_engine = make_engine()
            with self.base_engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable ({type(exc).__name__})")

        self.schema = "buddy_wed_test_" + uuid.uuid4().hex
        try:
            with self.base_engine.begin() as connection:
                connection.exec_driver_sql(f'CREATE SCHEMA "{self.schema}"')
        except Exception as exc:
            self.skipTest(f"Could not create an isolated PostgreSQL schema ({type(exc).__name__})")

        self.engine = create_engine(
            self.base_engine.url,
            pool_pre_ping=True,
            execution_options={"schema_translate_map": {None: self.schema}},
            connect_args={
                "connect_timeout": 5,
                "options": f"-csearch_path={self.schema},public",
            },
        )
        try:
            with self.engine.begin() as connection:
                connection.exec_driver_sql("""
                    CREATE TABLE users (
                        id uuid PRIMARY KEY,
                        firebase_uid varchar(128) NOT NULL UNIQUE,
                        display_name varchar(200),
                        email varchar(320),
                        created_at timestamptz NOT NULL DEFAULT now(),
                        updated_at timestamptz NOT NULL DEFAULT now()
                    )
                """)
                migration = _migration_module()
                with Operations.context(MigrationContext.configure(connection)):
                    migration.upgrade()
                tables = [table for table in Base.metadata.sorted_tables if table.name != "memory_embeddings"]
                Base.metadata.create_all(bind=connection, tables=tables)
        except Exception:
            self.engine.dispose()
            with self.base_engine.begin() as connection:
                connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
            raise

    def tearDown(self):
        if hasattr(self, "engine"):
            self.engine.dispose()
        if hasattr(self, "schema"):
            with self.base_engine.begin() as connection:
                connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')

    def _seed_account(self, uid: str, display_name: str):
        with Session(self.engine) as db:
            user = User(firebase_uid=uid, display_name=display_name, email=f"{uid}@example.test")
            db.add(user)
            db.flush()
            db.add(UserPreference(user_id=user.id, memory_enabled=True))
            conversation = Conversation(user_id=user.id, title="Synthetic conversation")
            db.add(conversation)
            db.flush()
            message = Message(conversation_id=conversation.id, role="user", content="Synthetic test message")
            memory = Memory(
                user_id=user.id,
                content="Synthetic test preference",
                category="preferences",
                sensitivity="non_sensitive",
                source_conversation_id=conversation.id,
                source_reason="Synthetic test",
            )
            db.add_all((message, memory))
            db.flush()
            db.add(MemoryConsent(user_id=user.id, consent_scope="automatic", consent_version="test"))
            db.add(MemoryEvent(
                user_id=user.id,
                memory_id=memory.id,
                event_type="created",
                event_metadata={"source": "synthetic_test"},
            ))
            request = AuditRequest(
                request_id="synthetic-" + uuid.uuid4().hex,
                actor_user_id=user.id,
                anonymous=False,
                method="GET",
                route="/synthetic",
                summary="Synthetic audit record",
                status_code=200,
                latency_ms=1,
                decisions=[],
            )
            db.add(request)
            db.flush()
            db.add(AuditSource(
                audit_request_id=request.id,
                source_type="message",
                source_id=str(message.id),
            ))
            db.add(AuditOperation(
                audit_request_id=request.id,
                provider="gemini",
                operation="generateContent",
                model="unlisted-model",
                outcome="success",
                usage_metadata={},
                estimate_partial=True,
                pricing_as_of=audit_service.PRICING_AS_OF,
                latency_ms=1,
            ))
            db.commit()
            return {
                "user_id": user.id,
                "conversation_id": conversation.id,
                "message_id": message.id,
                "memory_id": memory.id,
                "audit_id": request.id,
            }

    def _override_db(self):
        def dependency():
            with Session(self.engine) as session:
                yield session
        return dependency

    def test_audit_attribution_actual_sources_and_missing_cost(self):
        owner = self._seed_account("synthetic-audit-" + uuid.uuid4().hex, "Asha Rao")
        context, token = audit_service.begin_request("synthetic-audit-request", "POST")
        try:
            audit_service.set_actor(owner["user_id"])
            audit_service.add_source("message", owner["message_id"])
            audit_service.add_decision("pii_masked")
            audit_service.record_gemini_operation(
                "generateContent", "unlisted-model", "success", 200, None, 12,
            )
            self.assertTrue(audit_service.persist_request(context, self.engine))
        finally:
            audit_service.end_request(token)

        with Session(self.engine) as db:
            saved = db.scalar(select(AuditRequest).where(AuditRequest.request_id == "synthetic-audit-request"))
            self.assertEqual(saved.actor_user_id, owner["user_id"])
            self.assertFalse(saved.anonymous)
            self.assertEqual(saved.decisions, ["pii_masked"])
            source = db.scalar(select(AuditSource).where(AuditSource.audit_request_id == saved.id))
            self.assertEqual(source.source_id, str(owner["message_id"]))
            operation = db.scalar(select(AuditOperation).where(AuditOperation.audit_request_id == saved.id))
            self.assertIsNone(operation.cost_estimate_usd)
            self.assertTrue(operation.estimate_partial)
            self.assertEqual(operation.usage_metadata, {})

        anonymous, anonymous_token = audit_service.begin_request("synthetic-anonymous-request", "GET")
        try:
            audit_service.record_gemini_operation(
                "embedContent", "unknown-embedding-model", "provider_error", None, {}, 5,
            )
            self.assertTrue(audit_service.persist_request(anonymous, self.engine))
        finally:
            audit_service.end_request(anonymous_token)
        with Session(self.engine) as db:
            saved = db.scalar(select(AuditRequest).where(AuditRequest.request_id == "synthetic-anonymous-request"))
            self.assertTrue(saved.anonymous)
            operation = db.scalar(select(AuditOperation).where(AuditOperation.audit_request_id == saved.id))
            self.assertIsNone(operation.cost_estimate_usd)
            self.assertTrue(operation.estimate_partial)

    def test_extraction_matches_sanitized_evidence_and_never_saves_contact_details(self):
        owner = self._seed_account("synthetic-pii-" + uuid.uuid4().hex, "Synthetic User")
        with Session(self.engine) as db:
            user = db.get(User, owner["user_id"])
            conversation = db.get(Conversation, owner["conversation_id"])
            message_text = "My email is synthetic.person@example.test and I prefer tea."
            db_message = Message(
                conversation_id=conversation.id,
                role="user",
                content=sanitize_text(message_text).value,
            )
            db.add(db_message)
            db.commit()
            source = [{
                "role": "user",
                "content": message_text,
            }]
            generated = {
                "memories": [{
                    "content": "I prefer tea.",
                    "category": "preferences",
                    "sensitive": False,
                    "confidence": 0.95,
                    "evidence": "I prefer tea.",
                }],
                "resolutions": [],
            }

            class Response:
                def json(self):
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps(generated)}]}}]}

            outcomes = {"saved": 0, "duplicate": 0, "rejected": 0, "suggested": 0, "resolved": 0,
                        "invalid_output": 0, "provider_failure": 0, "storage_failure": 0}
            with patch.dict(os.environ, {"GEMINI_MEMORY_API_KEY": "synthetic-key", "PGVECTOR_ENABLED": "false"}), \
                 patch.object(memory_service, "post_json", new=AsyncMock(return_value=Response())):
                asyncio.run(memory_service.extract_and_store(
                    db,
                    user,
                    conversation.id,
                    source,
                    [],
                    source_message_ids=[db_message.id],
                    outcome=outcomes,
                    commit=False,
                ))
            saved = db.scalar(select(Memory).where(
                Memory.user_id == user.id,
                Memory.content == "I prefer tea.",
            ))
            self.assertIsNotNone(saved)
            self.assertEqual(outcomes["saved"], 1)
            self.assertNotIn("synthetic.person@example.test", saved.content)
            db.rollback()

    def test_expiry_cleanup_is_runnable_and_retains_only_memory_fingerprints(self):
        owner = self._seed_account("synthetic-retention-" + uuid.uuid4().hex, "Synthetic User")
        now = datetime.now(timezone.utc)
        with Session(self.engine) as db:
            user = db.get(User, owner["user_id"])
            expired = Memory(
                user_id=user.id,
                content="Synthetic expired detail",
                category="open_threads",
                expires_at=now - timedelta(seconds=1),
            )
            old_audit = AuditRequest(
                request_id="synthetic-old-audit",
                actor_user_id=user.id,
                anonymous=False,
                method="GET",
                route="/synthetic",
                summary="Synthetic old audit",
                created_at=now - timedelta(days=91),
                decisions=[],
            )
            old_job = DeletionJob(
                receipt_hash=hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                subject_hash=hashlib.sha256(user.firebase_uid.encode()).hexdigest(),
                firebase_uid=None,
                request_id="synthetic-old-job",
                status="complete",
                postgres_status="complete",
                audit_status="purged",
                firebase_status="complete",
                browser_status="complete",
                backup_status="retained_until_expiry",
                gemini_status="not_applicable",
                created_at=now - timedelta(days=31),
                completed_at=now - timedelta(days=31),
            )
            db.add_all((expired, old_audit, old_job))
            db.commit()
            expired_id = expired.id
            old_audit_id = old_audit.id
            old_job_id = old_job.id
            counts = cleanup_expired_records(db, now)
            self.assertEqual(counts, {
                "memories_expired": 1,
                "audit_requests_deleted": 1,
                "receipts_deleted": 1,
            })
            self.assertIsNone(db.get(Memory, expired_id))
            self.assertIsNone(db.get(AuditRequest, old_audit_id))
            self.assertIsNone(db.get(DeletionJob, old_job_id))
            event = db.scalar(select(MemoryEvent).where(
                MemoryEvent.user_id == user.id,
                MemoryEvent.event_type == "expired",
                MemoryEvent.memory_id.is_(None),
            ))
            self.assertNotIn("Synthetic expired detail", str(event.event_metadata))
            self.assertEqual(event.event_metadata["content_fingerprint"], memory_service.content_fingerprint("Synthetic expired detail"))
        with patch.object(retention_service, "make_engine", return_value=self.engine), \
             patch.object(deletion_service, "make_engine", return_value=self.engine):
            self.assertEqual(retention_service.run_cleanup()["deletion_jobs_attempted"], 0)

    def test_confirmed_deletion_retries_firebase_and_isolates_other_account(self):
        target_uid = "synthetic-delete-" + uuid.uuid4().hex
        other_uid = "synthetic-keep-" + uuid.uuid4().hex
        target = self._seed_account(target_uid, "Synthetic Target")
        other = self._seed_account(other_uid, "Synthetic Other")
        claims = {
            "uid": target_uid,
            "email": target_uid + "@example.test",
            "name": "Synthetic Target",
            "email_verified": True,
            "auth_time": int(datetime.now(timezone.utc).timestamp()),
        }
        main.app.dependency_overrides[verified_firebase_claims] = lambda: claims
        main.app.dependency_overrides[verified_firebase_uid] = lambda: claims["uid"]
        main.app.dependency_overrides[main.get_db] = self._override_db()
        firebase_calls = []

        def fail_then_succeed(uid):
            firebase_calls.append(uid)
            if len(firebase_calls) == 1:
                raise RuntimeError("synthetic provider outage")

        try:
            with patch.object(main, "persist_request", side_effect=lambda context: audit_service.persist_request(context, self.engine)), \
                 patch.object(deletion_service, "make_engine", return_value=self.engine), \
                 patch.object(deletion_service, "delete_firebase_identity", side_effect=fail_then_succeed), \
                 TestClient(main.app) as client:
                receipt_value = secrets.token_urlsafe(32)
                stale_claims = dict(claims, auth_time=int(datetime.now(timezone.utc).timestamp()) - 600)
                claims.update(stale_claims)
                stale = client.post("/account/deletion", json={"confirmation": "DELETE", "receipt": receipt_value})
                self.assertEqual(stale.status_code, 401)
                claims.update({
                    "uid": target_uid,
                    "email": target_uid + "@example.test",
                    "name": "Synthetic Target",
                    "email_verified": True,
                    "auth_time": int(datetime.now(timezone.utc).timestamp()),
                })
                not_confirmed = client.post("/account/deletion", json={"confirmation": "delete", "receipt": receipt_value})
                self.assertEqual(not_confirmed.status_code, 422)
                started = client.post("/account/deletion", json={"confirmation": "DELETE", "receipt": receipt_value})
                self.assertEqual(started.status_code, 202)
                receipt = started.json()["receipt"]
                self.assertEqual(receipt, receipt_value)
                self.assertNotIn(target_uid, receipt)
                self.assertEqual(started.json()["stores"]["postgres"], "pending")
                self.assertEqual(client.get("/auth/me").status_code, 410)
                self.assertEqual(client.post("/conversations", json={"title": "After deletion start"}).status_code, 410)

                cleared = client.post("/account/deletion/browser-cleared", json={"receipt": receipt})
                self.assertEqual(cleared.status_code, 200)
                self.assertEqual(cleared.json()["stores"]["browser"], "complete")

                first_retry = client.post("/account/deletion/retry", json={"receipt": receipt})
                self.assertEqual(first_retry.status_code, 202)
                self.assertEqual(first_retry.json()["stores"]["postgres"], "complete")
                self.assertEqual(first_retry.json()["stores"]["firebase"], "retry")
                self.assertEqual(first_retry.json()["firebase_attempts"], 1)

                second_retry = client.post("/account/deletion/retry", json={"receipt": receipt})
                self.assertEqual(second_retry.status_code, 200)
                self.assertEqual(second_retry.json()["status"], "complete")
                self.assertEqual(second_retry.json()["firebase_attempts"], 2)
                self.assertEqual(firebase_calls, [target_uid, target_uid])
                self.assertEqual(client.post("/account/deletion/status", json={"receipt": receipt}).json()["status"], "complete")

                with Session(self.engine) as db:
                    self.assertIsNone(db.get(User, target["user_id"]))
                    self.assertIsNone(db.get(UserPreference, target["user_id"]))
                    self.assertIsNone(db.get(Conversation, target["conversation_id"]))
                    self.assertIsNone(db.get(Message, target["message_id"]))
                    self.assertIsNone(db.get(Memory, target["memory_id"]))
                    self.assertIsNone(db.get(AuditRequest, target["audit_id"]))
                    self.assertEqual(db.scalar(select(func.count(MemoryConsent.user_id)).where(MemoryConsent.user_id == target["user_id"])), 0)
                    self.assertEqual(db.scalar(select(func.count(MemoryEvent.id)).where(MemoryEvent.user_id == target["user_id"])), 0)
                    self.assertEqual(db.scalar(select(func.count(AuditSource.id)).where(AuditSource.audit_request_id == target["audit_id"])), 0)
                    self.assertEqual(db.scalar(select(func.count(AuditOperation.id)).where(AuditOperation.audit_request_id == target["audit_id"])), 0)
                    self.assertEqual(db.scalar(select(func.count(AuditRequest.id)).where(AuditRequest.actor_user_id == target["user_id"])), 0)
                    self.assertEqual(db.scalar(select(func.count(User.id)).where(User.id == other["user_id"])), 1)
                    self.assertEqual(db.scalar(select(func.count(UserPreference.user_id)).where(UserPreference.user_id == other["user_id"])), 1)
                    self.assertEqual(db.scalar(select(func.count(Message.id)).where(Message.conversation_id == other["conversation_id"])), 1)
                    self.assertEqual(db.scalar(select(func.count(Memory.id)).where(Memory.user_id == other["user_id"])), 1)
                    self.assertEqual(db.scalar(select(func.count(MemoryConsent.user_id)).where(MemoryConsent.user_id == other["user_id"])), 1)
                    self.assertEqual(db.scalar(select(func.count(MemoryEvent.id)).where(MemoryEvent.user_id == other["user_id"])), 1)
                    self.assertEqual(db.scalar(select(func.count(AuditRequest.id)).where(AuditRequest.actor_user_id == other["user_id"])), 1)
                    job = db.scalar(select(DeletionJob).where(DeletionJob.receipt_hash.is_not(None)))
                    self.assertIsNone(job.firebase_uid)
                    self.assertEqual(job.receipt_hash, hashlib.sha256(receipt.encode("utf-8")).hexdigest())
                    self.assertEqual(job.subject_hash, deletion_service.subject_hash(target_uid))
                    self.assertIsNotNone(db.get(DeletionTombstone, deletion_service.subject_hash(target_uid)))
                    self.assertEqual(job.status, "complete")

                claims["uid"] = other_uid
                self.assertEqual(client.get("/auth/me").status_code, 200)
        finally:
            main.app.dependency_overrides.pop(verified_firebase_claims, None)
            main.app.dependency_overrides.pop(verified_firebase_uid, None)
            main.app.dependency_overrides.pop(main.get_db, None)

