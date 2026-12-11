# Local Buddy dashboard

The stack scrapes the Buddy API on port 8000 and the Saved Chat worker on port 9109. Prometheus listens on loopback port 9090 and Grafana on loopback port 3001. The dashboard is provisioned automatically. For manual import, use `observability/grafana/dashboards/buddy.json` with the provisioned Prometheus data source UID `buddy-prometheus`.

## Start the stack

From the repository root, start Prometheus and Grafana.

```powershell
docker compose -f observability/compose.yaml config --quiet
docker compose -f observability/compose.yaml up -d
```

In one terminal, run the API from `backend`.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:BUDDY_METRICS_ENABLED = 'true'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

For Saved Chat, configure a local `REDIS_URL` and `SAVED_CHAT_REDIS_ENABLED=true` for both processes. Start the worker from `backend` in another terminal. Binding the development listeners to `0.0.0.0` lets the containers scrape the host. Use a trusted local network.

```powershell
$env:BUDDY_METRICS_ENABLED = 'true'
$env:BUDDY_WORKER_METRICS_HOST = '0.0.0.0'
.\.venv\Scripts\python.exe -m app.services.saved_chat_worker
```

Open `http://localhost:3001/d/buddy-local`. To see a pause, stop the worker, send a Saved Chat message, and leave the API running through several scrapes. Restart the worker to drain the queue. The API samples the Redis index directly, so it can show a growing oldest age even if the worker scrape is down. The age uses the timestamp in the existing pending index. An unavailable queue reports `buddy_redis_queue_up = 0` and omits pending count and age. An empty, readable queue reports zero for both.

## PromQL

These expressions can be run in Prometheus. The dashboard uses Grafana's rate interval for graphing rates and percentiles. Leave a few scrapes between requests to see rates. Cumulative counters show process totals and reset at process restart.

```promql
sum by (mode) (rate(buddy_chat_requests_total{job="buddy-api"}[1m]))
sum by (mode, outcome, status_class) (buddy_chat_requests_total{job="buddy-api"})
histogram_quantile(0.95, sum by (le, mode) (rate(buddy_chat_response_seconds_bucket{job="buddy-api"}[1m])))
histogram_quantile(0.95, sum by (le, mode, stage) (rate(buddy_chat_stage_seconds_bucket{job="buddy-api"}[1m])))
buddy_redis_pending_exchanges{job="buddy-api"}
buddy_redis_oldest_pending_seconds{job="buddy-api"}
buddy_redis_queue_up{job="buddy-api"}
up{job="buddy-worker"}
sum by (result) (buddy_saved_chat_worker_commits_total{job="buddy-worker"})
buddy_saved_chat_worker_commit_failures_total{job="buddy-worker"}
sum by (source, result) (buddy_retrieval_total{job="buddy-api"})
sum by (purpose, kind) (buddy_gemini_tokens_total)
sum by (purpose, coverage) (buddy_gemini_estimated_cost_usd_total)
sum by (purpose) (buddy_gemini_unknown_cost_calls_total)
```

The latency histograms observe the response path and numeric stage timings it actually recorded. Background title work is outside the HTTP response window. A hit means an attempted lookup returned at least one result. The offline evaluation panel summarizes fictional-case editorial review separately. TTFT is unavailable because Buddy sends complete JSON replies.

Token kinds are the provider's overlapping fields. The estimated cost counter uses the existing audit price table for known rates. The current table is empty, so normal provider calls can accumulate in unknown cost even when token usage is present. The known-cost test injects a synthetic price. Scrapes expose operational labels only.

## Verification commands

Run from `backend`.

```powershell
$env:PYTHONPATH = 'tests'
.\.venv\Scripts\python.exe -m unittest -v test_chat_metrics
.\.venv\Scripts\python.exe -m unittest test_chat_metrics test_chat_telemetry test_chat_routing test_reply_continuity test_conversation_recall test_gemini_client test_saved_chat_redis test_usage_limits
```

With disposable Redis and a migrated disposable PostgreSQL database, run the Saved Chat check.

```powershell
$env:BUDDY_SAVED_CHAT_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest -v test_saved_chat_redis.SavedChatRedisTests.test_metrics_retrieval_stall_and_commit_failure
```

For Redis emulation with PostgreSQL in an isolated schema, use the PowerShell runner in [Chat observability](chat-observability.md) and replace the test name `test_worker_trace_correlates_queued_exchange_and_postgres_commit` with `test_metrics_retrieval_stall_and_commit_failure`.

For the native Windows verification used in this checkout, unpack Prometheus 3.5.0 under `backend/.venv/observability-tools/prometheus` and Grafana 12.1.0 under `backend/.venv/observability-tools/grafana`. From `backend`, run the following with a local PostgreSQL role that can create and drop its own temporary schema.

```powershell
.\.venv\Scripts\python.exe -m pip install "fakeredis[lua]>=2.31,<3"
$env:PYTHONPATH = '.;tests'
.\.venv\Scripts\python.exe ../observability/verify_windows.py
```

The smoke check starts both native services on loopback, validates the Prometheus configuration, checks Grafana provisioning, and executes the panels' PromQL through Grafana. It uses real PostgreSQL retrieval and commits with synthetic rows, Redis emulation, and mocked Gemini. It pauses consumption in the integration test and holds a separate synthetic pending entry across two live scrapes.
