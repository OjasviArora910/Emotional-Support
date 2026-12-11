# Chat observability

Set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to an OTLP HTTP/protobuf traces URL such as `http://127.0.0.1:4318/v1/traces` in both the backend and Saved Chat worker environments. Alternatively, set `OTEL_EXPORTER_OTLP_ENDPOINT` to the collector base URL. With neither variable set, Buddy does not start an exporter. Both processes report under service name `buddy`.

- `buddy.chat.request` records the mode, routing or reply outcome, HTTP status, and `buddy.response_ms` from the existing response timing. The server-generated request ID and audit row UUID can locate the corresponding diagnostics and audit record. A caller-supplied request ID remains in the existing HTTP and audit paths. Its trace can be found through the audit row UUID.
- Child spans cover routing passes, Saved Chat retrieval, reply prompt assembly, Gemini classification and generation calls, and output validation where those stages run. The provider spans use the audit token counters, latency, and cost estimate. Unknown prices leave cost absent. Update the reply or classifier prompt version when its system instruction changes.
- The Redis exchange carries W3C `traceparent` and internal correlation metadata. The worker span is a child of the request span, and the PostgreSQL transcript transaction is a child of the worker span. `buddy.queue_wait_ms` runs from queue submission to the start of the worker's dequeue attempt and can include Redis submission latency. Worker span duration runs from that attempt through PostgreSQL persistence and post-commit hooks. Queue acknowledgment occurs afterward.
- The spans contain structured operational metadata. Headers, baggage, prompt and reply text, transcripts, account and conversation IDs, credentials, and exception messages or stack traces are excluded. Tracing does not change audit persistence, chat scope, or memory consent.

## Verification commands

Run from `backend` in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:PYTHONPATH = 'tests'
.\.venv\Scripts\python.exe -m unittest -v test_chat_telemetry
.\.venv\Scripts\python.exe -m unittest test_chat_telemetry test_chat_routing test_reply_continuity test_conversation_recall test_gemini_client test_saved_chat_redis test_usage_limits
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

With a dedicated Redis database and a migrated disposable PostgreSQL database configured, run the worker correlation check directly.

```powershell
$env:BUDDY_SAVED_CHAT_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest -v test_saved_chat_redis.SavedChatRedisTests.test_worker_trace_correlates_queued_exchange_and_postgres_commit
```

The local run used Redis emulation because no Redis service was configured. This command runs the same test with a disposable PostgreSQL schema and Redis Lua emulation. It needs a PostgreSQL role that can create schemas. The schema is dropped after the test.

```powershell
.\.venv\Scripts\python.exe -m pip install "fakeredis[lua]>=2.31,<3"
$env:PYTHONPATH = 'tests'
$env:BUDDY_SAVED_CHAT_TESTS = '1'
$env:REDIS_URL = 'redis://127.0.0.1:1/0'
@'
import os
import unittest
from unittest.mock import patch
from uuid import uuid4
from dotenv import load_dotenv
from fakeredis import FakeRedis
from app.db import models, session
from app.db.base import Base
from app.services import saved_chat_cache

load_dotenv(".env")
schema = "buddy_trace_test_" + uuid4().hex
base = session.make_engine()
with base.begin() as db:
    db.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
try:
    with patch.dict(os.environ, {"PGOPTIONS": f"-csearch_path={schema},public"}):
        session.make_engine.cache_clear()
        engine = session.make_engine()
        try:
            tables = [table for table in Base.metadata.sorted_tables if table.name != "memory_embeddings"]
            Base.metadata.create_all(engine, tables=tables)
            with patch.object(saved_chat_cache, "client", return_value=FakeRedis(decode_responses=True)):
                suite = unittest.defaultTestLoader.loadTestsFromName(
                    "test_saved_chat_redis.SavedChatRedisTests.test_worker_trace_correlates_queued_exchange_and_postgres_commit"
                )
                result = unittest.TextTestRunner(verbosity=2).run(suite)
        finally:
            engine.dispose()
            session.make_engine.cache_clear()
finally:
    with base.begin() as db:
        db.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
    base.dispose()
raise SystemExit(not result.wasSuccessful() or bool(result.skipped))
'@ | .\.venv\Scripts\python.exe -
```

The fixed refusal uses local routing. The timeout and classification and generation responses use mocked Gemini HTTP. Tests export spans to memory and check serialized OTLP for synthetic sensitive markers. The Saved Chat check runs the worker against real PostgreSQL and confirms that the two transcript rows first appear after the worker commits. A live Redis server and collector were unavailable.
