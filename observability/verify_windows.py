import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen
from uuid import uuid4

from dotenv import load_dotenv
from fakeredis import FakeRedis
from fastapi.testclient import TestClient

load_dotenv(".env")
from app import main
from app.db import models, session
from app.db.base import Base
from app.services import metrics, saved_chat_cache as cache

root = Path(".venv/observability-tools").resolve()
prometheus = next((root / "prometheus").rglob("prometheus.exe"))
promtool = next((root / "prometheus").rglob("promtool.exe"))
grafana = next((root / "grafana").rglob("grafana.exe"))
configs = Path("../observability").resolve()
dashboard = json.loads((configs / "grafana/dashboards/buddy.json").read_text(encoding="utf-8"))
redis = FakeRedis(decode_responses=True)
client = TestClient(main.app)
flags = subprocess.CREATE_NO_WINDOW

def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]

def fetch(url, body=None):
    request = Request(url, data=json.dumps(body).encode() if body else None,
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=3) as response:
        return json.load(response)

def until(callback):
    for _ in range(80):
        try:
            value = callback()
            if value:
                return value
        except (ConnectionError, OSError):
            pass
        time.sleep(.25)
    raise RuntimeError("Service did not produce the expected data")

def launch(stack, command, logfile, **kwargs):
    log = stack.enter_context(open(logfile, "wb"))
    process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                               creationflags=flags, **kwargs)
    def cleanup():
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
    stack.callback(cleanup)
    return process

class ScrapeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        response = client.get(self.path)
        self.send_response(response.status_code)
        self.send_header("Content-Type", response.headers["Content-Type"])
        self.end_headers()
        self.wfile.write(response.content)

    def log_message(self, *_args):
        pass

base = session.make_engine()
schema = "buddy_metrics_test_" + uuid4().hex
with base.begin() as connection:
    connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
