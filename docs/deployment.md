# Deployment checklist

## Required settings
- Do **not** set `BUDDY_ENV=local`. It allows any localhost origin.
- `GEMINI_API_KEY` (or the purpose-specific keys) in the backend environment only. Never in a
  `NEXT_PUBLIC_` variable. The API container needs the operating system's CA certificates.
- `GEMINI_DAILY_CALL_LIMIT`: set it at or below your Gemini project's own quota, and set a budget
  alert in Google Cloud. `QUICK_CHAT_MESSAGES_PER_DAY` and `ACCOUNT_CHAT_MESSAGES_PER_DAY` cap one caller.
- `CORS_ORIGINS`: the exact frontend origin(s).
- `NEXT_PUBLIC_API_URL`: the public API URL, set before `npm run build`.
- `FORWARDED_ALLOW_IPS`: the address(es) of your reverse proxy or load balancer. Uvicorn then
  reads the real client IP from `X-Forwarded-For`. Without it, all Quick Chat visitors share one
  per-minute limit. Never use `*` if clients can reach Uvicorn directly.

## Rate limits and scaling
Without `RATE_LIMIT_REDIS_URL`, message limits and daily Gemini counts are held in memory: run one
Uvicorn worker and one instance, and expect counts to reset on restart. Set it to share them between
processes, including the Saved Chat worker. If that Redis is unreachable, each process falls back to
its own counters.

Per-IP limits do not stop an attacker with many addresses. The signed-out share of the daily budget
bounds that damage; add bot protection (for example a CAPTCHA or your CDN's rate limiting) if Quick
Chat is public.

## Streaming
Replies stream as `application/x-ndjson`. Turn off response buffering for `/chat` in any proxy, or
users will see the whole reply at once.

## Database
- Without pgvector: `alembic upgrade 0009_saved_chat_purges`. With pgvector: `alembic upgrade head`.
- The app sets `lock_timeout` as a connection option. A transaction-pooling proxy may reject
  startup options; check yours.

## Before real users
- Have a clinician review the self-harm patterns in `backend/app/services/crisis.py` and the phrase
  set in `backend/tests/fixtures/safety_phrases.json`. They are keyword rules and will miss phrasings.
- Re-check every number in `frontend/lib/supportResources.ts` against its official source.
- Have a native speaker review `frontend/lib/translations.hi.ts`.
- Run `python scripts/eval_replies.py` (calls live Gemini) and read the replies.
- Test email sign-in, Google sign-in and account deletion by hand.
