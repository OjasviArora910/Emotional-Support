# Local development

Use Python 3.11+, Node.js supported by Next.js 16, and local PostgreSQL. Ensure the PostgreSQL Windows service is running before opening Account Memory; from an elevated PowerShell, use `Start-Service postgresql-x64-18` and verify with `Get-Service postgresql-x64-18`. From `backend`, create/activate a virtual environment and install `pip install -r requirements.txt`. Copy `.env.example` to `.env`; set a PostgreSQL URL, the Firebase project ID, and Gemini API key. For keyless Firebase Admin authentication, leave `GOOGLE_APPLICATION_CREDENTIALS` blank and follow [Firebase setup](firebase-setup.md) to configure Google ADC. Set the same Firebase project ID in `frontend/.env.local`. The database URL must use `postgresql+psycopg://`.

Check connectivity without displaying credentials using `python scripts/check_database.py`. For the standard local setup, apply the base schema through `0003_memory_metadata` with `alembic upgrade 0003_memory_metadata`, then apply the rest of the non-vector schema with `alembic upgrade 0009_saved_chat_purges` (use `alembic upgrade head` only once pgvector is installed). This supports conversations, manual memory, and user-scoped lexical retrieval without pgvector. Do not use `alembic stamp` to skip a migration. The optional pgvector installation and upgrade path is below. From `backend`, run `.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --reload-dir app --port 8000` so Uvicorn uses the project environment and its declared dependencies. In VS Code, select `backend\.venv\Scripts\python.exe` as the Python interpreter. From `frontend`, install with `npm install`, configure `.env.local` Firebase web identifiers and `NEXT_PUBLIC_API_URL`, then run `npm run dev` and open `http://localhost:3000`.

The optional `0004_pgvector` migration adds semantic embeddings. Without the matching PostgreSQL server extension, apply `0009_saved_chat_purges` and leave `PGVECTOR_ENABLED=false`; the app uses lexical memory retrieval and normal startup does not query the vector table. If the flag is enabled before the extension and migration exist, runtime checks keep vector operations disabled. Once pgvector is installed, run `alembic upgrade head` to apply the optional branch, its merge revision, and current audit/deletion migration, then set `PGVECTOR_ENABLED=true`.

Revision `0007_privacy_audit_deletion` adds audit and durable-deletion schema and branches from `0005_memory_followups`, so it can be applied without pgvector. From `backend`, check the current revision with `alembic current`, then run `alembic upgrade 0009_saved_chat_purges` for the non-vector path. This preserves existing rows while adding the deletion marker and tables. Revision `0008_merge_privacy_and_pgvector` joins that branch with `0006_merge_heads`; `alembic upgrade head` applies it and therefore requires the optional pgvector extension. The retention/deletion worker requires `0007` and can be run manually from `backend` with `.venv\Scripts\python.exe -m app.services.retention`; schedule it only after verifying the database and migration state. See [retention and deletion](retention-and-deletion.md) and the [PII policy](week-10-pii-policy.md).

Buddy has no mock mode: chat, classification, titles, memory extraction and embeddings call the live Gemini API with the key in `backend/.env`. Without a key, or when Gemini fails, requests return an error. The Gemini client verifies certificates against the operating system's trust store.

Local usage limits are configurable with `QUICK_CHAT_MESSAGES_PER_MINUTE` (default 12 per client), `ACCOUNT_CHAT_MESSAGES_PER_MINUTE` (20 per verified account), and `GEMINI_DAILY_CALL_LIMIT` (1,000 calls across chat, title, memory extraction, and embedding). `QUICK_CHAT_MESSAGES_PER_DAY` (default 100 per signed-out client IP; an IPv6 /64 counts once) and `ACCOUNT_CHAT_MESSAGES_PER_DAY` (200 per account, also applied to memory saves that need an embedding) stop one caller from using up the budget; self-harm safety replies are still sent after either cap. The daily counts reset at 00:00 UTC, not on a rolling 24-hour window. These counters are process-local in-memory and **single-worker only**; multiple workers each maintain independent limits. The shared Gemini client is the required path for any future provider operation, including a classifier. An ordinary chat request above the message limit returns HTTP 429 with a Retry-After header in seconds until the next slot opens. The composer keeps the draft. Crisis handling remains available when the bucket is full. Limits add no tables, so no database migration is needed. Audit operation/usage persistence uses the existing audit tables when available; missing usage or an unknown price leaves the estimated cost unknown.

