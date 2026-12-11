# Buddy

Buddy is an AI companion for talking through everyday stress, reflecting on what's happening, and making manageable plans. Use **Quick Chat** to talk without signing in, or sign in to **Saved Chat** to pick up a conversation later. Buddy responds in English, Hindi, and Hinglish.

> [!NOTE]
> Buddy is an internal testing project. It offers everyday conversation and planning support. Use qualified professionals or local emergency services for clinical or urgent help.

## What Buddy does

| Feature | What to expect |
| --- | --- |
| **Quick Chat** | Start without an account. The transcript stays in the browser tab's page memory and clears when you refresh, start a new chat, or leave Quick Chat. Buddy sends selected context to Gemini to generate replies. |
| **Saved Chat** | Sign in with a verified Firebase account to save conversations and revisit them later. PostgreSQL stores the history. |
| **Optional memory** | Opt in to let Buddy use relevant details across Saved Chats. Review and delete saved memories in settings. |
| **Voice input** | Dictate messages in English or Hindi when your browser supports speech recognition. |
| **Conversation support** | Vent, check in, reflect, or make a practical plan or study schedule. Buddy's scope excludes standalone factual answers, tutoring, homework solutions, coding, and tasks performed in external services. |

## How it works

- **Frontend** uses Next.js, React, and TypeScript for the chat interface, settings, and Firebase sign-in.
- **API** uses FastAPI to check privacy and safety boundaries, route chat requests, assemble relevant context, and call Gemini.
- **Storage** uses PostgreSQL with Alembic migrations. Text search supports memory retrieval by default. Optional pgvector adds embedding-based retrieval, and optional Redis buffers Saved Chat writes for a background worker.

## Run locally

You need Python 3.11+, Node.js 20.9+ and npm, a PostgreSQL database, a Firebase project, and a Gemini API key. Set up the services using the [Firebase setup guide](docs/firebase-setup.md) and [PostgreSQL setup guide](docs/postgresql-setup.md).

### 1. Configure and start the API

From the repository root, open PowerShell and run the following commands.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

If you already have a `backend/.env`, keep it and use [the example](backend/.env.example) to check for missing settings. Set `DATABASE_URL` using the `postgresql+psycopg://` scheme, configure Firebase Admin authentication, and set `GEMINI_API_KEY`. Keep `PGVECTOR_ENABLED=false` and `SAVED_CHAT_REDIS_ENABLED=false` for the standard PostgreSQL setup.

From `backend`, check database connectivity, apply the non-vector migrations, and start the server.

```powershell
.\.venv\Scripts\python.exe scripts/check_database.py
.\.venv\Scripts\python.exe -m alembic upgrade 0009_saved_chat_purges
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --reload-dir app --port 8000
```

On macOS or Linux, use `cp -n .env.example .env` to copy the env template and `.venv/bin/python` to run the virtual environment's Python. See [local development](docs/local-development.md) for Redis and the migration path with pgvector.

### 2. Configure and start the web app

In a second terminal at the repository root, run the following commands. If you already have a `frontend/.env.local`, keep it and check it against [the example](frontend/.env.example).

```powershell
cd frontend
npm ci
if (-not (Test-Path .env.local)) { Copy-Item .env.example .env.local }
```

Fill in the Firebase web app settings from the same Firebase project as the API and keep `NEXT_PUBLIC_API_URL=http://localhost:8000` for local development. On macOS or Linux, use `cp -n .env.example .env.local` for the copy command. Then run `npm run dev` and open [localhost:3000](http://localhost:3000).

## Privacy and credentials

Both chat modes send text to Gemini for inference. Quick Chat does not save its transcript to Buddy's database. Saved Chat stores conversation history, and cross-chat memory requires opt-in. Use fictional data for internal tests. Keep Gemini keys, PostgreSQL passwords, and Firebase Admin credentials on the backend and out of Git. [Security model](docs/security-model.md) · [Retention and deletion](docs/retention-and-deletion.md)

## Tests and project docs

| Topic | Where to start |
| --- | --- |
| Backend tests | From `backend`, run `python -m unittest discover -s tests -v` with the virtual environment active. Use a disposable database for integration tests. |
| Frontend checks | From `frontend`, run `npm run typecheck`, `npm test` and `npm run build`. |
| Safety and reply checks | From `backend`, run `python tests/test_safety_phrases.py` (with `PYTHONPATH=.`) and `python scripts/eval_replies.py` (calls live Gemini and uses quota). |
| Deployment | [Deployment checklist](docs/deployment.md) |
| Testing and evaluation | [Testing guide](docs/testing.md) · [Reply quality review](docs/chat-reply-quality-review.md) |
| Data and memory | [Database schema](docs/database-schema.md) · [Memory engine](docs/memory-engine.md) |
| Authentication and routing | [Authentication flow](docs/authentication-flow.md) · [Defensive architecture](docs/week-10-defensive-architecture.md) |
