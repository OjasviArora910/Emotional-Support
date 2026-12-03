# Local development

Use Python 3.11+, Node.js supported by Next.js 16, and local PostgreSQL. From `backend`, create/activate a virtual environment and install `pip install -r requirements.txt`. Copy `.env.example` to `.env`; set a PostgreSQL URL, the Firebase project ID, and Gemini API key. For keyless Firebase Admin authentication, leave `GOOGLE_APPLICATION_CREDENTIALS` blank and follow [Firebase setup](firebase-setup.md) to configure Google ADC. Set the same Firebase project ID in `frontend/.env.local`. The database URL must use `postgresql+psycopg://`.

Check connectivity without displaying credentials using `python scripts/check_database.py`. For the standard local setup, apply the base schema through `0003_memory_metadata` with `alembic upgrade 0003_memory_metadata`, then add the check-in columns with `alembic upgrade 0005_memory_followups` (use `alembic upgrade head` only once pgvector is installed). This supports conversations, manual memory, and user-scoped lexical retrieval without pgvector. Do not use `alembic stamp` to skip a migration. The optional pgvector installation and upgrade path is below. From `backend`, run `.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --reload-dir app --port 8000` so Uvicorn uses the project environment and its declared dependencies. In VS Code, select `backend\.venv\Scripts\python.exe` as the Python interpreter. From `frontend`, install with `npm install`, configure `.env.local` Firebase web identifiers and `NEXT_PUBLIC_API_URL`, then run `npm run dev` and open `http://localhost:3000`.

The optional `0004_pgvector` migration adds semantic embeddings. Without the matching PostgreSQL server extension, apply `0005_memory_followups` and leave `PGVECTOR_ENABLED=false`; the app uses lexical memory retrieval and normal startup does not query the vector table. If the flag is enabled before the extension and migration exist, runtime checks keep vector operations disabled. Once pgvector is installed, run `alembic upgrade head` to apply the optional branch, its merge revision, and current audit/deletion migration, then set `PGVECTOR_ENABLED=true`.

Revision `0007_privacy_audit_deletion` adds audit and durable-deletion schema and branches from `0005_memory_followups`, so it can be applied without pgvector. From `backend`, check the current revision with `alembic current`, then run `alembic upgrade 0007_privacy_audit_deletion` for the non-vector path. This preserves existing rows while adding the deletion marker and tables. Revision `0008_merge_privacy_and_pgvector` joins that branch with `0006_merge_heads`; `alembic upgrade head` applies it and therefore requires the optional pgvector extension. The retention/deletion worker requires `0007` and can be run manually from `backend` with `.venv\Scripts\python.exe -m app.services.retention`; schedule it only after verifying the database and migration state. See [retention and deletion](retention-and-deletion.md) and the [PII policy](week-10-pii-policy.md).

Local usage limits are configurable with `QUICK_CHAT_MESSAGES_PER_MINUTE` (5 per client), `ACCOUNT_CHAT_MESSAGES_PER_MINUTE` (20 per verified account), and `GEMINI_DAILY_CALL_LIMIT` (1,000 calls across chat, title, memory extraction, and embedding). The daily count resets at 00:00 UTC, not on a rolling 24-hour window. These counters are process-local in-memory and **single-worker only**; multiple workers each maintain independent limits. The shared Gemini client is the required path for any future provider operation, including a classifier. Limits add no tables, so no database migration is needed. Audit operation/usage persistence uses the existing audit tables when available; missing usage or an unknown price leaves the estimated cost unknown.

Chat routing evaluates the latest message before conversation-history or memory retrieval and gives every valid request an explicit allow, mixed, clarify, or decline result. Clear standalone factual questions, tutoring, arithmetic (including bare expressions), homework solutions, and coding requests are fixed refusals in both modes; earlier supportive history does not change that scope. If the latest message also makes a genuine planning, reflection, check-in, or emotional-support request, Buddy handles only that allowed part and does not answer the refused task. A number or a mention of maths alone is not a refusal trigger. Greetings, emotional support, reflection, check-ins, and practical/study planning remain in scope.

Allow/mixed requests dispatch to Quick Chat or verified Signed-in Chat according to the selected mode. Invalid requests, clarifications, and Quick Chat requests for saved history dispatch to Invalid Request. Only genuinely ambiguous intent may use one bounded, validated JSON classifier request; it returns intent and confidence only, uses the shared daily budget, and cannot choose an agent, account, saved context, or storage permission. Set `GEMINI_CLASSIFIER_API_KEY` only when a separate key is desired; otherwise the shared Gemini key fallback applies. Timeout, invalid structured output, or low confidence returns a fixed clarification. Clear fixed refusals, crisis responses, and direct vague follow-ups do not call the classifier.

Quick Chat keeps its full transcript in page/browser memory and sends the latest message separately from up to 12 prior turns (6,000 characters). Older turns are carried in a client-generated extractive summary capped at 2,400 characters; the active topic/plan is capped at 1,000 characters, and language preference is retained separately. The complete Quick Chat context is cleared by New Chat, leaving Quick Chat, or refreshing. It is PII-checked and never persisted to browser storage, PostgreSQL, memories, or raw audit logs. The extractive summary makes no provider call.

For chat diagnostics, the browser sends one `X-Request-ID` and the same value as Saved Chat's idempotency ID; the backend echoes it, logs it, and stores it in `audit_requests` when that schema exists. `chat_dispatch` logs the request ID, handler entered, intent, reason, and decision outcome; `chat_trace` repeats the selected agent and handler and lists provider operations that actually ran. The same handler label is stored in the existing audit decisions field, so this routing detail needs no migration. Terminal timings identify stages as milliseconds or `skipped`. Reply/title/extraction timings include nested provider work, and embedding provider time is part of memory retrieval, so do not sum overlapping stages and provider-call rows. All current title generation and memory extraction finishes before the chat route returns; audit persistence follows in middleware but still runs before the HTTP response is sent. The last successful FastAPI database check recorded `0005_memory_followups`, where audit tables were absent. A later read-only check failed before confirming the database/schema/revision, so verify FastAPI and SQL Shell point to the same database before applying the non-vector `0007_privacy_audit_deletion` migration with approval.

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
