# Quick Chat recall and load checks

Quick Chat keeps the full transcript only in the open browser page. Recall searches older user turns locally, then sends up to three excerpts in `quick_recall_excerpts` (at most 1,200 characters total) alongside the usual bounded context. It does not make a retrieval/classifier call; a matching recall request uses the normal single reply-generation call. `New Chat`, leaving Quick Chat, and refreshing clear the in-memory transcript. The API validates and PII-checks the separate excerpts, treats them as untrusted context, and never saves them.

## Backend tests on Windows

From `buddy-starter\backend`, run the focused recall tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_chat_routing.py -k quick_chat_recall -v
```

These tests use FastAPI's test client and fake database, and mock `_gemini`; they need no Gemini key, database service, or network access. They cover an old detail supplied at a message-300 request, no match, an empty post-reset request, PII masking/blocking, and out-of-scope requests. Run the complete backend suite with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Small local load run

Install k6 for Windows and confirm `k6 version`. Start the local API from `backend` with the project venv:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --reload-dir app --port 8000
```

For provider-backed runs, configure a development-only `GEMINI_CHAT_API_KEY` (or `GEMINI_API_KEY`) in `backend\.env`, keep `GEMINI_DAILY_CALL_LIMIT` low, and start with the steady profile. Do not copy test settings into production. `steady`, `burst`, and `long-context` each invoke the configured provider for allowed messages. The `rate-limit` profile uses a fixed out-of-scope arithmetic prompt, so it checks the configured per-client limit without making Gemini calls. The default steady profile sends one request every ten seconds for one minute.

Run profiles separately from the repository root; the API's rate bucket is per client and retains requests for one minute:

```powershell
k6 run -e BASE_URL=http://127.0.0.1:8000 -e PROFILE=steady buddy-starter\backend\tests\load\quick_chat.js
k6 run -e BASE_URL=http://127.0.0.1:8000 -e PROFILE=burst buddy-starter\backend\tests\load\quick_chat.js
k6 run -e BASE_URL=http://127.0.0.1:8000 -e PROFILE=long-context buddy-starter\backend\tests\load\quick_chat.js
k6 run -e BASE_URL=http://127.0.0.1:8000 -e PROFILE=rate-limit buddy-starter\backend\tests\load\quick_chat.js
```

Wait at least 60 seconds between profiles, or use a fresh development server, so earlier requests do not affect the next profile. The rate-limit run sends seven requests; with the default `QUICK_CHAT_MESSAGES_PER_MINUTE=5`, expect at least two fixed rate-limit replies. If you change this limit to test another value, change only the local `backend\.env` and restore it afterward; production settings remain untouched.

Each run prints a JSON summary with `throughput_requests_per_second` (`http_reqs`), overall `p95_latency_ms`, `rate_limited_requests`, and `errors`. The long-context profile also reports `long_context_p95_latency_ms`. Errors count malformed replies or non-2xx responses; fixed rate-limit replies are counted separately and are not errors. Use the steady profile first and keep rates low to control provider cost.

## Inspecting recall data

The full transcript is visible in the Quick Chat message area and held in the page's `quickHistory.current` ref in `frontend\app\chat\page.tsx`; it is not browser-storage or server history. In browser DevTools, select Network → the `POST /chat` request → Payload to inspect the exact `quick_recall_excerpts` selected for that turn. Recent turns, summary, active topic, and recall excerpts are separate request fields.
