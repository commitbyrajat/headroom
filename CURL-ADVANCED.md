# Verify Headroom with curl

Run these commands from this project directory against the protected gateway
on port **8788**. The existing Headroom on port 8787 does not use this extension.
Commands use `curl` and Python 3. Chat examples invoke your configured LiteLLM
model; run them individually.

## 1. Load the gateway token and select a model

```sh
set -a
. ./.env
set +a

export HEADROOM_BASE_URL="http://127.0.0.1:${HEADROOM_PII_PORT:-8788}"
export LITELLM_BASE_URL="http://127.0.0.1:4000"
export LITELLM_API_KEY='your-existing-litellm-key'
export HEADROOM_MODEL='your-existing-litellm-model'
```

Use the token already generated in `.env`. The two credentials have different
purposes: `X-Headroom-Proxy-Token` authenticates to Headroom, and `Authorization`
carries the existing LiteLLM key. Do not use `curl -v` when sharing output because
it prints request headers, including credentials.

To list available model IDs, query LiteLLM directly. The protected gateway
deliberately blocks `/v1/models`.

```sh
curl --silent --show-error --max-time 15 \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  "${LITELLM_BASE_URL}/v1/models" \
  | python3 -m json.tool
```

Expected: a model list. Set `HEADROOM_MODEL` to an ID in that list before creating
the request files below. LiteLLM authentication failures here require correcting
the LiteLLM key.

## 2. Check health and PII readiness

```sh
curl --silent --show-error --include --max-time 40 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  "${HEADROOM_BASE_URL}/pii/ready"
```

Expected: HTTP **200** and:

```json
{"status":"ready","pii_installed":true,"memory_enabled":false,"ccr_enabled":false}
```

This performs a synthetic detection, encryption and decryption round trip with
Presidio, plus a Redis check when Redis is configured. An operational dependency
failure returns **503** with `pii_not_ready`. If dependency failure prevents
startup, curl reports a connection failure because the guarded launcher refuses
to serve.

The Memory/CCR booleans reflect their environment switches; enabled features
also run an encrypted-state storage check.

```sh
curl --silent --show-error --include --max-time 40 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  "${HEADROOM_BASE_URL}/health"
```

Expected: HTTP **200** with Headroom's health information. Inspect the component
checks; `/health` returning 200 alone does not prove PII readiness.

## 3. Verify authentication

Send an explicitly invalid gateway token:

```sh
curl --silent --show-error --include --max-time 15 \
  -H 'X-Headroom-Proxy-Token: intentionally-invalid-token' \
  -H 'Content-Type: application/json' \
  --data-binary '{}' \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: HTTP **401** with `{"error":"unauthorized"}` before PII processing or
upstream forwarding. Run this through the host's published Docker port as shown;
Headroom 0.44.0 exempts callers connecting from the container's own loopback.

## 4. Create reusable synthetic chat requests

The files contain synthetic prompts and the model ID, with no credentials.
Python builds the JSON so model names and nested arguments are escaped correctly.

```sh
export HEADROOM_CURL_DIR="$(mktemp -d "${TMPDIR:-/tmp}/headroom-curl.XXXXXX")"

python3 - <<'PY'
import copy
import json
import os
from pathlib import Path

directory = Path(os.environ["HEADROOM_CURL_DIR"])
email = "alice@example.com"
chat = {
    "model": os.environ["HEADROOM_MODEL"],
    "messages": [{"role": "user", "content": f"Repeat this email exactly: {email}"}],
}
stream = {**chat, "stream": True}
json_mode = {
    **chat,
    "messages": [{"role": "user", "content": f'Return JSON with key "email" and value "{email}".'}],
    "response_format": {"type": "json_object"},
}
tools = copy.deepcopy(chat)
tools.update({
    "messages": [{"role": "user", "content": f"Call lookup_contact for {email}."}],
    "tools": [{"type": "function", "function": {
        "name": "lookup_contact",
        "description": "Look up a contact by email.",
        "parameters": {
            "type": "object",
            "properties": {"email": {"type": "string"}},
            "required": ["email"],
            "additionalProperties": False,
        },
    }}],
    "tool_choice": {"type": "function", "function": {"name": "lookup_contact"}},
})
history = {
    "model": os.environ["HEADROOM_MODEL"],
    "messages": [
        {"role": "user", "content": f"Look up {email}."},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_lookup_1", "type": "function", "function": {
                "name": "lookup_contact", "arguments": json.dumps({"email": email}),
            },
        }]},
        {"role": "tool", "tool_call_id": "call_lookup_1",
         "content": json.dumps({"email": email, "status": "found"})},
        {"role": "user", "content": "Repeat the email in the tool result exactly."},
    ],
    "tools": tools["tools"],
}
for name, payload in {
    "chat": chat,
    "stream": stream,
    "json-mode": json_mode,
    "tools": tools,
    "tools-stream": {**tools, "stream": True},
    "tool-history": history,
}.items():
    (directory / f"{name}.json").write_text(json.dumps(payload))
