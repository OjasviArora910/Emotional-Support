# Week 10: Audit schema and data flow

## Schema

Migration `0007_privacy_audit_deletion` adds `deletion_requested_at` to `users`, creates three audit tables and two durable-deletion tables, and branches from `0005_memory_followups` so it does not require the optional pgvector extension. `0008_merge_privacy_and_pgvector` merges this branch with `0006_merge_heads`.

| Table | Contents | Deletion / retention behavior |
| --- | --- | --- |
| `audit_requests` | Reused request ID, internal actor UUID or `anonymous=true`, method, route template, short sanitized summary, HTTP status, latency, decision labels, timestamp. | Actor FK uses `ON DELETE CASCADE`; 90-day expiry cleanup also deletes old request rows. |
| `audit_sources` | Actual source type and UUID string for conversations, messages, and memories used by a request. | FK to `audit_requests` uses `ON DELETE CASCADE`. |
| `audit_operations` | Provider, allowlisted Gemini operation, model, outcome, provider HTTP status, request latency, whitelisted token-count metadata, nullable USD estimate, `estimate_partial`, and pricing date. | FK to `audit_requests` uses `ON DELETE CASCADE`. |

`backend/app/services/audit.py` creates request-scoped context, populated by the authenticated dependency and by source/decision collection at call sites. `backend/app/services/gemini_client.py` records each shared-client `generateContent` or `embedContent` call; it keeps only integer usage counters from an explicit allowlist. It does not record request/response bodies, prompts, PII matches, keys, or provider error payloads. If a user has already been deleted when request audit persistence runs, the actor row is not relabeled anonymous.

The route summary is built from the HTTP method and FastAPI route template, then sanitized. Source IDs are database UUIDs, not message content. Deleting a user cascades their linked audit requests, then sources and operations; the deletion job records the audit-store outcome without storing the deleted request payload.

The same migration creates `deletion_jobs` for retryable deletion progress and `deletion_tombstones` for hashed subjects whose stale Firebase tokens must not provision an account.

## Chat routing audit

`POST /chat` stores routing labels in the existing `audit_requests.decisions` JSON array: `chat_agent_invalid_request`, `chat_agent_quick_chat`, or `chat_agent_signed_in_chat`; `chat_reason_<reason_code>`; and `chat_outcome_<outcome>`. Fixed declines are recorded as `chat_outcome_fixed_decline`, including requests that made no Gemini call. Gemini calls are separate rows in `audit_operations`, so an empty operation result means no shared-client Gemini operation was recorded. Routing labels contain only fixed enum values; they do not contain the message, email, display name, or provider payload. The existing audit row still carries its internal `actor_user_id` for account attribution and deletion cascade.

Use the response's `X-Request-ID` value (or supply a valid `X-Request-ID` header yourself) to inspect one request in `psql`:

```sql
\set request_id 'routing-test-0001'
SELECT ar.request_id, ar.decisions, ar.status_code,
       ao.provider, ao.operation, ao.model, ao.outcome,
       ao.provider_status, ao.usage_metadata, ao.cost_estimate_usd
FROM audit_requests AS ar
LEFT JOIN audit_operations AS ao ON ao.audit_request_id = ar.id
WHERE ar.request_id = :'request_id'
ORDER BY ao.created_at;
```

For a fixed decline, `decisions` should contain the invalid-request agent, its reason, and `chat_outcome_fixed_decline`; the left-joined operation columns will be `NULL`. For a generated reply, the operation rows show the actual provider operations (for example `generateContent` for a reply and possibly another row for title generation).

## Cost estimates

`backend/app/services/pricing.py` pins a pricing date and links the provider's [Gemini API pricing page](https://ai.google.dev/gemini-api/docs/pricing). Rates for the exact configured model/tier have not been independently confirmed, so the current rate map is intentionally empty: estimates persist as `NULL` and `estimate_partial=true`. Unknown models and missing token counters are also never priced by borrowing a nearby model's rate. When verified rates are added, keep the date, model, tier, currency, token basis, and source in this file and re-check pricing when the provider changes it. These values are estimates, not billing records.

## Validation and deployment status

The synthetic PostgreSQL tests apply `0007` in a uniquely named temporary schema built from a minimal pre-`0007` user table. They verify actor attribution, anonymous attribution, actual message source UUIDs, missing-cost behavior, and audit cascade during a synthetic deletion. Gemini is mocked.

The configured database remains at `0005_memory_followups`; `0007` has **not** been applied to its public schema, and the optional pgvector extension is unavailable there. Apply the non-vector privacy schema with `alembic upgrade 0007_privacy_audit_deletion`. `alembic upgrade head` still requires pgvector because `0008` merges both branches. The migration runner uses a separate migration-capable role; verify the runtime PostgreSQL role's least-privilege table/index/sequence access independently.
