import errno
import socket
from urllib.parse import urlsplit

from locust import HttpUser, between, events, task
from locust.clients import HttpSession
from locust.event import EventHook
from requests.exceptions import InvalidSchema, InvalidURL, RequestException


DEFAULT_TARGET = "http://127.0.0.1:8000"
CHAT_PAYLOAD = {"mode": "quick", "message": "I feel overwhelmed. Help me plan my evening."}
CHAT_TIMEOUT = 40
PROVIDER_DAILY_LIMIT_DETAIL = "Buddy has reached today's AI usage limit. Please try again after 00:00 UTC."


class TransportFailure(Exception):
    """Keep the original exception attached and report only a safe category."""

    def __init__(self, original):
        self.__cause__ = original
        category = type(original).__name__ if isinstance(original, RequestException) else "RequestError"
        code = socket_error_code(original)
        if code in {errno.ECONNREFUSED, 10061}:
            reason = "connection refused, "
        elif code in {errno.ETIMEDOUT, 10060}:
            reason = "timeout, "
        else:
            reason = ""
        super().__init__(f"{category} ({reason}socket error {code})" if code is not None else category)


def socket_error_code(original):
    # requests and urllib3 can each wrap the underlying OSError.
    pending = [original]
    seen = set()
    while pending:
        error = pending.pop()
        if not isinstance(error, BaseException) or id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, OSError):
            code = getattr(error, "winerror", None) or error.errno
            if isinstance(code, int):
                return code
        pending.extend((error.__context__, error.__cause__, getattr(error, "reason", None), *error.args))
    return None


def post_quick_chat(client):
    return client.post("/chat", json=CHAT_PAYLOAD, name="Quick Chat", timeout=CHAT_TIMEOUT, catch_response=True)


def chat_failure(response):
    if response.status_code == 0:
        # Locust 2.48 stores the requests exception on the response, even when no HTTP reply arrived.
        return TransportFailure(response.error)
    if response.status_code == 429:
        return "rate_limited (HTTP 429)"
    if response.status_code == 503:
        try:
            if response.json().get("detail") == PROVIDER_DAILY_LIMIT_DETAIL:
                return "provider_daily_limit (HTTP 503)"
        except (ValueError, AttributeError):
            pass
    if response.status_code != 200:
        return f"HTTP {response.status_code}"
    try:
        reply = response.json().get("reply")
    except (ValueError, AttributeError):
        return "invalid_response_body"
    if not isinstance(reply, str) or not reply.strip():
        return "missing_reply"
    if "too many messages" in reply.lower():
        return "rate_limited (legacy reply)"
    return None


@events.init.add_listener
def preflight(environment, web_ui, **_):
    target = (environment.host or DEFAULT_TARGET).rstrip("/")
    try:
        parsed = urlsplit(target)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
            raise ValueError
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        origin = f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port is not None else "")
    except ValueError:
        raise SystemExit("Buddy preflight: invalid API URL. Set --host to a valid HTTP(S) API base URL.") from None
    environment.host = target

    # Omit embedded credentials and any path values from printed URLs.
    display_target = origin + ("/…" if parsed.path else "")

    def fail(path, reason, action):
        raise SystemExit(f"Buddy preflight failed for {display_target}{path} [{reason}]. {action}")

    # Locust initializes the dashboard with delayed_start before firing this hook.
    if web_ui is not None:
        with socket.socket() as probe:
            try:
                probe.bind((web_ui.host, web_ui.port))
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048:
                    fail("", f"dashboard port {web_ui.port} is in use", "Use --web-port 8091 or --headless and keep --host pointed at Buddy.")
                fail("", f"dashboard socket error {socket_error_code(exc)}", "Choose another --web-port or use --headless.")

    # Use the same client, headers and payload as a Locust user, with separate statistics.
    with HttpSession(target, EventHook(), user=None) as client:
        try:
            health_response = client.get("/health", timeout=5, catch_response=True)
        except (InvalidSchema, InvalidURL):
            fail("/health", "invalid API URL", "Set --host to a valid HTTP(S) API base URL.")
        with health_response as response:
            if response.status_code == 0:
                fail("/health", TransportFailure(response.error), "Start Buddy FastAPI and check that --host matches its listening address.")
            if response.status_code != 200:
                fail("/health", f"HTTP {response.status_code}", "Check that --host points to the Buddy API.")
            try:
                health = response.json()
            except ValueError:
                health = None
            if (
                not isinstance(health, dict)
                or health.get("status") != "ok"
                or health.get("mode") != "internal-prototype"
            ):
                fail("/health", "invalid Buddy health response", "Check the API URL and start the Buddy FastAPI server.")
        with post_quick_chat(client) as response:
            if failure := chat_failure(response):
                action = (
                    "Wait for the message or provider limit to clear and rerun."
                    if str(failure).startswith(("rate_limited", "provider_daily_limit"))
                    else "Check the Buddy backend logs for this request and rerun."
                )
                fail("/chat", failure, action)
    print(f"Buddy preflight passed for {display_target}: healthy API, usable Quick Chat reply.", flush=True)


class BuddyUser(HttpUser):
    wait_time = between(8, 12)

    @task
    def quick_chat(self):
        with post_quick_chat(self.client) as response:
            if failure := chat_failure(response):
                response.failure(failure)
