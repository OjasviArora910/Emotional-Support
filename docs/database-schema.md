# Database schema

Typed SQLAlchemy models are in `backend/app/db/models.py`; Alembic is the schema deployment mechanism. Revisions `0001_initial` and `0002_memory` create users, conversations, messages, preferences, memories, consent and event tables. `0003_memory_metadata` adds provenance and consent timestamps. `0004_pgvector` enables pgvector and creates a separate, owner-scoped `memory_embeddings` table with 768-dimensional vectors and an HNSW cosine index. PostgreSQL is the source of truth; Firebase is used for authentication only.

Every conversation operation filters by both conversation UUID and the verified PostgreSQL user UUID. Messages inherit ownership through their parent conversation. Memory reads and writes include the verified owner. Migration `0007_privacy_audit_deletion` adds audit records, deletion jobs, a hashed-UID tombstone, and a deletion marker. The self-service deletion workflow purges account-linked PostgreSQL rows and retries Firebase Auth deletion.

```mermaid
erDiagram
  users ||--o{ conversations : owns
  conversations ||--o{ messages : contains
  users ||--|| user_preferences : configures
  users ||--o{ memories : controls
  users ||--o{ memory_consents : grants
  users ||--o{ memory_events : audits
  memories ||--o| memory_embeddings : embeds
  users ||--o{ audit_requests : attributes
  audit_requests ||--o{ audit_sources : records
  audit_requests ||--o{ audit_operations : measures
```

The historical `backend/historical_supabase_schema.sql` describes the former Supabase schema and is not used by the application. `0004_pgvector` is an optional migration branch from `0003_memory_metadata`. Without the pgvector server extension, apply `0005_memory_followups`; the app uses lexical retrieval and does not read or write `memory_embeddings`. Runtime checks require both the explicit vector flag and the migrated extension/table before vector operations are enabled. With pgvector installed, `alembic upgrade head` applies both branches and their merge revision.

Cross-conversation recall uses PostgreSQL `to_tsvector`/`to_tsquery` over user-authored messages and needs no schema migration or pgvector. Search is scoped to `conversations.user_id`, excludes the active conversation and deleted chats (whose messages cascade), and returns at most three excerpts. Deletion/expiry tombstones retain hashes plus the source conversation ID where available; recall excludes that source conversation and checks candidate text against tombstoned phrases. Sensitive source conversations are also excluded, and a conservative sensitive-topic filter drops sensitive-looking excerpts. These event metadata additions are backward-compatible JSONB fields.

## ## Memory follow-up columns

`memories.follow_up_after`, `last_followed_up_at`, `follow_up_question varchar(240)` and `resolved_at` track unresolved situations. `status` is `active` or `resolved`; `source_conversation_id`, `created_at` and `last_mentioned_at` give source and age. Migration `0005_memory_followups` adds the follow-up question and resolution columns. `0006_merge_heads` joins it with the optional `0004_pgvector` branch.

## Audit and deletion

`0007_privacy_audit_deletion` branches from `0005_memory_followups`, allowing audit and deletion schema to be applied without optional pgvector. It adds request attribution, route metadata, sanitized summaries, decisions and latency; separate tables hold source UUIDs and Gemini operation/usage metadata. User deletion cascades audit requests, sources, operations, conversations, messages, memories, consents, preferences, and memory events. The deletion job persists per-store status and a hashed random receipt. A SHA-256 subject tombstone remains after completion to stop stale Firebase tokens from provisioning a deleted subject. `0008_merge_privacy_and_pgvector` joins the privacy/deletion branch with the optional vector branch; upgrading to `head` requires pgvector. See [the audit schema](week-10-audit-schema.md) and [the deletion/retention policy](retention-and-deletion.md).

The configured database has not been advanced to `0007`; it is still at `0005_memory_followups`. The pgvector extension is unavailable in that environment, so apply the non-vector branch with `alembic upgrade 0007_privacy_audit_deletion`. `alembic upgrade head` additionally requires pgvector through `0008_merge_privacy_and_pgvector`.
