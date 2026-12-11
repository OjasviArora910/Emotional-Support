# Quick Chat recall and load checks

## Load checks call live Gemini

There is no mock mode. Every accepted message in a load run is a real Gemini request that uses quota and may cost money. Check your quota first and keep runs short. The automated tests fake only the network and are the free way to check routing, limits and error handling.

From `backend`, start a separate single-worker API on a spare port:

```powershell
$env:BUDDY_ENV = 'local'
$env:BUDDY_LOCAL_QUICK_CHAT_MESSAGES_PER_MINUTE = '30'
$env:QUICK_CHAT_MESSAGES_PER_DAY = '200'
$env:GEMINI_DAILY_CALL_LIMIT = '200'
./.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8100 --no-proxy-headers
```

In a second window:

```powershell
./.venv/Scripts/python.exe -m pip install locust
./.venv/Scripts/python.exe -m locust -f tests/load/locustfile.py --headless --host http://127.0.0.1:8100 --users 1 --spawn-rate 1 --run-time 30s
```

Before spawning users, Locust checks `/health` and sends one Quick Chat probe, which also counts against the limits. Preflight stops with the target, failure category and next action. All simulated users on one machine share the loopback IP, so the per-minute and per-day Quick Chat limits apply to them together.

Responses under load:

| Response | Meaning |
|---|---|
| 429 with `Retry-After` | Per-minute message limit; no Gemini call |
| 429 without `Retry-After` | Daily message limit for this client; no Gemini call |
| 503 `Buddy has reached today's AI usage limit` | Buddy's own daily Gemini budget; no Gemini call |
| 503 `Buddy's AI service is at its usage limit` | Gemini returned 429 |
| 502 | Gemini timed out or failed; the status is in the backend log |

Quick Chat keeps the full transcript only in the open browser page. Recall searches older user turns locally, then sends up to three excerpts in `quick_recall_excerpts` (at most 1,200 characters total) alongside the usual bounded context. It does not make a retrieval/classifier call; a matching recall request uses the normal single reply-generation call. `New Chat`, leaving Quick Chat, and refreshing clear the in-memory transcript. The API validates and PII-checks the separate excerpts, treats them as untrusted context, and never saves them.

## New Chat browser regression

With the configured development frontend running on port 3000, run from `frontend`:

```powershell
npx.cmd playwright install chromium
node --test tests/chat-isolation.test.mjs
```

The browser tests use fixture API responses and a fixture sign-in for Saved Chat. The backend conversation tests separately check the actual Gemini payload and routing.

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

Wait at least 60 seconds between profiles, or use a fresh development server, so earlier requests do not affect the next profile. The rate-limit run sends 14 requests. With the default `QUICK_CHAT_MESSAGES_PER_MINUTE=12` and a fresh bucket, the final two requests should return HTTP 429 with Retry-After. Use `RATE_LIMIT_REQUESTS` to test a different allowance. If you change this limit to test another value, change only the local `backend\.env` and restore it afterward; production settings remain untouched.

Each run prints a JSON summary with `throughput_requests_per_second` (`http_reqs`), overall `p95_latency_ms`, `rate_limited_requests`, and `errors`. The long-context profile also reports `long_context_p95_latency_ms`. Errors count malformed replies or unexpected HTTP responses. HTTP 429 responses with a positive Retry-After are counted separately. Use the steady profile first and keep rates low to control provider cost.

## Inspecting recall data

The full transcript is visible in the Quick Chat message area and held in the page's `quickHistory.current` ref in `frontend\app\chat\page.tsx`; it is not browser-storage or server history. In browser DevTools, select Network → the `POST /chat` request → Payload to inspect the exact `quick_recall_excerpts` selected for that turn. Recent turns, summary, active topic, and recall excerpts are separate request fields.
