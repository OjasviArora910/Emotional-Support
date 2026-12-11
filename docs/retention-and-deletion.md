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
| PostgreSQL deletion jobs and tombstones | Hashed receipt, hashed subject, per-store status, retry counters, temporary Firebase UID. | Status receipts expire 30 days after job creation. Keep pending jobs until successful completion and clear the Firebase UID after Firebase deletion. Cleanup removes completed jobs older than 30 days. Keep the SHA-256 subject tombstone indefinitely so an old valid token cannot recreate a deleted account. |
| Firebase Authentication | Firebase UID and authentication/profile data used by the app (email, display name, token verification). | Delete the Firebase identity through Firebase Admin after PostgreSQL purge; retry failures through the durable job. Verify Firebase Auth event/audit-log retention and project backups separately. |
| Browser | Firebase Auth SDK uses its configured/default browser persistence. Settings shows the returned receipt in memory and lets the user copy it. | Settings lets the user save the receipt before calling Firebase `signOut`. The sign-out acknowledgment is local to the browser. Browser history, copied receipts and other browser data have their own lifetimes. |
| Operational logs | Backend console request ID, method, route template, status, elapsed time and error class; frontend console diagnostic operation, route template, status, elapsed time and request ID. | Application logs omit message bodies, receipts, token values, PII matches, keys, and provider payloads. The repository does not configure production log-sink retention or access; set and verify it in the deployment platform. |
| Backups and snapshots | PostgreSQL backup/restore is documented, but no backup schedule, expiry, or restore-erasure mechanism is configured in this repository. | Deletion jobs report `retained_until_expiry`; backups may retain deleted rows until their configured expiry. Verify actual backup/snapshot retention with the provider/DBA and ensure restore procedures reapply deletion tombstones before serving restored data. |
| Gemini-side data | The shared backend client uses only stateless `generateContent` and `embedContent`; the app does not use Gemini chat sessions, context caching, grounding, or tools. Sanitized chat context and embedding text are still sent to the provider. | Confirm the actual API tier, provider terms, request logging/data-use settings, and provider-side retention independently. The provider pricing page distinguishes free and paid data-use terms; API keys alone do not prove a paid privacy tier. |

### Expiry cleanup

After applying migration `0007_privacy_audit_deletion`, the API runs this cleanup itself every hour (`CLEANUP_INTERVAL_SECONDS`; 0 disables, which is the default when `BUDDY_ENV=local`). If you disable it, configure a scheduler (Windows Task Scheduler, systemd timer, or the deployment scheduler) to run this command regularly from `backend`:

```powershell
.venv\Scripts\python.exe -m app.services.retention
```

The job expires memories, deletes audit requests older than 90 days, deletes completed deletion receipts/jobs older than 30 days, and processes pending deletion jobs. It prints counts only. Alert on nonzero process failures and monitor pending/retry statuses without logging receipts or subject identifiers. Do not schedule it against a database until the migration is applied and the target has been confirmed.

## Self-service account deletion

1. Settings requires the user to type `DELETE` and reauthenticate with the account's supported password or Google provider. The backend derives the subject exclusively from a verified Firebase ID token and requires `auth_time` to be within five minutes.
2. The backend issues the receipt with `secrets.token_urlsafe(32)` and returns it only in the authenticated creation response. PostgreSQL stores a domain-separated SHA-256 digest. This uses the existing receipt-hash and job creation-time columns. Legacy client-chosen receipts are invalid under the new lookup, and their jobs and tombstones remain eligible for normal processing. There is no new migration.
3. In a single transaction, the backend locks the user row, sets `deletion_requested_at`, writes the job and subject-hash tombstone, and commits. Another submission cannot create a second job or recover the receipt. Once Firebase deletes the identity, the existing token checks also prevent further initiation.
4. A background task makes the first attempt. The scheduled retention worker picks up pending and retry jobs, including jobs whose creation response was lost or whose receipt has expired. The worker purges PostgreSQL and cascaded account data, then deletes the Firebase identity and clears its UID from the job.
5. After sign-out, the user can paste the saved receipt into Settings. `POST /account/deletion/status` accepts the receipt in the JSON body and returns only the matching job's status and store progress. Unknown and expired receipts receive the same response. The app limits checks to 12 per minute per client address per process. Creation and status responses use `Cache-Control: no-store`.
6. Settings offers local Firebase sign-out after displaying the receipt. The receipt cannot trigger retries or record browser cleanup. Backup expiry is tracked as `retained_until_expiry`. Gemini is marked `not_applicable` because the application uses stateless calls.

## Required live checks

- Confirm Firebase Admin identity can verify tokens and delete a user in the intended Firebase project; test password and Google reauthentication and validate refreshed `auth_time`.
- Confirm runtime and migration PostgreSQL roles separately, apply Alembic migrations only after checking the target database, and verify foreign-key cascades including `memory_embeddings` if pgvector is enabled.
- Verify backup/snapshot expiry, operational-log retention, restore handling, and alerting schedules.
- Verify Gemini key restriction, API tier/data-use policy, provider-side retention, model pricing, and quotas. Current cost estimates stay null until exact model/tier pricing is verified.

The integration tests use synthetic accounts in an isolated PostgreSQL schema and mock Firebase deletion. The [historical deletion trace](week-10-deletion-trace.md) describes the earlier browser-driven workflow.
