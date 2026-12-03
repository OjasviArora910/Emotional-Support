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

`POST /chat` stores fixed routing labels in `audit_requests.decisions`: one `chat_agent_<agent>`, `chat_intent_<intent>`, `chat_reason_<reason>`, and `chat_outcome_<outcome>`, plus `chat_saved_context_required` or `chat_saved_context_not_required`. Fixed declines, clarifications, Quick Chat history guidance, quota rejections, and crisis responses have explicit outcomes. `timing_<stage>_ms=<milliseconds|skipped>` labels record monotonic stage timings. The classifier is limited to one JSON-only Gemini call for ambiguous messages; its result can affect intent/disposition but never agent, account, context permission, or storage. Classifier timeout, invalid JSON/schema, or low confidence becomes a fixed clarification. The classifier call uses the shared Gemini client and daily budget.

Each actual shared-client provider call is a row in `audit_operations`, with the provider's actual operation (`generateContent` or `embedContent`), operation outcome, model, latency, whitelisted token counts, and separately estimated cost. A `gemini_budget_rejected_<purpose>` decision is recorded when the daily budget prevents a request; it is not represented as a provider operation because no request was sent. The decisions also include purpose/operation/outcome labels so a `generateContent` row can be related to classification, reply, title, or memory work. Embedding rows are nested inside memory retrieval. Stage times that contain provider calls and their `audit_operations.latency_ms` overlap; do not sum them twice.

The backend terminal `chat_trace` line records request ID, selected agent, intent, reason, final outcome, status, stage timings, provider operations, handler elapsed time, audit persistence time, and total server time before the response is sent. It contains no message text, retrieved content, display name, or email. `fetchApi` uses the caller-supplied request ID for the request header; the chat page uses that same ID in the request body for Saved Chat idempotency. The response echoes it in `X-Request-ID`, the browser diagnostic log reads that response value, and the audit row uses it. All chat computation (including title generation and memory extraction) is synchronous before the handler returns; audit persistence is middleware work after handler completion but before the response is sent. There is no deferred post-response chat work.

Quick Chat sends the current sanitized message plus up to 12 recent user/assistant turns (6,000 characters), a client-generated extractive summary of older turns (2,400 characters), an active-topic/plan excerpt (1,000 characters), and the current session language preference. The complete transcript remains in browser memory for the active page session; it is not read from or written to PostgreSQL, browser storage, learned memories, or raw audit records. Context is PII-checked before routing and generation, and supplied transcript/summary/topic text is untrusted data separate from application policy. The summary is deterministic and client-side, so it makes no additional Gemini call. Quick Chat does not load saved memories or other account context, persist chat messages, or run memory extraction. It may retain the request audit row and actual provider-operation metadata. Signed-in Chat verifies Firebase identity, checks conversation ownership, and loads only that account's selected conversation history (up to 19 prior messages plus the current message), independent of cross-chat memory consent. If automatic memory consent is active, it may retrieve that user's relevant non-sensitive saved memories, eligible past-chat excerpts, and follow-up context. A sanitized profile display name may also be sent when available. Retrieved context is a separate, explicitly untrusted part of the user turn; the application-authored policy remains in `systemInstruction`. Signed-in Chat persists sanitized user/assistant messages in PostgreSQL. With active automatic consent, the pending-extraction worker may submit eligible user-authored messages to the memory extractor; the extractor validates evidence, rechecks consent before writes, and stores only permitted facts. The new message may therefore become a learned memory after its chat reply is persisted, and pending memories are considered before a later answer. Quick Chat never enters this path. Audit metadata is separate from chat storage: either mode may retain a request ID, mode-selected agent, intent/reason/outcome, status/timings, source UUIDs when used, and actual provider operation/usage metadata; the audit does not store raw messages or retrieved content. Account audit attribution may retain the internal user UUID until retention cleanup or account deletion.

The currently configured FastAPI database was previously checked read-only at `0005_memory_followups`; `audit_requests`, `audit_sources`, and `audit_operations` are absent there. Do not expect request lookup to work against that schema until the privacy/audit migration has been applied by an authorized operator. First compare database name/schema from FastAPI's configured connection and SQL Shell without displaying the URL or credentials:

```sql
SELECT current_database() AS database_name,
       current_schema() AS current_schema,
       current_setting('search_path') AS search_path,
       (SELECT version_num FROM public.alembic_version LIMIT 1) AS alembic_revision,
       to_regclass('public.audit_requests') AS audit_requests_table,
       to_regclass('public.audit_operations') AS audit_operations_table;
```

In the current `0005` schema the audit table columns return `NULL`; this query is read-only and does not apply migrations. Once the audit tables exist, set `request_id` to the browser's `X-Request-ID` and run:

```sql
\set request_id 'replace-with-browser-request-id'
SELECT ar.request_id, ar.decisions, ar.status_code, ar.latency_ms,
       ao.provider, ao.operation, ao.model, ao.outcome,
       ao.provider_status, ao.latency_ms AS operation_latency_ms,
       ao.usage_metadata, ao.cost_estimate_usd, ao.estimate_partial
FROM audit_requests AS ar
LEFT JOIN audit_operations AS ao ON ao.audit_request_id = ar.id
WHERE ar.request_id = :'request_id'
ORDER BY ao.created_at NULLS FIRST;
```

For a fixed decline, the decisions contain its agent, intent/reason, fixed outcome, and skipped provider stages; the left-joined operation columns are `NULL`. A successful Saved Chat can have reply, title, memory-extraction, and embedding operations. A classifier call appears as `generateContent` and is identified by its classification timing/purpose decision; failed validation still records the actual provider call if one was sent. Compare `latency_ms` with `total_before_send_ms` in the matching terminal log: the row captures the request through the first audit commit, while the terminal total includes the final audit update as well. Browser `elapsed_ms` also includes the client/network interval.

## Cost estimates

`backend/app/services/pricing.py` pins a pricing date and links the provider's [Gemini API pricing page](https://ai.google.dev/gemini-api/docs/pricing). Rates for the exact configured model/tier have not been independently confirmed, so the current rate map is intentionally empty: estimates persist as `NULL` and `estimate_partial=true`. Unknown models and missing token counters are also never priced by borrowing a nearby model's rate. When verified rates are added, keep the date, model, tier, currency, token basis, and source in this file and re-check pricing when the provider changes it. These values are estimates, not billing records.

## Validation and deployment status

The synthetic PostgreSQL tests apply `0007` in a uniquely named temporary schema built from a minimal pre-`0007` user table. They verify actor attribution, anonymous attribution, actual message source UUIDs, missing-cost behavior, and audit cascade during a synthetic deletion. Gemini is mocked.

The last successful read-only check recorded FastAPI at `0005_memory_followups`, with the audit tables absent and pgvector unavailable. A later recheck failed with `OperationalError` before it could report the database name, schema, or revision, so the current state is not reconfirmed. No migration was applied during this work. After confirming FastAPI and SQL Shell point to the same database/schema and obtaining approval, apply the non-vector privacy schema with `alembic upgrade 0007_privacy_audit_deletion`. `alembic upgrade head` still requires pgvector because `0008` merges both branches. The migration runner uses a separate migration-capable role; verify the runtime PostgreSQL role's least-privilege table/index/sequence access independently.
