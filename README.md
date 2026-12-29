# Headroom PII extension

A separate Python package using Headroom's `headroom.proxy_extension` contract.
No Headroom source changes. Tested against **Headroom 0.44.0**, including its real
app factory, middleware ordering and extension discovery.

```text
AgentScope / OpenAI client → protected Headroom :8788 → LiteLLM :4000 → model
                                  ↕
                         Presidio analyzer + anonymizer
```

Detected PII is encrypted by the existing Presidio anonymizer. Only random
`[[PII:<32 hex digits>]]` aliases enter Headroom compression and LiteLLM. Response
restoration uses the request's own alias capabilities and a fresh encryption key.
Unknown aliases remain untouched. Known aliases that cannot be decrypted or do
not match the original value cause HTTP 503 before any response body is delivered.

## Run with the existing Docker stack

The default Compose networks match the locally discovered networks:
`litellm-tev-stack_default` and `pii-redactor_default`. The existing containers
are reused without restarting or modifying them. Port 8788 leaves the existing
unprotected Headroom on port 8787 intact.

Compose also carries over the existing stack's `OPENSSL_armcap=0` setting for
this Apple Silicon Docker host. Without it the base image's native cryptography
import terminates with SIGILL here. This selects portable CPU dispatch; it does
not change the encryption algorithm. See [OpenSSL's CPU capability
documentation](https://docs.openssl.org/master/man3/OPENSSL_armcap/).

```sh
cp .env.example .env
# Replace HEADROOM_PROXY_TOKEN with a random gateway credential.
docker compose up --build -d
docker compose ps
```

Set both `HEADROOM_PROXY_TOKEN` and `REDIS_PASSWORD` to separate random URL-safe
secrets in `.env`. Compose starts an authenticated Redis service on an internal
network with no published port, and a `model-cache` preparation service. The
preparation service downloads Kompress's pinned ONNX model and ModernBERT
tokenizer when missing, then exits successfully. Model assets live in the
`headroom-pii-models` volume and survive container recreation. First preparation
can take several minutes; subsequent starts reuse the files.

Kompress is enabled with the local ONNX CPU backend and background warmup. The
gateway continues to use Headroom offline mode: model downloads occur only in
the preparation service, which receives no user prompts or provider keys.
`Kompress: DEFERRED` during startup means background warmup is pending; the later
`Kompress: warmed ... (backend onnx)` message and `/health` component check confirm
that the model is loaded. A PyTorch-not-installed notice is expected: ONNX runs
the model and Transformers supplies the tokenizer.

The image uses the **guarded `headroom-pii` launcher**. It validates settings,
requires exactly one installed PII middleware, and runs a synthetic detection /
encryption / decryption probe before completing ASGI startup. Headroom's normal
CLI alone can start after skipping a broken extension, so use this launcher for
mandatory protection. Docker healthchecks use `/pii/ready`, which repeats the
round-trip probe and checks optional Redis access. Failed healthchecks mark the
container unhealthy; Docker does not automatically restart unhealthy containers.
Every inference request independently enforces protection.

Send the existing LiteLLM API key in `Authorization`, plus the gateway token in
Headroom's `X-Headroom-Proxy-Token` header.
The local integration test verifies this credential separation on 0.44.0.

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8788/v1",
    api_key=os.environ["LITELLM_API_KEY"],
    default_headers={"X-Headroom-Proxy-Token": os.environ["HEADROOM_PROXY_TOKEN"]},
)
response = client.chat.completions.create(
    model="your-existing-litellm-model",
    messages=[{"role": "user", "content": "My email is alice@example.com. Repeat it."}],
)
print(response.choices[0].message.content)
```

For AgentScope, point its OpenAI-compatible model client to the same base URL
and supply the same credentials. Do not use ports 4000 or 8787 for protected traffic.

## Supported behavior and boundaries

- `POST /v1/chat/completions` and `/chat/completions`: text messages, text-only
  content parts, system/developer messages, function tool definitions, tool
  results, historical tool-call JSON arguments, and JSON responses.
- Streaming uses **bounded full-response buffering**. SSE is parsed, per-choice
  text and per-tool argument fragments are assembled, aliases restored, and the
  result delivered as SSE. Split aliases and UTF-8 network chunks work; clients
  receive no incremental tokens while the model is generating. A missing
  `[DONE]`, malformed stream or decryption failure blocks the entire response.
- Tool arguments are parsed as JSON before restoration, preserving quotes,
  backslashes and newlines. JSON keys or protocol identifiers detected as PII
  are rejected rather than renamed. Model identifiers select LiteLLM routes
  and must not contain application data.
- Other routes, query strings, WebSockets, multimodal parts, legacy function
  calls and unsupported top-level parameters are blocked. Public operational
  routes are `/health`, `/livez`, `/readyz`, `/pii/ready` and `/metrics`.
  Use an independently
  secured operator path for Headroom's dashboard and administration.
- Only `Authorization` and JSON transport headers reach Headroom's handlers;
  arbitrary caller headers are dropped. Response headers are rebuilt. Upstream
  error bodies are replaced with fixed errors because they may echo prompts.
- HTTP 400: invalid/unsupported input; 404: unsupported route; 413: body limit;
  415: wrong content type/encoding; 502: upstream error; 503: protection or
  response validation failure. There is no fail-open switch.
- Plaintext exists in the client's request, gateway memory and Presidio. Presidio
  detection is probabilistic: undetected PII can still reach the model. Tune
  recognizers, language and thresholds with representative data before deployment.
- Aliases are request scoped. Clients send normal conversation history on every
  request. Compression can remove or mutate aliases; only exact surviving aliases
  restore. Usage counts describe the protected upstream representation.
- Redis response caching is enabled for requests with both state features off.
  Memory and CCR have independent switches described below. When either is on,
  responses report `X-Headroom-Cache: BYPASS` to avoid stale answers from changing
  memory or retrieval state. Kompress and local compression routing stay enabled.
  Offline mode blocks remote compression and telemetry.
- Kompress follows Headroom's normal routing rules. Short inputs and recent user
  messages in the default coding profile can remain untouched; enabling the
  model does not force every message through lossy compression.

## Redis alias storage and response caching

Compose uses Redis DB **0** for encrypted aliases and DB **1** for response
caching. `PII_REDIS_URL` and `PII_CACHE_REDIS_URL` can override those destinations.
The bundled Redis uses authentication, append-only persistence and a persistent
data volume, with a 512 MiB memory cap and LRU eviction. A missing or evicted alias
record blocks restoration; it never silently restores an incorrect value.

Alias records hold encrypted entity values and keyed integrity digests under an
unpredictable request ID. Decryption keys stay in request memory. Restoring an
alias requires membership in the current request's map and an identical Redis
record. Records are deleted after completion; an atomic TTL handles crashes.

Headroom 0.44.0's built-in proxy response cache is in memory. This extension
installs a Redis adapter through the existing proxy extension contract. The
adapter targets the proxy cache interface in 0.44.0; revalidate that interface
before upgrading Headroom. It stores protected response templates **before** PII
restoration. Cache hits rebind
template slots to the current request's fresh aliases and encryption context.
Keys include keyed fingerprints of detected entity values, the full validated
request, Headroom's credential/principal partition, the upstream destination and
PII policy. Repeating Alice's request can hit the cache; changing the PII value
to Bob's or changing the caller credential produces a different cache key.
Original PII values, provider credentials and per-request decryption keys are
not stored as cache keys or template bindings.

Responses have a configurable TTL and bounded entry count. Streaming responses
and responses containing active tool calls are not cached, following Headroom's
own cache eligibility policy. The response header `X-Headroom-Cache` reports
`HIT`, `MISS`, `BYPASS` or `DISABLED`. Set `PII_RESPONSE_CACHE_ENABLED=0` to disable
response caching while retaining encrypted alias storage in Redis.

The cache key secret defaults to the gateway token; `PII_CACHE_KEY` can set a
separate stable secret. Rotating that secret makes old cache entries unreachable
until they expire. Redis alias-storage outages block requests, including those
without PII. Use authenticated TLS Redis and service-level access restrictions
outside this local Compose setup.

## Optional Memory and CCR

Set these independently in `.env`, then recreate the services:

```dotenv
HEADROOM_MEMORY_ENABLED=1
HEADROOM_CCR_ENABLED=1
```

```sh
docker compose up -d --build
```

Either value can be `0` to disable that feature. Defaults in `.env.example` are
both `0`. Disabled features do not read or delete their retained state. The next
startup honors the switches; these are not live runtime toggles.

Both features require a stable `PII_STATE_KEY`. Generate it once for a new
deployment and save it in `.env` or your secret manager:

```sh
python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
```

Keep that key with backups of the state volume. Changing it without migrating
the data makes retained state unreadable. A deployment key check rejects an
unexpected key change during readiness/startup. Keep the same key and namespace
on replicas that share state.

Compose adds **`state-redis`**, an authenticated Redis service with a separate
`state-data` volume, append-only persistence and `noeviction` policy. It has no
published port. This separates durable memory/CCR data from the response cache's
LRU eviction. Memory bodies, embeddings and CCR originals are encrypted with
Fernet before Redis receives them. Metadata indexes contain opaque record keys
and expiry times. `PII_STATE_REDIS_URL` supports an external Redis instead.

**Memory:** Headroom's native `memory_save`, `memory_search`, `memory_update`,
`memory_delete` and `memory_list` tools use an encrypted Redis backend. Local
ONNX embeddings provide bounded cosine-similarity search. The preparation service
caches the embedding model when Memory is enabled. `HEADROOM_MEMORY_MODE=auto_tail`
injects relevant facts into the latest user message; `tool` retrieves facts only
when the model calls `memory_search`. The model must support OpenAI function calls.
The gateway supplies the memory definitions and executes the internal tool loop.
These function names are reserved when Memory is on.

Memory is scoped to possession of the provider Bearer credential, across sessions.
Distinct LiteLLM keys have separate memory; a shared key shares memory. An
untrusted `X-Headroom-User-Id` does not select a different owner. Give callers
distinct credentials when they need isolation. Default retention is 30 days,
with at most 1000 memories per credential. Updates retain the original expiry;
delete removes the encrypted record. This backend provides semantic fact storage,
not Graphiti's graph traversal or Headroom's full SQLite graph/version-history APIs.

**CCR:** Headroom compresses eligible tool output, writes an encrypted original,
injects `headroom_retrieve` when appropriate, and executes retrieval/continuation
internally. Default retention is 1800 seconds and the loop is bounded to 3 rounds.
For retrieval across HTTP requests, send the same session identifier:

```text
X-Headroom-Session-Id: your-opaque-session-id
```

Session IDs accept 1–128 ASCII letters, digits, `_` or `-`. Both the provider
credential and session must match to redeem a marker. With no header, CCR is
scoped to one HTTP request. Hashes are capabilities only inside that owner/session;
knowing another caller's marker does not grant access. Native compression replay
is separately isolated per HTTP request so old random PII aliases are not replayed.
Lossless compaction and small inputs may not create a CCR marker.

Persistent encrypted bundles retain source values instead of dead request aliases.
Loaded facts and retrieved originals are analyzed again at the outbound HTTP
boundary and assigned fresh request-scoped aliases before reaching LiteLLM. This
guard also covers internal continuation calls and newly generated memory content.
Failures block the request even when native Headroom catches a state exception.
Initialization fails if enabled storage or the local memory embedder is unavailable.

When either feature is enabled, a client SSE request runs through Headroom's
nonstreaming internal tool loop and is returned as buffered OpenAI SSE. Internal
tool calls that remain unresolved produce an error instead of being delegated
to the client. Application tool calls remain client-owned; models should resolve
internal memory/retrieval steps separately from application tool execution.

The existing response cache remains configured but is bypassed for stateful
requests. Disable both features to resume response-cache hits. `/pii/ready`
reports `memory_enabled` and `ccr_enabled`, and checks encrypted state storage.
See [CURL.md](CURL.md) and `scripts/verify_state.py` for verification.

## Health probes and Prometheus metrics

| GET endpoint | Purpose | Authentication |
| --- | --- | --- |
| `/livez` | Native Headroom process/event-loop liveness | Public |
| `/readyz` | Native Headroom component readiness; 200 or 503 | Public |
| `/health` | Aggregate health; inspect JSON, as HTTP 200 can include degraded checks | Public |
| `/pii/ready` | Presidio detection/encryption/decryption plus configured Redis/state checks | Public |
| `/metrics` | Native Prometheus text format | Public |

The guarded launcher installs an outer middleware for exactly these operational
paths. It invokes Headroom's native handlers while keeping chat behind its full
authentication stack. Unsupported methods and query parameters on these public
paths return 404. Docker's healthcheck requires **both** `/readyz` and `/pii/ready`
to pass within a shared timeout. The Kubernetes example uses `/livez` for liveness
and the same combined check for startup/readiness.

`HEADROOM_METRICS_ENABLED=1` is the extension's switch for exposing `/metrics`
(default on); set it to `0` and recreate the gateway to disable exposure.
Headroom's in-process Prometheus counters work independently of its optional
telemetry and OTLP exporters. Offline mode remains enabled.

```sh
curl -i http://127.0.0.1:8788/livez
curl -i http://127.0.0.1:8788/readyz
curl -sS http://127.0.0.1:8788/metrics
```

Token counters include:

- `headroom_tokens_input_total`: input tokens accounted for by Headroom.
- `headroom_tokens_output_total`: output tokens reported by the provider, or
  estimated when usage is missing.
- `headroom_tokens_saved_total`: input tokens saved by compression.

These are per-process totals and reset at restart; a Prometheus server provides
time-series storage across scrapes. They are zero until traffic is processed.
For output tokens per second, query `rate(headroom_tokens_output_total[5m])`;
for output tokens over an hour, use `increase(headroom_tokens_output_total[1h])`.
An unauthenticated scrape configuration is in
[deploy/prometheus.example.yml](deploy/prometheus.example.yml). No separate
exporter or database is required to serve the metrics endpoint.

Verified against installed Headroom 0.44.0 and the upstream
[health endpoint documentation](https://github.com/headroomlabs-ai/headroom/blob/main/wiki/proxy.md#api-endpoints)
and [metrics documentation](https://docs.headroomlabs.ai/docs/metrics).

## Configuration

| Variable | Default |
| --- | --- |
| `PRESIDIO_ANALYZER_URL` | `http://127.0.0.1:5002` |
| `PRESIDIO_ANONYMIZER_URL` | `http://127.0.0.1:5001` |
| `LITELLM_BASE_URL` | `http://127.0.0.1:4000` (no `/v1` suffix) |
| `HEADROOM_PII_HOST`, `HEADROOM_PII_PORT` | `127.0.0.1`, `8788` |
| `HEADROOM_PROXY_TOKEN` | required for non-loopback container bind |
| `PII_LANGUAGE`, `PII_SCORE_THRESHOLD` | `en`, `0.35` |
| `PII_TIMEOUT_SECONDS` | `10` per dependency operation |
| `PII_REQUEST_TIMEOUT_SECONDS` | `300` total request |
| `PII_MAX_BODY_BYTES`, `PII_MAX_RESPONSE_BYTES` | 1 MiB, 4 MiB |
| `PII_MAX_STRINGS`, `PII_MAX_ENTITIES` | `512`, `256` |
| `PII_REDIS_URL`, `PII_ALIAS_TTL_SECONDS` | unset, `600` |
| `PII_CACHE_REDIS_URL` | alias Redis URL if unset; Compose uses Redis DB 1 |
| `PII_RESPONSE_CACHE_ENABLED` | `1` (active when Redis is configured) |
| `PII_CACHE_TTL_SECONDS`, `PII_CACHE_MAX_ENTRIES` | `3600`, `1000` |
| `PII_CACHE_KEY` | derived from `HEADROOM_PROXY_TOKEN` when unset |
| `PII_CACHE_NAMESPACE` | `pii` |
| `HF_HOME` | Compose: `/var/cache/headroom/huggingface` |
| `HEADROOM_KOMPRESS_BACKEND` | Compose: `onnx_cpu` |
| `HEADROOM_MEMORY_ENABLED`, `HEADROOM_CCR_ENABLED` | `0`, `0`; independent switches |
| `HEADROOM_METRICS_ENABLED` | `1`; public native Prometheus endpoint |
| `PII_STATE_REDIS_URL` | Compose: private `state-redis` DB 0 |
| `PII_STATE_KEY` | required when either feature is enabled |
| `PII_STATE_NAMESPACE` | `pii-state` |
| `HEADROOM_MEMORY_MODE` | `auto_tail` or `tool` |
| `HEADROOM_MEMORY_TTL_SECONDS`, `HEADROOM_MEMORY_MAX_ENTRIES` | `2592000`, `1000` |
| `HEADROOM_MEMORY_TOP_K`, `HEADROOM_MEMORY_MIN_SIMILARITY` | `5`, `0.3` |
| `HEADROOM_CCR_TTL_SECONDS`, `HEADROOM_CCR_MAX_ENTRIES` | `1800`, `1000` per owner/session |
| `HEADROOM_CCR_MAX_ROUNDS` | `3` |

