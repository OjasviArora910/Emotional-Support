"""Self-service account deletion with durable, retryable cross-store progress."""
import hashlib
import re
import secrets
from datetime import datetime, timezone
from uuid import UUID

from firebase_admin import auth
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.firebase_auth import firebase_app
from app.db.models import Conversation, DeletionJob, DeletionTombstone, SavedChatPurge, User
from app.db.session import make_engine
from app.services import saved_chat_cache

_RECEIPT_PATTERN = re.compile(r"[A-Za-z0-9_-]{40,64}\Z")


def subject_hash(firebase_uid: str) -> str:
    return hashlib.sha256(firebase_uid.encode("utf-8")).hexdigest()


def _receipt_hash(receipt: str) -> str:
    return hashlib.sha256(receipt.encode("utf-8")).hexdigest()


def ensure_subject_not_deleted(db: Session, firebase_uid: str) -> None:
    if db.get(DeletionTombstone, subject_hash(firebase_uid)) is not None:
        from fastapi import HTTPException
        raise HTTPException(410, "This account has entered deletion and can no longer be used.")


def lock_active_user(db: Session, user_id: UUID) -> User:
    """Serialize writes with deletion's marker transaction and reject stale ORM users."""
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None or user.deletion_requested_at is not None:
        from fastapi import HTTPException
        raise HTTPException(410, "This account has entered deletion and can no longer be used.")
    ensure_subject_not_deleted(db, user.firebase_uid)
    return user


def start_deletion(db: Session, user: User, request_id: str, receipt: str | None = None) -> tuple[DeletionJob, str]:
    locked = lock_active_user(db, user.id)
    receipt = receipt or secrets.token_urlsafe(32)
    if not _RECEIPT_PATTERN.fullmatch(receipt):
        raise ValueError("Deletion receipt must be a URL-safe random token.")
    now = datetime.now(timezone.utc)
    digest = subject_hash(locked.firebase_uid)
    job = DeletionJob(
        receipt_hash=_receipt_hash(receipt),
        subject_hash=digest,
        firebase_uid=locked.firebase_uid,
        request_id=request_id,
        status="pending",
        postgres_status="pending",
        audit_status="pending",
        firebase_status="pending",
        browser_status="pending",
        backup_status="retained_until_expiry",
        gemini_status="not_applicable",
    )
    db.add(DeletionTombstone(subject_hash=digest))
    db.add(job)
    locked.deletion_requested_at = now
    db.commit()
    db.refresh(job)
    return job, receipt


def delete_firebase_identity(firebase_uid: str) -> None:
    auth.delete_user(firebase_uid, app=firebase_app())


def _set_error(db: Session, job_id: UUID, store: str, exc: Exception) -> None:
    job = db.get(DeletionJob, job_id)
    if job is None:
        return
    if store == "postgres":
        job.postgres_status = "retry"
    else:
        job.firebase_status = "retry"
    job.status = "retry"
    job.last_error_type = type(exc).__name__[:80]
    job.updated_at = datetime.now(timezone.utc)
    db.commit()


def process_deletion_job(job_id: UUID, firebase_delete=None, engine=None) -> None:
    """Purge PostgreSQL first, then retry Firebase deletion without retaining its UID."""
    firebase_delete = firebase_delete or delete_firebase_identity
    with Session(engine or make_engine()) as db:
        job = db.get(DeletionJob, job_id)
        if job is None or job.status == "complete":
            return
        if job.postgres_status != "complete":
            try:
                user = db.scalar(select(User).where(User.firebase_uid == job.firebase_uid).with_for_update())
                if user is not None:
                    if saved_chat_cache.configured():
                        redis = saved_chat_cache.client()
                        for conversation_id in db.scalars(select(Conversation.id).where(Conversation.user_id == user.id)):
                            saved_chat_cache.purge(redis, user.id, conversation_id)
                        cleanup_jobs = db.scalars(select(SavedChatPurge).where(SavedChatPurge.user_id == user.id).with_for_update())
                        for cleanup in cleanup_jobs:
                            saved_chat_cache.purge(redis, user.id, cleanup.conversation_id)
                            db.delete(cleanup)
                    db.delete(user)
                db.flush()
                job.postgres_status = "complete"
                job.audit_status = "purged"
                job.updated_at = datetime.now(timezone.utc)
                db.commit()
            except Exception as exc:
                db.rollback()
                _set_error(db, job_id, "postgres", exc)
                return

        job = db.get(DeletionJob, job_id)
        if job is None or job.firebase_status == "complete":
            return
        firebase_uid = job.firebase_uid
        if not firebase_uid:
            return
        job.firebase_attempts += 1
        job.last_attempt_at = datetime.now(timezone.utc)
        job.updated_at = datetime.now(timezone.utc)
        db.commit()
        try:
            firebase_delete(firebase_uid)
        except auth.UserNotFoundError:
            pass
        except Exception as exc:
            db.expire_all()
            _set_error(db, job_id, "firebase", exc)
            return
        db.expire_all()
        job = db.get(DeletionJob, job_id)
        if job is None:
            return
        job.firebase_status = "complete"
        job.firebase_uid = None
        job.last_error_type = None
        job.status = "complete"
        job.completed_at = datetime.now(timezone.utc)
        job.updated_at = job.completed_at
        db.commit()


def job_for_receipt(db: Session, receipt: str) -> DeletionJob | None:
    return db.scalar(select(DeletionJob).where(DeletionJob.receipt_hash == _receipt_hash(receipt)))


def public_status(job: DeletionJob) -> dict:
    return {
        "status": job.status,
        "stores": {
            "postgres": job.postgres_status,
            "audit": job.audit_status,
            "firebase": job.firebase_status,
            "browser": job.browser_status,
            "backups": job.backup_status,
            "gemini": job.gemini_status,
        },
        "firebase_attempts": job.firebase_attempts,
        "last_error_type": job.last_error_type,
    }


def mark_browser_cleared(db: Session, receipt: str) -> DeletionJob | None:
    job = job_for_receipt(db, receipt)
    if job is None:
        return None
    job.browser_status = "complete"
    job.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(job)
    return job


def process_pending_deletions(limit: int = 50) -> int:
    with Session(make_engine()) as db:
        job_ids = list(db.scalars(
            select(DeletionJob.id)
            .where(DeletionJob.status != "complete")
            .order_by(DeletionJob.created_at)
            .limit(limit)
        ))
    for job_id in job_ids:
        process_deletion_job(job_id)
    return len(job_ids)