try:
    with ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
        stack.enter_context(patch.dict(os.environ, {
            "BUDDY_METRICS_ENABLED": "true", "BUDDY_SAVED_CHAT_TESTS": "1",
            "BUDDY_WORKER_METRICS_PORT": "0", "BUDDY_WORKER_METRICS_HOST": "127.0.0.1", "REDIS_URL": "redis://127.0.0.1:1/0",
            "SAVED_CHAT_REDIS_ENABLED": "true", "PGOPTIONS": f"-csearch_path={schema},public",
        }))
        stack.enter_context(patch.object(cache, "client", return_value=redis))
        session.make_engine.cache_clear()
        engine = session.make_engine()
        stack.callback(engine.dispose)
        Base.metadata.create_all(engine, tables=[
            table for table in Base.metadata.sorted_tables if table.name != "memory_embeddings"
        ])
        api = ThreadingHTTPServer(("127.0.0.1", 0), ScrapeHandler)
        worker_registry = metrics.REGISTRY.restricted_registry([
            # The test drives both roles in one Python process. Expose only
            # worker-owned counters here so Prometheus does not double-count.
            "buddy_saved_chat_worker_commits_total",
            "buddy_saved_chat_worker_commit_failures_total",
        ])
        with patch.object(metrics, "REGISTRY", worker_registry):
            worker, _ = metrics.start_worker_endpoint()
        for server in (api, worker):
            stack.callback(server.server_close)
            stack.callback(server.shutdown)
        threading.Thread(target=api.serve_forever, daemon=True).start()
        prom_port, grafana_port = port(), port()
        prom_url = f"http://127.0.0.1:{prom_port}"
        grafana_url = f"http://127.0.0.1:{grafana_port}"
        config = folder / "prometheus.yml"
        config.write_text((configs / "prometheus.yml").read_text().replace(
            "host.docker.internal:8000", f"127.0.0.1:{api.server_port}").replace(
            "host.docker.internal:9109", f"127.0.0.1:{worker.server_port}"), encoding="utf-8")
        subprocess.run([str(promtool), "check", "config", str(config)], check=True, creationflags=flags)
        launch(stack, [str(prometheus), f"--config.file={config}",
                       f"--storage.tsdb.path={folder / 'prom-data'}",
                       f"--web.listen-address=127.0.0.1:{prom_port}"], root / "prometheus-recheck.log")
        (folder / "grafana-data").mkdir()
        (folder / "grafana-logs").mkdir()
        dashboard_dir = folder / "dashboards"
        dashboard_dir.mkdir()
        (dashboard_dir / "buddy.json").write_text(json.dumps(dashboard), encoding="utf-8")
        provisioning = folder / "provisioning"
        for name, file, old, replacement in (
            ("datasources", "prometheus.yaml", "http://prometheus:9090", prom_url),
            ("dashboards", "buddy.yaml", "/var/lib/grafana/dashboards", dashboard_dir.as_posix()),
        ):
            target = provisioning / name
            target.mkdir(parents=True)
            contents = (configs / "grafana/provisioning" / name / file).read_text()
            (target / file).write_text(contents.replace(old, replacement), encoding="utf-8")
        grafana_home = grafana.parent.parent
        launch(stack, [str(grafana), "server", "--homepath", str(grafana_home)], root / "grafana-recheck.log", env={
            **os.environ, "GF_SERVER_HTTP_ADDR": "127.0.0.1", "GF_SERVER_HTTP_PORT": str(grafana_port),
            "GF_PATHS_DATA": str(folder / "grafana-data"), "GF_PATHS_LOGS": str(folder / "grafana-logs"),
            "GF_PATHS_PROVISIONING": str(provisioning), "GF_AUTH_ANONYMOUS_ENABLED": "true",
            "GF_ANALYTICS_REPORTING_ENABLED": "false", "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
            "GF_PLUGINS_PREINSTALL_DISABLED": "true",
        })
        observed_dashboard = until(lambda: fetch(grafana_url + "/api/dashboards/uid/buddy-local"))
        assert len(observed_dashboard["dashboard"]["panels"]) == 13

        def suite(*names):
            tests = unittest.defaultTestLoader.loadTestsFromNames(names)
            result = unittest.TextTestRunner().run(tests)
            assert result.wasSuccessful() and not result.skipped

        quick = "test_chat_metrics.ChatMetricsTests.test_chat_outcomes_latency_usage_and_privacy"
        suite(quick, "test_saved_chat_redis.SavedChatRedisTests.test_metrics_retrieval_stall_and_commit_failure")
        redis.zadd(cache.QUEUE, {"synthetic-paused-exchange": time.time_ns() // 1_000})

        def query(expr):
            now = int(time.time() * 1000)
            result = fetch(grafana_url + "/api/ds/query", {"from": str(now - 60000), "to": str(now), "queries": [{
                "refId": "A", "datasource": {"type": "prometheus", "uid": "buddy-prometheus"},
                "expr": expr, "instant": True, "range": False, "intervalMs": 5000, "maxDataPoints": 20,
            }]})["results"]["A"]
            assert result.get("status") == 200, result
            return [(frame["schema"]["fields"][-1].get("labels", {}), frame["data"]["values"][-1][-1])
                    for frame in result.get("frames", [])
                    if frame["data"]["values"] and frame["data"]["values"][-1]]

        def positive_age():
            result = query("buddy_redis_oldest_pending_seconds")
            return result[0][1] if result and result[0][1] > 0 else None

        first_age = until(positive_age)
        suite(quick)
        time.sleep(6)
        last_age = query("buddy_redis_oldest_pending_seconds")[0][1]
        assert last_age > first_age
        assert query("buddy_redis_pending_exchanges")[0][1] == 1
        assert query('buddy_saved_chat_worker_commit_failures_total{job="buddy-worker"}')[0][1] == 1
        assert query('buddy_gemini_unknown_cost_calls_total{job="buddy-api",purpose="chat"}')[0][1] == 2
        for panel in dashboard["panels"]:
            for target in panel.get("targets", []):
                expr = target["expr"].replace("$__rate_interval", "30s")
                print(panel["id"], target["refId"], json.dumps(query(expr)), flush=True)
        print(f"Verified 13 provisioned Grafana panels; pause age {first_age:.3f}->{last_age:.3f}s", flush=True)
finally:
    session.make_engine.cache_clear()
    with base.begin() as connection:
        connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
    base.dispose()




