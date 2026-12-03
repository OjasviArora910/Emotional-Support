"""Scheduled expiry cleanup for memories, audit records, and completed receipts."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import AuditRequest, DeletionJob, Memory, MemoryEvent
from app.db.session import SessionLocal, make_engine
from app.services.deletion import process_pending_deletions
from app.services.memory import content_fingerprint

AUDIT_RETENTION_DAYS = 90
DELETION_RECEIPT_RETENTION_DAYS = 30


def cleanup_expired_records(db: Session, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    expired = list(db.scalars(select(Memory).where(
        Memory.expires_at.is_not(None), Memory.expires_at <= now,
    )))
    for memory in expired:
        db.add(MemoryEvent(
            user_id=memory.user_id,
            memory_id=None,
            event_type="expired",
            event_metadata={
                "content_fingerprint": content_fingerprint(memory.content),
                "source_conversation_id": str(memory.source_conversation_id) if memory.source_conversation_id else None,
            },
        ))
        db.delete(memory)
    audit_cutoff = now - timedelta(days=AUDIT_RETENTION_DAYS)
    audit_deleted = db.execute(delete(AuditRequest).where(AuditRequest.created_at < audit_cutoff)).rowcount or 0
    receipt_cutoff = now - timedelta(days=DELETION_RECEIPT_RETENTION_DAYS)
    receipts_deleted = db.execute(delete(DeletionJob).where(
        DeletionJob.status == "complete",
        DeletionJob.created_at < receipt_cutoff,
    )).rowcount or 0
    db.commit()
    return {"memories_expired": len(expired), "audit_requests_deleted": audit_deleted, "receipts_deleted": receipts_deleted}


def run_cleanup() -> dict[str, int]:
    with SessionLocal(bind=make_engine()) as db:
        counts = cleanup_expired_records(db)
    counts["deletion_jobs_attempted"] = process_pending_deletions()
    return counts


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    print(run_cleanup())