Chat routing evaluates the latest message before Gemini generation or saved-memory retrieval and gives every valid request an explicit allow, mixed, clarify, or decline result. Clear standalone factual questions, tutoring, arithmetic (including bare expressions), homework solutions, coding requests, live lookups, instructions for operating external services, and external actions are fixed refusals in both modes. External-task refusals refer users to the official service or help centre without task steps or requests for sensitive details. When intent is ambiguous, Saved Chat can use recent turns from the selected conversation to interpret answers and references. A confirmation such as “yes, do it” may inspect recent transcript turns to preserve that boundary; it does not retrieve saved memories or call Gemini. If an external task is mixed with a genuine personal decision or emotional-support request, Buddy handles only that allowed part; stress without an explicit support request receives a fixed empathetic referral. Merely mentioning food, travel, accounts, or another service does not make a request out of scope. Existing mixed planning, reflection, check-ins, emotional support, greetings, and practical/study planning remain in scope.

Allow/mixed requests dispatch to Quick Chat or verified Signed-in Chat according to the selected mode. Invalid requests, clarifications, and Quick Chat requests for saved history dispatch to Invalid Request. Only genuinely ambiguous intent may use one bounded, validated JSON classifier request; it returns intent and confidence only, uses the shared daily budget, and cannot choose an agent, account, saved context, or storage permission. Set `GEMINI_CLASSIFIER_API_KEY` only when a separate key is desired; otherwise the shared Gemini key fallback applies. Timeout, invalid structured output, or low confidence without a clear conversational reference returns a short clarification. Clear fixed refusals, crisis responses, and direct vague follow-ups do not call the classifier.

Quick Chat keeps its full transcript in page/browser memory and sends the latest message separately from up to 12 prior turns (6,000 characters). Older turns are carried in a client-generated extractive summary capped at 2,400 characters; the active topic/plan is capped at 1,000 characters, and language preference is retained separately. On clear recall requests, the client searches older user turns locally and sends up to three excerpts capped at 1,200 characters in a separate field; retrieval makes no provider call. The complete Quick Chat context is cleared by New Chat, leaving Quick Chat, or refreshing. It is PII-checked and never persisted to browser storage, PostgreSQL, memories, or raw audit logs. See [Quick Chat recall and load checks](quick-chat-recall-load-test.md) for backend tests and load-run instructions.

For chat diagnostics, the browser sends one `X-Request-ID` and the same value as Saved Chat's idempotency ID; the backend echoes it, logs it, and stores it in `audit_requests` when that schema exists. `chat_dispatch` logs the request ID, handler entered, intent, reason, and decision outcome; `chat_trace` repeats the selected agent and handler and lists provider operations that actually ran. The same handler label is stored in the existing audit decisions field, so this routing detail needs no migration. Terminal timings identify stages as milliseconds, `skipped`, or `deferred`. Reply/extraction timings include nested provider work, and embedding provider time is part of memory retrieval, so do not sum overlapping stages and provider-call rows. With synchronous Saved Chat, first-conversation title generation and best-effort audit persistence run after the response body is sent, and memory extraction runs in the request. With Redis enabled, the persistence worker runs title generation and memory extraction after committing the exchange. An unavailable database therefore does not delay Quick Chat for audit writes, while Account Memory still requires PostgreSQL for authentication, history, and message persistence. The last successful FastAPI database check recorded `0005_memory_followups`, where audit tables were absent. A later read-only check failed before confirming the database/schema/revision, so verify FastAPI and SQL Shell point to the same database before applying the non-vector `0007_privacy_audit_deletion` migration with approval.

