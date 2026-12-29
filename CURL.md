# Send PII to Headroom

Replace the three `YOUR_...` placeholders below:

- `YOUR_HEADROOM_PROXY_TOKEN`: the `HEADROOM_PROXY_TOKEN` value in this project's `.env`.
- `YOUR_LITELLM_API_KEY`: your existing LiteLLM API key.
- `YOUR_LITELLM_MODEL`: a model ID configured in your LiteLLM proxy.

Copy and run this curl. The contact details are synthetic test data.

```sh
curl --silent --show-error --include --max-time 320 \
  'http://127.0.0.1:8788/v1/chat/completions' \
  -H 'Content-Type: application/json' \
  -H 'X-Headroom-Proxy-Token: YOUR_HEADROOM_PROXY_TOKEN' \
  -H 'Authorization: Bearer YOUR_LITELLM_API_KEY' \
  --data-raw '{
    "model": "YOUR_LITELLM_MODEL",
    "stream": false,
    "messages": [
      {
        "role": "user",
        "content": "Repeat these contact details exactly: Name: Alice Johnson. Email: alice@example.com. Phone: +1-202-555-0123. Do not save these details to memory or call any tools."
      }
    ]
  }'
```

Expected: HTTP **200** and an OpenAI chat-completion response. Read
`choices[0].message.content` for the repeated contact details. Headroom replaces
detected PII with aliases before forwarding to LiteLLM and restores known aliases
in the response. The model must preserve those aliases for restoration.

Port **8788** is the protected Headroom gateway. This request invokes your model.

To see Presidio calls for your chat, open another terminal in this directory:

```sh
docker compose logs --follow --tail=0 gateway | grep 'event=presidio_api.*purpose=chat'
```

Run the chat curl above. Look for `outcome=success` and `http_status=200` on:

- `path=/analyze`: Presidio analyzed the text.
- `path=/anonymize`: Presidio encrypted detected entities.
- `path=/deanonymize`: Presidio decrypted aliases returned by the model.

An `/analyze` success confirms analysis ran; it does not mean every string
contained PII. `/deanonymize` appears only when a known alias needs restoring.
There may be several calls per request.

The curl response includes `x-headroom-pii-request-id`. Copy its value to see
only that request's API calls:

```sh
docker compose logs --since=5m gateway | grep 'request_id=PASTE_ID_FROM_RESPONSE'
```

The logs contain request IDs, API paths and status codes. They omit prompts,
PII values, ciphertext and keys. Docker health probes are labeled
`purpose=readiness`, so the chat filter excludes them.

To check PII readiness without invoking a model:

```sh
curl --silent --show-error --include --max-time 40 \
  'http://127.0.0.1:8788/pii/ready'
```

Expected: HTTP **200** with `"status":"ready"` and `"pii_installed":true`.

Health and metrics endpoints require **no token**:

```sh
# Headroom process/event-loop liveness
curl -i 'http://127.0.0.1:8788/livez'

# Headroom component readiness (200 ready, 503 unavailable)
curl -i 'http://127.0.0.1:8788/readyz'

# Full Prometheus-format metrics
curl --fail --silent --show-error 'http://127.0.0.1:8788/metrics'
```

To display only input, output and saved-token totals:

```sh
curl --fail --silent --show-error 'http://127.0.0.1:8788/metrics' \
  | grep -E '^headroom_tokens_(input|output|saved)_total '
```

These totals increase with chat traffic and reset when the gateway restarts.
`HEADROOM_METRICS_ENABLED=1` exposes metrics; set it to `0` and recreate the
gateway to disable that endpoint. Chat requests still require both credentials.

## CCR: store and retrieve with two curls

Use the same credentials/model placeholders as above. Set
`HEADROOM_CCR_ENABLED=1` in `.env` and apply `docker compose up -d --build` if
CCR is currently off. Both requests invoke your configured model.

After restarting, wait for `Kompress: warmed ... (backend onnx)` in the gateway
logs before step 1. During model warmup, requests can pass through uncompressed
and therefore create no CCR entry.

CCR **stores automatically during eligible lossy compression**. This gateway
does not expose a separate store/retrieve REST API; retrieval runs through the
native `headroom_retrieve` model tool. Keep the **same LiteLLM key and session
header** in both curls. Run retrieval within the default **30-minute TTL**.