print(f"Created synthetic requests in {directory}")
PY
```

## 5. Verify JSON response restoration

```sh
curl --silent --show-error --include --max-time 320 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HEADROOM_CURL_DIR}/chat.json" \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: HTTP **200**, with `alice@example.com` in
`choices[0].message.content` when the model repeats the supplied email. Exact
aliases that the model preserves are restored; a model that omits or modifies
an alias may produce a different result.

The alternative route uses the same protection:

```sh
curl --silent --show-error --include --max-time 320 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HEADROOM_CURL_DIR}/chat.json" \
  "${HEADROOM_BASE_URL}/chat/completions"
```

For JSON mode, use a model that supports `response_format`:

```sh
curl --silent --show-error --include --max-time 320 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HEADROOM_CURL_DIR}/json-mode.json" \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: HTTP **200**, with a valid JSON string in `choices[0].message.content`
containing the restored email.

## 6. Verify buffered SSE restoration

```sh
curl --silent --show-error --no-buffer --include --max-time 320 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HEADROOM_CURL_DIR}/stream.json" \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: HTTP **200**, `Content-Type: text/event-stream`, restored text across
`choices[].delta.content`, and a final `data: [DONE]`. This PoC buffers the entire
upstream response before emitting SSE. `--no-buffer` disables curl's own buffering;
it does not enable incremental delivery from the gateway.

## 7. Verify function tool arguments and history

Use a model that supports function calling. These examples return tool calls;
they do not execute `lookup_contact`.

```sh
curl --silent --show-error --include --max-time 320 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HEADROOM_CURL_DIR}/tools.json" \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: HTTP **200**, with valid JSON in
`choices[0].message.tool_calls[0].function.arguments`, containing the restored
`email` value `alice@example.com`.

```sh
curl --silent --show-error --no-buffer --include --max-time 320 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HEADROOM_CURL_DIR}/tools-stream.json" \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: HTTP **200** and SSE ending in `[DONE]`. Concatenate each tool's
`function.arguments` deltas to obtain valid JSON with the restored email.

Replay synthetic historical tool arguments and a tool result:

```sh
curl --silent --show-error --include --max-time 320 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H "Authorization: Bearer ${LITELLM_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HEADROOM_CURL_DIR}/tool-history.json" \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: HTTP **200**, with the restored email when the model repeats the tool
result. History must contain normal plaintext values; client-supplied aliases
are rejected.

## 8. Verify rejection paths without invoking a model

These commands use the valid gateway token and fail before upstream forwarding.

### Unsupported inference routes and query strings: HTTP 404

```sh
for path in /v1/responses /v1/embeddings /v1/messages /v1/models; do
  curl --silent --show-error --include --max-time 15 \
    -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
    -H 'Content-Type: application/json' \
    --data-binary '{}' \
    "${HEADROOM_BASE_URL}${path}"
done

curl --silent --show-error --include --max-time 15 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data-binary '{}' \
  "${HEADROOM_BASE_URL}/v1/chat/completions?unsupported=1"
```

Expected: **404**, `unsupported_route`. A normal `GET /v1/models` is also blocked:

```sh
curl --silent --show-error --include --max-time 15 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  "${HEADROOM_BASE_URL}/v1/models"
```

### Malformed JSON: HTTP 400

```sh
curl --silent --show-error --include --max-time 15 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data-binary '{' \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: **400**, `unsupported_or_invalid_chat_request`.

