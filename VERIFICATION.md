# Local verification — 29 December 2026

Implemented and started `headroom-pii-gateway-1` on **127.0.0.1:8788**.
Docker health is `healthy`; `/pii/ready` returns HTTP 200 with
`pii_installed: true`, `memory_enabled: true` and `ccr_enabled: true`. Startup logs
confirm Memory initialized with the `encrypted-redis` backend and CCR enabled
with tool injection and response handling. The gateway reaches the existing
LiteLLM `/health/liveliness` endpoint with HTTP 200. Local Kompress reports
`enabled: true`, `ready: true`, `backend: onnx` and `detail: loaded` in `/health`.
Both authenticated Redis services are healthy; `state-redis` answers `PONG`. Model preparation
exits successfully and the ONNX assets persist in `headroom-pii-models`.

## Executed checks

- 130 unit tests passed; Ruff lint and formatting checks passed.
- Public operational routing preserves native liveness/readiness status codes
  and Prometheus output without a gateway token; inference keeps authentication.
  The combined healthcheck fails when either Headroom or PII readiness fails.
- Live host requests without credentials returned HTTP 200 from `/livez`,
  `/readyz`, `/health`, `/pii/ready` and `/metrics`; unauthenticated chat returned
  HTTP 401. `/metrics` advertised `text/plain; version=0.0.4` and all three token
  totals. Synthetic chat traffic increased native input/output counters through
  the real Headroom handlers, independently of optional telemetry.
- Presidio API audit logs include only request ID, purpose, endpoint and status.
  Tests cover successful calls, HTTP failures and transport failures without
  exposing bodies, keys or exception details. Chat responses expose the matching
  `x-headroom-pii-request-id`; readiness calls have a separate purpose label.
- Built the extension image on `ghcr.io/headroomlabs-ai/headroom:0.44.0`, local
  base image digest `sha256:10ef5f71c4cae3a02ca28107dfcf379aa73314ff26544c1f9988140e71f732f4`.
- The installed package's `pii` entry point was discovered by the actual Headroom
  app factory. Authentication and request-body limits precede PII middleware.
- Actual Headroom `TransformPipeline.apply` received aliases, with no original
  detected email. A local HTTP upstream independently asserted the same condition.
- Both chat route aliases passed. Nonstreaming JSON, buffered SSE with split
  aliases, and both JSON/SSE function tool arguments restored correctly through
  the actual Headroom handlers and running Presidio services.
- Upstream received the synthetic LiteLLM credential and did not receive the
  gateway token. A remote client without gateway authentication was rejected
  before Presidio processing.
- A simulated Presidio outage returned 503 without reaching the upstream.
  Unsupported inference routes were blocked. Missing extension discovery,
  extension installation errors and unavailable Presidio blocked guarded startup.
- Real local ONNX Kompress inference reduced a synthetic sample from **620 to
  392 tokens**, using cached model files and no model-provider request.
- Live Redis response-cache hits rebound templates to fresh request aliases and
  restored the correct original PII without another upstream request.
- Changed PII values and provider credentials produced distinct cache entries.
  Concurrent cache hits for Alice and Bob restored their respective values.
- Cached response bodies contained no restored synthetic email values. Each
  payload had a Redis TTL; an expiry test caused a fresh upstream request.
- Independently exercised all four Memory/CCR switch combinations with native
  Headroom handlers. Memory saved and recalled PII across requests and app
  recreation, while a different caller credential could not read it.
- Explicit memory tool mode, native update/delete operations and buffered SSE
  were verified against the real local ONNX embedder, Redis and Presidio.
- A lossy tool-output compression emitted a CCR marker. Native retrieval executed
  an internal continuation, restored PII and redeemed the marker on a later
  request in the same owner/session. Another caller/session could not redeem it.
- Persistent Memory/CCR records were encrypted and had positive Redis TTLs.
  A simulated memory-store failure blocked the upstream and returned 503 even
  though Headroom's optional-memory path caught the backend exception.

`scripts/verify-local.sh` reproduces live checks using synthetic data and a local
HTTP upstream, running Presidio/Redis and the local ONNX Kompress model. Model
preparation may download public model assets when the cache is empty. The HTTP
guard inside inference verification rejects nonlocal destinations. The script
does not invoke a model provider or require the user's LiteLLM API key.

## Scope and remaining validation

This is a local PoC for text OpenAI chat completions. Live token streaming is
buffered until the entire response can be validated and restored. Other provider
APIs and multimodal inputs are deliberately rejected.

Redis behavior is covered by unit tests and live Redis checks. No real LLM
inference, AgentScope session, load test, recognizer accuracy evaluation or GKE
deployment was performed. The Kubernetes manifest is a template requiring
cluster-specific Redis URLs, labels, service names and model provisioning/policy
review. The existing ports 4000 and 8787 remain reachable as before; production
bypass prevention requires network enforcement.

Presidio detection can miss PII. Fail-closed operation means detected data never
proceeds after protection failures; it is not a guarantee that every possible
PII value will be recognized.

The gateway token and generated Redis password are stored in the ignored `.env`
file with mode 0600. Compose uses Redis DB 0 for encrypted alias records and DB 1
for protected response templates, with a default response TTL of 3600 seconds.
Memory and CCR use a separate persistent `state-redis` service and stable
`PII_STATE_KEY`. With either feature on, response caching deliberately bypasses
mutable state; disable both features to resume response-cache hits.
Use `X-Headroom-Proxy-Token` for that token and `Authorization: Bearer <LiteLLM key>`
for the existing LiteLLM credential. See [README.md](README.md) for client setup.
