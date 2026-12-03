# Retention and deletion

This is the application policy implemented in this repository. It does not configure retention in Firebase, Google Cloud logging, PostgreSQL hosting, or backup providers; those settings must be checked in the deployed projects.

## Data inventory and retention

| Store / data class | Data present or used | Policy and control |
| --- | --- | --- |
| PostgreSQL account profile | Internal UUID, Firebase UID, display name, email, created/updated times, and deletion marker. | Retain while the account is active. Self-service deletion marks the account unavailable, then removes the user row after the deletion job starts. Firebase UID is held in the job only as long as needed for retry and is cleared after Firebase confirms deletion. |
| PostgreSQL conversations and messages | Saved-chat titles and user/assistant messages. Quick Chat is not persisted. | Retain until the account is deleted; no automatic chat-history expiry is configured. User deletion cascades conversations and messages. |
| PostgreSQL memories and embeddings | Manual/learned facts, consent, provenance, follow-up state, optional embeddings. | Memories use their selected expiry (manual default 365 days; learned open threads/events are generally shorter; users can change retention). `python -m app.services.retention` deletes expired rows. Embeddings cascade from memory deletion when the optional pgvector schema is installed. |
| PostgreSQL memory events | Consent, creation/resolution/deletion/expiry events and hash-only memory tombstones. | Account-linked events cascade at account deletion. Hash-only tombstones suppress re-learning after memory deletion/expiry and remain until account deletion; they do not contain the deleted memory text. |
| PostgreSQL audit tables | Request metadata, source UUIDs, decisions, Gemini operation metadata and cost estimate. | Delete audit requests older than 90 days. Actor-linked requests are purged immediately through the user FK cascade. Source and operation rows cascade from their request. No prompt, message body, PII match, secret, or provider payload is stored. |
| PostgreSQL deletion jobs and tombstones | Hashed receipt, hashed subject, per-store status, retry counters, temporary Firebase UID. | Keep pending jobs until successful completion; clear the Firebase UID after Firebase deletion. Delete completed jobs/receipt hashes after 30 days. Keep the SHA-256 subject tombstone indefinitely so an old valid token cannot recreate a deleted account. |
| Firebase Authentication | Firebase UID and authentication/profile data used by the app (email, display name, token verification). | Delete the Firebase identity through Firebase Admin after PostgreSQL purge; retry failures through the durable job. Verify Firebase Auth event/audit-log retention and project backups separately. |
| Browser | No direct app use of IndexedDB, localStorage, or sessionStorage was found before this work. Firebase Auth SDK uses its configured/default browser persistence. Settings now keeps the random deletion receipt in `sessionStorage` while the workflow is pending so it can be recovered after a lost response; it removes it after completion. | The settings action reauthenticates, calls Firebase `signOut`, and records browser sign-out against the receipt. This does not erase browser history, downloads, screenshots, extensions, or other sites' data. |
| Operational logs | Backend console request ID, method, route template, status, elapsed time and error class; frontend console diagnostic operation, route template, status, elapsed time and request ID. | Application logs omit message bodies, receipts, token values, PII matches, keys, and provider payloads. The repository does not configure production log-sink retention or access; set and verify it in the deployment platform. |
| Backups and snapshots | PostgreSQL backup/restore is documented, but no backup schedule, expiry, or restore-erasure mechanism is configured in this repository. | Deletion jobs report `retained_until_expiry`; backups may retain deleted rows until their configured expiry. Verify actual backup/snapshot retention with the provider/DBA and ensure restore procedures reapply deletion tombstones before serving restored data. |
| Gemini-side data | The shared backend client uses only stateless `generateContent` and `embedContent`; the app does not use Gemini chat sessions, context caching, grounding, or tools. Sanitized chat context and embedding text are still sent to the provider. | Confirm the actual API tier, provider terms, request logging/data-use settings, and provider-side retention independently. The provider pricing page distinguishes free and paid data-use terms; API keys alone do not prove a paid privacy tier. |

### Expiry cleanup

After applying migration `0007_privacy_audit_deletion`, configure a scheduler (Windows Task Scheduler, systemd timer, or the deployment scheduler) to run this command regularly from `backend`:

```powershell
.venv\Scripts\python.exe -m app.services.retention
```

The job expires memories, deletes audit requests older than 90 days, deletes completed deletion receipts/jobs older than 30 days, and processes pending deletion jobs. It prints counts only. Alert on nonzero process failures and monitor pending/retry statuses without logging receipts or subject identifiers. Do not schedule it against a database until the migration is applied and the target has been confirmed.

## Self-service account deletion

1. Settings requires the user to type `DELETE` and reauthenticate with the account's supported password or Google provider. The backend derives the subject exclusively from a verified Firebase ID token and requires `auth_time` to be within five minutes.
2. The browser generates a cryptographically random receipt and stores it in session storage while needed. The backend stores only its SHA-256 hash. The receipt is returned as a bearer capability for status and retry; it is not placed in a URL or application log.
3. In a single transaction, the backend locks the user row, sets `deletion_requested_at`, writes a durable job and subject-hash tombstone, and commits. New account provisioning is rejected by the tombstone; writes serialize on the user row and reject after the deletion marker.
4. The worker purges the PostgreSQL user and cascaded account data/audit rows, then deletes the Firebase identity. Firebase errors are stored only as an error class and retried. After Firebase confirms deletion, the raw Firebase UID is cleared from the job.
5. The client signs out Firebase and reports that step. Backup expiry is tracked as `retained_until_expiry`; Gemini is marked `not_applicable` because the application uses stateless calls and has no app-managed Gemini conversation object.
6. Completed receipt/job rows expire after 30 days. The subject hash tombstone remains to prevent stale-token reprovisioning. Browser receipt state is removed when completion is observed.

## Required live checks

- Confirm Firebase Admin identity can verify tokens and delete a user in the intended Firebase project; test password and Google reauthentication and validate refreshed `auth_time`.
- Confirm runtime and migration PostgreSQL roles separately, apply Alembic migrations only after checking the target database, and verify foreign-key cascades including `memory_embeddings` if pgvector is enabled.
- Verify backup/snapshot expiry, operational-log retention, restore handling, and alerting schedules.
- Verify Gemini key restriction, API tier/data-use policy, provider-side retention, model pricing, and quotas. Current cost estimates stay null until exact model/tier pricing is verified.

No live Firebase identity was deleted for this change. The destructive integration test uses synthetic accounts in an isolated PostgreSQL schema and mocks Firebase deletion; see [the deletion trace](week-10-deletion-trace.md).