To add pgvector without Docker, install Visual Studio Build Tools with the C++ workload (including the MSVC C++ x64/x86 build tools and a Windows SDK), Git, and the server development headers for the exact PostgreSQL installation. Use the x64 Native Tools Command Prompt matching the installed Visual Studio version, opened as Administrator. These steps follow the [official pgvector Windows instructions](https://github.com/pgvector/pgvector#installation):

```cmd
set "PGROOT=C:\Program Files\PostgreSQL\18"
cd %TEMP%
git clone --branch v0.8.7 https://github.com/pgvector/pgvector.git
cd pgvector
nmake /F Makefile.win
nmake /F Makefile.win install
```

`PGROOT` must match the PostgreSQL 18 server installation used by the running service; do not build for a different major version or architecture. Before building, confirm the matching PostgreSQL server headers and import library exist under `PGROOT\include\server` and `PGROOT\lib\postgres.lib`. After installing the files, verify PostgreSQL can see them:

```powershell
psql -h localhost -p 5432 -U postgres -d buddy_db -c "SELECT name, default_version, installed_version FROM pg_available_extensions WHERE name = 'vector';"
```

Then, from `backend`, run the actual migration using a database role allowed to install the extension and create the migration objects:

```powershell
alembic upgrade 0004_pgvector
alembic current
psql -h localhost -p 5432 -U postgres -d buddy_db -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
psql -h localhost -p 5432 -U postgres -d buddy_db -c "SELECT to_regclass('public.memory_embeddings');"
```

Confirm Alembic reports `0004_pgvector`, the extension query returns a version, and `to_regclass` returns `memory_embeddings`. If `buddy_app` cannot create the extension, have a PostgreSQL administrator install it in `buddy_db`, then rerun the migration with a role that can create the table and indexes in the schema. Only after the migration succeeds, set `PGVECTOR_ENABLED=true` in `backend/.env` and restart the API. Missing server files or permissions make the migration fail and leave Alembic at `0003_memory_metadata`; it does not mark `0004` applied or remove existing schema/data.

Firebase web identifiers are public. Admin credentials, PostgreSQL passwords, and Gemini keys are secrets. Never commit local env files or service-account JSON. Quick Chat calls Gemini but does not persist chat data. Account chat requires valid Firebase, PostgreSQL and Gemini configuration.

## Redis-backed Saved Chat

Saved Chat uses synchronous PostgreSQL by default. Apply the cleanup migration from `backend`. Use the first command for local PostgreSQL without pgvector. Use the second if you also maintain the pgvector branch.

```powershell
python -m alembic upgrade 0009_saved_chat_purges
python -m alembic upgrade head
```

Revision `0009_saved_chat_purges` adds a table for retrying Redis cleanup after a conversation is deleted. It leaves the messages schema intact. Revision `0010_merge_saved_chat` joins the non-vector and pgvector branches.

Start a dedicated Redis instance. This Docker example binds Redis to loopback and gives its append-only file a named volume.

```powershell
docker run -d --name buddy-redis -p 127.0.0.1:6379:6379 -v buddy-redis-data:/data redis:7.4 redis-server --appendonly yes --appendfsync everysec --maxmemory-policy noeviction
```

Add these settings to `backend/.env` in addition to the existing PostgreSQL, Firebase, and Gemini settings.

```dotenv
REDIS_URL=redis://127.0.0.1:6379/0
SAVED_CHAT_REDIS_ENABLED=true
SAVED_CHAT_CONTEXT_TTL_SECONDS=1800
```

From `backend`, run the API and worker in separate terminals using the activated Python environment.

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --reload-dir app --port 8000
```

```powershell
python -m app.services.saved_chat_worker
```

Use the same PostgreSQL database and Redis URL for both processes. Keep the Redis URL in the backend environment. The API caches up to 19 recent messages, with the inactivity timer refreshed on use. Accepted exchanges enter a separate queue without an expiry. The worker writes each exchange to PostgreSQL and then removes the queue entry. While Redis is unavailable, history can show the committed portion and the API falls back to PostgreSQL if it can establish that Redis did not accept the new write. When acceptance cannot be confirmed, the client can retry with its original request ID. Keep the worker running until it drains pending exchanges and deletion cleanup before removing Redis.

Use a private Redis instance with eviction disabled, persistence enabled, and sufficient memory and disk. The example uses AOF with `everysec`, which can lose roughly the last second of Redis-accepted exchanges during a crash, before PostgreSQL commits them. In-memory Redis or RDB snapshots can lose a larger window. AOF `always` reduces the local crash window at a latency cost. A lost volume or failover to a replica missing the write can still lose Redis-only exchanges. Deleted keys may also exist in prior AOF files or backups until those copies are rewritten or expire. [Redis persistence documentation](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)

To run the integration suite, point `DATABASE_URL` at a disposable PostgreSQL database migrated through `0009_saved_chat_purges` and `REDIS_URL` at a dedicated Redis test database. The tests mock Firebase claims and Gemini calls. Set the benchmark flag to print local latency medians.

```powershell
$env:BUDDY_SAVED_CHAT_TESTS = '1'
$env:BUDDY_SAVED_CHAT_BENCHMARK = '1'
python -m unittest discover -s tests -p test_saved_chat_redis.py -v
```