### 1. Store an original by compressing historical tool output

The long, repetitive tool result and five intervening turns are intentional:
short prompts or recent protected results may not produce a CCR entry. This
uses the workload shape verified against the installed Headroom release.

```sh
curl --silent --show-error --include --max-time 320 \
  'http://127.0.0.1:8788/v1/chat/completions' \
  -H 'Content-Type: application/json' \
  -H 'X-Headroom-Proxy-Token: YOUR_HEADROOM_PROXY_TOKEN' \
  -H 'Authorization: Bearer YOUR_LITELLM_API_KEY' \
  -H 'X-Headroom-Session-Id: ccr-curl-demo' \
  --data-raw '{
    "model": "YOUR_LITELLM_MODEL",
    "stream": false,
    "messages": [
      {"role": "user", "content": "Fetch the support note."},
      {"role": "assistant", "content": null, "tool_calls": [{"id": "call_fetch", "type": "function", "function": {"name": "fetch_records", "arguments": "{}"}}]},
      {"role": "tool", "tool_call_id": "call_fetch", "content": "The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information. The support team reviewed the request carefully and explained the available options in detail. The customer asked for a concise answer that preserves the essential facts while removing repeated background information.  Contact email is alice@example.com."},
      {"role": "user", "content": "Continue reviewing."},
      {"role": "assistant", "content": "Reviewing the note."},
      {"role": "user", "content": "Continue reviewing."},
      {"role": "assistant", "content": "Reviewing the note."},
      {"role": "user", "content": "Continue reviewing."},
      {"role": "assistant", "content": "Reviewing the note."},
      {"role": "user", "content": "Continue reviewing."},
      {"role": "assistant", "content": "Reviewing the note."},
      {"role": "user", "content": "Continue reviewing."},
      {"role": "assistant", "content": "Reviewing the note."},
      {"role": "user", "content": "Return only the exact CCR marker found in the tool result, in its original <<ccr:...>> format. Do not call any tools or save memory. If no CCR marker is present, return NO_CCR_MARKER instead of inventing one."}
    ]
  }'
```

Expected: HTTP **200**, with a marker such as `<<ccr:...>>` in
`choices[0].message.content`. Copy the **entire actual marker** from the answer.
The original contact email is stored inside an encrypted CCR bundle in
`state-redis`, scoped to this LiteLLM key and `ccr-curl-demo` session.

`NO_CCR_MARKER` means the model did not see/return a marker. A 200 response alone
does not prove storage: compression eligibility and model compliance matter.

### 2. Retrieve that stored original

Replace `PASTE_CCR_MARKER_HERE` with the complete marker returned by step 1.
Keep both credentials, the model and the session header unchanged.

```sh
curl --silent --show-error --include --max-time 320 \
  'http://127.0.0.1:8788/v1/chat/completions' \
  -H 'Content-Type: application/json' \
  -H 'X-Headroom-Proxy-Token: YOUR_HEADROOM_PROXY_TOKEN' \
  -H 'Authorization: Bearer YOUR_LITELLM_API_KEY' \
  -H 'X-Headroom-Session-Id: ccr-curl-demo' \
  --data-raw '{
    "model": "YOUR_LITELLM_MODEL",
    "stream": false,
    "messages": [
      {"role": "user", "content": "Use headroom_retrieve to recover the original for PASTE_CCR_MARKER_HERE. Read original_content and repeat its contact email exactly. Do not use memory tools or guess the answer."}
    ]
  }'
```

Expected: HTTP **200** and `alice@example.com` in the final answer **after the
model calls `headroom_retrieve`**. Headroom retrieves the encrypted original,
protects its PII with fresh aliases, performs an internal model continuation and
restores the final response. The model must support function calling.

To confirm an actual retrieval rather than an answer from model context:

```sh
docker compose logs --since=5m gateway | grep 'CCR: Handling'
```

Look for a new `CCR: Handling ... retrieval(s)` line at the time of step 2.
Changing the LiteLLM key/session, or waiting beyond TTL, makes the original
unavailable in that scope. No memory tools are required for this CCR example.

For streaming, tool calls, caching, Memory and CCR checks, see
[CURL-ADVANCED.md](CURL-ADVANCED.md).
