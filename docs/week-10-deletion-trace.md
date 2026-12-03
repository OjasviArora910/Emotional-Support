# Week 10: Synthetic deletion trace

## What was exercised

`backend/tests/test_wednesday_privacy.py::IsolatedPostgreSQLPrivacyTests.test_confirmed_deletion_retries_firebase_and_isolates_other_account` applies migration `0007_privacy_audit_deletion` inside a uniquely named temporary PostgreSQL schema. It seeds two synthetic accounts and uses an in-process FastAPI client. Firebase deletion is mocked to fail once and then succeed; no live Firebase identity or Gemini request is used.

The test schema is dropped during teardown. The configured database was inspected separately: Alembic reports `0005_memory_followups`, so `0007` was not applied to its public schema. The configured PostgreSQL service was available for the isolated integration tests. `memory_embeddings` is excluded because pgvector is not available in that environment.

Final backend suite result: **73 tests passed, 16 skipped, 0 failures**. All 16 skips are DB-backed tests that refuse to write to the configured public schema because it is at `0005_memory_followups` without deletion migration `0007`. The isolated-schema privacy tests ran against PostgreSQL and passed.

## Before and after evidence

| Synthetic store or state | Before deletion | After the workflow completes |
| --- | --- | --- |
| Target account | One user and preference row | Both absent |
| Target conversation data | One conversation and one message | Both absent |
| Target memory data | One memory, one consent, and one memory event | All absent |
| Target audit data | One audit request with one source and one Gemini operation; the deletion request is also audited | No audit request remains with the target actor; the seeded source and operation are gone |
| Other account | One user/preference, conversation/message, memory, consent/event, and actor-linked audit request | Each asserted row remains |
| Deletion job | No job before confirmed submission | Complete; receipt is stored only as a SHA-256 hash and Firebase UID is cleared |
| Subject tombstone | None before confirmed submission | SHA-256 subject tombstone remains; the raw Firebase UID is not needed to check it |
| Firebase status | Not attempted | First attempt records retry; second attempt completes. Mock observed two calls for the target UID only. |
| Browser status | Pending | Client reports sign-out/clearing against the receipt |

The test also sends a stale-auth-time request and an incorrect confirmation before starting deletion; both are rejected without starting the workflow. Once deletion is requested, account reads and writes return `410`. The second account remains usable, demonstrating account isolation and stale-token provisioning protection.

Retention cleanup is exercised with a synthetic expired memory, a 91-day-old audit request, and a 31-day-old completed receipt/job. The job removes those expired rows and keeps only a content fingerprint in the memory expiry event; the subject tombstone is not part of this receipt-expiry cleanup.

## Verification boundaries

| Check | Evidence source | Status |
| --- | --- | --- |
| Migration schema and FK cascades | Real PostgreSQL, temporary schema only | Tested |
| Target-account purge and second-account isolation | Real PostgreSQL, synthetic rows | Tested |
| Firebase deletion retry and UID clearing | Mocked Firebase Admin call | Tested; live Firebase permissions, reauthentication, and deletion remain unverified |
| Auth freshness and confirmation | FastAPI test client with synthetic verified claims | Tested; live Firebase token refresh remains unverified |
| Audit attribution, source IDs, missing-cost behavior | Real PostgreSQL temporary schema | Tested; exact Gemini model pricing remains unverified, so estimates are null/partial |
| Expired-record cleanup | Real PostgreSQL temporary schema | Tested; scheduler installation and production alerting remain unverified |
| Gemini-side retention, Firebase logs, operational logs, and backups | Repository inventory and configuration review | Must be verified in provider/deployment consoles |
| `memory_embeddings` cascade | pgvector not available in test environment | Pending |

The integration test intentionally does not migrate the configured public schema or use real personal data. Before deployment, provision a migration-ready test database, verify both runtime and migration-role grants, confirm Firebase Auth permissions and provider-side retention settings, then run a destructive test with a disposable Firebase account in that test project.
