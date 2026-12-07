import http from "k6/http";
import { check } from "k6";
import { Counter, Trend } from "k6/metrics";

const requestErrors = new Counter("quick_chat_errors");
const rateLimitedRequests = new Counter("quick_chat_rate_limited");
const longContextLatency = new Trend("quick_chat_long_context_latency", true);
const profile = __ENV.PROFILE || "steady";
const baseUrl = (__ENV.BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

function scenariosForProfile() {
  if (profile === "steady") {
    return {
      steady: {
        executor: "constant-arrival-rate",
        rate: Number(__ENV.RATE || 1),
        timeUnit: __ENV.TIME_UNIT || "10s",
        duration: __ENV.DURATION || "60s",
        preAllocatedVUs: 1,
        maxVUs: 2,
      },
    };
  }
  if (profile === "burst") {
    return {
      burst: {
        executor: "ramping-vus",
        startVUs: 1,
        stages: [
          { duration: "2s", target: 3 },
          { duration: "5s", target: 3 },
          { duration: "2s", target: 0 },
        ],
        gracefulRampDown: "0s",
      },
    };
  }
  if (profile === "long-context") {
    return { long_context: { executor: "shared-iterations", vus: 1, iterations: 1 } };
  }
  if (profile === "rate-limit") {
    return {
      rate_limit: {
        executor: "shared-iterations",
        vus: 1,
        iterations: Number(__ENV.RATE_LIMIT_REQUESTS || 7),
      },
    };
  }
  throw new Error(`Unknown PROFILE: ${profile}`);
}

export const options = { scenarios: scenariosForProfile() };

function payloadForProfile() {
  if (profile === "rate-limit") {
    return { mode: "quick", message: "What is 34 + 45?" };
  }
  if (profile === "long-context") {
    const quickHistory = [];
    for (let index = 0; index < 12; index += 1) {
      quickHistory.push({
        role: index % 2 === 0 ? "user" : "assistant",
        content: `${index % 2 === 0 ? "I feel stressed and " : "I hear you. "}${"x".repeat(440)}`,
      });
    }
    return {
      mode: "quick",
      message: "Can we reflect on this and choose one manageable next step?",
      quick_history: quickHistory,
      quick_context_summary: `Earlier context: ${"x".repeat(2170)}`,
      quick_active_topic: `Current topic: ${"x".repeat(870)}`,
      quick_recall_excerpts: [`User turn 3: ${"x".repeat(180)}`],
    };
  }
  return {
    mode: "quick",
    message: "I feel stressed and could use a short check-in.",
  };
}

export default function () {
  const requestId = `quickload-${__VU}-${__ITER}`;
  const response = http.post(
    `${baseUrl}/chat`,
    JSON.stringify(payloadForProfile()),
    {
      headers: {
        "Content-Type": "application/json",
        "X-Request-ID": requestId,
      },
      timeout: "45s",
      tags: { profile },
    },
  );

  let body;
  let hasError = false;
  try {
    body = response.json();
  } catch (_error) {
    hasError = true;
  }
  const limited = body && typeof body.reply === "string"
    && body.reply.startsWith("You've sent too many messages in a minute.");
  if (limited) rateLimitedRequests.add(1);
  if (response.status < 200 || response.status >= 300) hasError = true;
  if (!body || typeof body.reply !== "string") hasError = true;

  check(response, {
    "chat returned a JSON reply": (res) => Boolean(body && typeof body.reply === "string"),
    "chat request succeeded or was rate limited": (res) => res.status >= 200 && res.status < 300,
  });
  if (hasError) requestErrors.add(1);
  if (profile === "long-context") {
    longContextLatency.add(response.timings.duration);
  }
}

export function handleSummary(data) {
  const metrics = data.metrics;
  const report = {
    profile,
    throughput_requests_per_second: metrics.http_reqs ? metrics.http_reqs.rate : 0,
    p95_latency_ms: metrics.http_req_duration
      ? metrics.http_req_duration.values["p(95)"]
      : null,
    rate_limited_requests: metrics.quick_chat_rate_limited
      ? metrics.quick_chat_rate_limited.values.count
      : 0,
    errors: metrics.quick_chat_errors ? metrics.quick_chat_errors.values.count : 0,
    long_context_p95_latency_ms: metrics.quick_chat_long_context_latency
      ? metrics.quick_chat_long_context_latency.values["p(95)"]
      : null,
  };
  return { stdout: `${JSON.stringify(report, null, 2)}\n` };
}
