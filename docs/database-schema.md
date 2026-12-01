# Database schema

Typed SQLAlchemy models are in `backend/app/db/models.py`; Alembic is the schema deployment mechanism. Revisions `0001_initial` and `0002_memory` create users, conversations, messages, preferences, memories, consent and event tables. `0003_memory_metadata` adds provenance and consent timestamps. `0004_pgvector` enables pgvector and creates a separate, owner-scoped `memory_embeddings` table with 768-dimensional vectors and an HNSW cosine index. PostgreSQL is the source of truth; Firebase is used for authentication only.

Every conversation operation filters by both conversation UUID and the verified PostgreSQL user UUID. Messages inherit ownership through their parent conversation. Memory reads and writes include the verified owner. Foreign keys cascade on account deletion, although a coordinated Firebase account deletion endpoint still needs implementation.

```mermaid
erDiagram
  users ||--o{ conversations : owns
  conversations ||--o{ messages : contains
  users ||--|| user_preferences : configures
  users ||--o{ memories : controls
  users ||--o{ memory_consents : grants
  users ||--o{ memory_events : audits
  memories ||--o| memory_embeddings : embeds
```

The historical `backend/historical_supabase_schema.sql` describes the former Supabase schema and is not used by the application. `0004_pgvector` is an optional migration branch from `0003_memory_metadata`. Without the pgvector server extension, apply `0005_memory_followups`; the app uses lexical retrieval and does not read or write `memory_embeddings`. Runtime checks require both the explicit vector flag and the migrated extension/table before vector operations are enabled. With pgvector installed, `alembic upgrade head` applies both branches and their merge revision.

Cross-conversation recall uses PostgreSQL `to_tsvector`/`to_tsquery` over user-authored messages and needs no schema migration or pgvector. Search is scoped to `conversations.user_id`, excludes the active conversation and deleted chats (whose messages cascade), and returns at most three excerpts. Deletion/expiry tombstones retain hashes plus the source conversation ID where available; recall excludes that source conversation and checks candidate text against tombstoned phrases. Sensitive source conversations are also excluded, and a conservative sensitive-topic filter drops sensitive-looking excerpts. These event metadata additions are backward-compatible JSONB fields.

## Memory follow-up columns

`memories.follow_up_after`, `last_followed_up_at`, `follow_up_question varchar(240)` and `resolved_at` track unresolved situations. `status` is `active` or `resolved`; `source_conversation_id`, `created_at` and `last_mentioned_at` give source and age. Migration `0005_memory_followups` adds the follow-up question and resolution columns. `0006_merge_heads` joins it with the optional `0004_pgvector` branch.