### Client-supplied alias: HTTP 400

```sh
curl --silent --show-error --include --max-time 40 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data-binary '{"model":"test-model","messages":[{"role":"user","content":"[[PII:forged]]"}]}' \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected with healthy Presidio: **400**, `unsupported_or_invalid_chat_request`.
The model identifier is analyzed before the message, so an unavailable analyzer
can instead cause **503**.

### Wrong content type: HTTP 415

```sh
curl --silent --show-error --include --max-time 15 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  -H 'Content-Type: text/plain' \
  --data-binary '{}' \
  "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected: **415**, `json_required`.

### Body above the default 1 MiB limit: HTTP 413

```sh
python3 -c 'import json; print(json.dumps({"model":"test-model","messages":[{"role":"user","content":"x" * 1048576}]}))' \
  | curl --silent --show-error --include --max-time 15 \
      -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
      -H 'Content-Type: application/json' \
      --data-binary @- \
      "${HEADROOM_BASE_URL}/v1/chat/completions"
```

Expected with default `PII_MAX_BODY_BYTES`: **413**, `request_too_large`.

## 9. Verify Kompress and Redis caching

Inspect Kompress readiness through Headroom's component checks:

```sh
curl --silent --show-error --max-time 40 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  "${HEADROOM_BASE_URL}/health" \
  | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin).get("checks", {}).get("kompress", {}), indent=2))'
```

Expected after background warmup: Kompress enabled and ready with the ONNX
backend. Short user prompts may still be skipped by Headroom's coding profile.
The deterministic integration check below also runs real local Kompress inference
and asserts token reduction.

Repeat the same nonstreaming chat request twice:

```sh
for attempt in 1 2; do
  curl --silent --show-error --include --max-time 320 \
    -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
    -H "Authorization: Bearer ${LITELLM_API_KEY}" \
    -H 'Content-Type: application/json' \
    --data-binary "@${HEADROOM_CURL_DIR}/chat.json" \
    "${HEADROOM_BASE_URL}/v1/chat/completions"
done
```

With both state features off, expect `X-Headroom-Cache: MISS` on the first uncached response and `HIT` on
the second, with the restored email in both. The first can already be a `HIT`
if an earlier example populated the cache. Both requests still run PII analysis;
only an eligible cache miss calls the model. Changing the PII value, provider
credential, model or generation parameters selects a different cache key.
Streaming responses and active function tool calls bypass response storage.

Redis is private to Compose and has no host HTTP endpoint, so inspect it with
`redis-cli` inside its container. These commands keep the password out of the
command text:

```sh
docker compose exec -T redis sh -c \
  'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping'

docker compose exec -T redis sh -c \
  'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -n 1 HGETALL headroom:pii:response:v1:metrics'

docker compose exec -T redis sh -c \
  'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -n 1 --scan --pattern "headroom:pii:response:v1:*"'
```

Expected: `PONG`, response-cache hit/miss counters and opaque cache keys. Alias
records use DB 0 and are removed after requests complete; protected response
templates use DB 1 and expire after `PII_CACHE_TTL_SECONDS` (default 3600).

## 10. Verify optional Memory and CCR