TTL must exceed the total request timeout. Presidio REST uses flat operator
parameters, e.g. `{"type":"encrypt","key":"..."}`. This package directly
integrates the analyzer and anonymizer you already run. A Spring Boot redactor
is not required; its `/analyse`, `/encrypt`, `/decrypt` contracts were not supplied.

## Development and verification

Browse [SEQUENCES.md](SEQUENCES.md) for source-linked sequence diagrams covering
startup, protected chat and SSE, application tools, Redis caching, Memory, CCR,
public probes, Prometheus metrics and failure handling.

See [CURL.md](CURL.md) for curl commands covering readiness, authentication,
chat/SSE responses, tool calls and rejection paths.

```sh
uv sync --extra dev
uv run pytest
uv run ruff check .
```

Unit tests mock Presidio and use an ASGI upstream spy to assert that raw detected
PII never reaches the downstream app. Live integration tests use the installed
Headroom image, actual Presidio and Redis services, the local ONNX Kompress model
and a synthetic upstream, without calling a paid model or sending real PII.
The script prepares the model cache and starts Redis if needed. See
`scripts/verify-local.sh`.

The entry point can also be loaded with `headroom proxy --proxy-extension pii`;
this is useful for extension discovery checks but lacks the launcher's mandatory
installation guard. Production network policy must prevent clients from bypassing
the gateway to reach LiteLLM, unprotected Headroom or the provider. Docker's host
loopback bindings do not enforce that restriction inside the shared networks.

## References

- [Headroom extension contract](https://github.com/headroomlabs-ai/headroom/blob/main/headroom/proxy/extensions.py)
- [Presidio encryption and decryption](https://presidio.dataprivacystack.org/anonymizer/)

Contracts vary across releases: the inspected 0.44.0 image logs installation
failures and continues; do not rely on the current `main` branch's behavior.

In 0.44.0, `ProxyConfig(backend="anthropic")` selects direct HTTP forwarding,
including on OpenAI chat routes. The launcher deliberately uses that setting
with `openai_api_url` pointing to LiteLLM. `backend="openai"` creates an embedded
LiteLLM provider backend and does not honor that URL in this release. Live tests
assert the configured destination and reject unexpected HTTP hosts.

An un-applied [Kubernetes example](deploy/kubernetes.example.yaml) includes
startup/readiness probes and gateway/client network policies. Replace registry,
service names, labels and resource budgets for your cluster. The example's client
egress policy also blocks other agent tools until explicitly allowed. Policies
are additive: existing broad allow policies can defeat the intended restrictions.
No GKE resources are created by this project.