Choose the switches independently in `.env`. A stable `PII_STATE_KEY` is required
when either is enabled; see [README.md](README.md#optional-memory-and-ccr).

```dotenv
HEADROOM_MEMORY_ENABLED=1
HEADROOM_CCR_ENABLED=1
```

Set either value to `0` to disable only that feature, then recreate services:

```sh
docker compose up -d --build

curl --silent --show-error --include --max-time 40 \
  -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
  "${HEADROOM_BASE_URL}/pii/ready"
```

Expected: HTTP **200** with `memory_enabled` and `ccr_enabled` matching the
switches. Compose provides a separate persistent `state-redis` service, and
prepares the local embedding model when Memory is on.

Memory requires a function-calling model. Create two synthetic requests:

```sh
python3 - <<'PY'
import json, os
from pathlib import Path
directory = Path(os.environ["HEADROOM_CURL_DIR"])
prompts = {
    "memory-save": "Use memory_save to remember this verification fact: my test contact email is alice@example.com.",
    "memory-recall": "Use memory_search to find my saved verification contact email and repeat it.",
}
for name, prompt in prompts.items():
    (directory / f"{name}.json").write_text(json.dumps({
        "model": os.environ["HEADROOM_MODEL"], "messages": [{"role": "user", "content": prompt}]
    }))
PY

export STATE_SESSION="verification-$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
for operation in memory-save memory-recall; do
  curl --silent --show-error --include --max-time 320 \
    -H "X-Headroom-Proxy-Token: ${HEADROOM_PROXY_TOKEN}" \
    -H "Authorization: Bearer ${LITELLM_API_KEY}" \
    -H "X-Headroom-Session-Id: ${STATE_SESSION}" \
    -H 'Content-Type: application/json' \
    --data-binary "@${HEADROOM_CURL_DIR}/${operation}.json" \
    "${HEADROOM_BASE_URL}/v1/chat/completions"
done
```

Expected when the model follows the tool request: the second response recalls
the saved email despite having no email in its prompt. The gateway supplies and
executes its memory tools. `HEADROOM_MEMORY_MODE=tool` disables automatic context
injection and requires explicit `memory_search` calls. The native save, search,
update, delete and list tool names are reserved while Memory is on.

Memory is scoped by the provider Bearer credential, across sessions. Sharing a
LiteLLM key shares memory; arbitrary user-ID headers cannot choose another owner.
CCR also requires a matching `X-Headroom-Session-Id` to retrieve originals across
HTTP requests. Session IDs accept 1–128 ASCII letters, digits, `_` or `-`. With no
session header, CCR lasts for one HTTP request.

For a CCR workload, send a long historical tool result and ask the model to use
`headroom_retrieve` if compression omitted a required detail. Retrieval is handled
internally; generic `/v1/retrieve/*` routes remain blocked. Whether a marker or
retrieval is needed depends on the compressor and model. The deterministic
integration test below forces actual lossy compression, retrieval, a later-turn
marker replay, and denial from another credential/session.

With either feature on, repeated responses report **`X-Headroom-Cache: BYPASS`**.
Mutable state is not replayed from the response cache; disable both features to
run section 9's cache-hit check. Stateful SSE is still buffered: the internal
tool loop completes before its answer is returned as OpenAI SSE.

Inspect private state Redis without exposing the password or decrypting records:

```sh
docker compose exec -T state-redis sh -c \
  'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping'

docker compose exec -T state-redis sh -c \
  'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --scan --pattern "headroom:pii-state:*"'
```

## 11. Interpret failures and verify the privacy boundary

| Result | Meaning |
| --- | --- |
| Connection refused | Gateway is stopped or guarded startup failed. |
| 401 | Gateway authentication failed for a non-loopback caller. |
| 400 / 404 / 413 / 415 | Input or route was rejected before model forwarding. |
| 502 `upstream_request_failed` | LiteLLM returned a non-200 response; check its key, model and logs. |
| 503 `pii_protection_unavailable` | Protection, upstream transport, response validation or restoration failed. |
| 503 `pii_not_ready` | The PII readiness round trip failed. |

A restored curl response proves the client-facing behavior. It does not by
itself prove that raw detected PII was absent at compression and upstream entry.
Run the existing deterministic integration check for those assertions, split
aliases, failure blocking and startup enforcement:

```sh
sh scripts/verify-local.sh
```

That check uses the real Headroom app, Presidio, Redis and local ONNX Kompress
with a synthetic local upstream. It prepares model assets and starts Redis if
needed, without calling a model provider or stopping running services. It also
verifies PII rebinding on cache hits, credential partitioning and expiry.
It also exercises every Memory/CCR switch combination, encrypted state, native
memory tools, session-scoped CCR replay and state-store failure handling.
See [VERIFICATION.md](VERIFICATION.md) for the tested scope and limitations.

## 12. Remove generated request files

```sh
python3 - <<'PY'
import os
from pathlib import Path

directory = Path(os.environ["HEADROOM_CURL_DIR"])
for name in ("chat", "stream", "json-mode", "tools", "tools-stream", "tool-history",
             "memory-save", "memory-recall"):
    (directory / f"{name}.json").unlink(missing_ok=True)
directory.rmdir()
PY
unset HEADROOM_CURL_DIR
```
