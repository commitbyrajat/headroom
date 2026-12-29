# Headroom operation sequences

Open the [sequence diagram catalog](.archify/sequence-headroom-operations-20261229-202422/index.html) to browse all **22** source-linked Archify diagrams. Each diagram is standalone HTML with light/dark themes and image/SVG export.

| Operation | Diagram |
| --- | --- |
| Startup and mandatory installation | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/01-startup/01-startup.html) |
| Protected JSON chat request | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/02-chat-json/02-chat-json.html) |
| Buffered SSE without stateful features | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/03-sse-stateless/03-sse-stateless.html) |
| Buffered SSE with internal tools | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/04-sse-stateful/04-sse-stateful.html) |
| Client-owned application tool round trip | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/05-application-tools/05-application-tools.html) |
| Response cache eligibility and bypass | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/06-cache-policy/06-cache-policy.html) |
| Redis response cache miss and storage | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/07-cache-miss/07-cache-miss.html) |
| Redis cache hit with fresh alias rebinding | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/08-cache-hit/08-cache-hit.html) |
| Automatic memory context before generation | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/09-memory-auto-context/09-memory-auto-context.html) |
| Native memory_save and durable encryption | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/10-memory-save/10-memory-save.html) |
| Native memory_search with local ranking | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/11-memory-search/11-memory-search.html) |
| Native memory_list without an embedding query | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/12-memory-list/12-memory-list.html) |
| Native memory_update preserves original expiry | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/13-memory-update/13-memory-update.html) |
| Native memory_delete removes record and index | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/14-memory-delete/14-memory-delete.html) |
| Lossy compression stores a recoverable CCR original | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/15-ccr-store/15-ccr-store.html) |
| Internal CCR retrieval and fresh-alias continuation | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/16-ccr-retrieve/16-ccr-retrieve.html) |
| Cross-request ownership, session scope and expiry | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/17-state-isolation/17-state-isolation.html) |
| Public liveness, readiness and aggregate health | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/18-native-health/18-native-health.html) |
| Presidio round trip and encrypted-state readiness | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/19-pii-readiness/19-pii-readiness.html) |
| Public Prometheus scrape and token statistics | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/20-prometheus/20-prometheus.html) |
| Authentication and input rejection before generation | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/21-request-rejection/21-request-rejection.html) |
| Fail closed on response or persistent-state failure | [Open sequence](.archify/sequence-headroom-operations-20261229-202422/22-response-failure/22-response-failure.html) |

All diagrams passed **9/9 showcase checks**, with zero errors/warnings, source-evidence validation and real-browser checks. Optional perceptual review: **not requested**.

[Specification/artifact hashes and individual receipts](.archify/sequence-headroom-operations-20261229-202422/collection-receipt.json).

The source is pinned to an isolated, credential-free local snapshot at `ce6c4cfd8b16da713468ff05da3582430f1e1494`. Its reserved `example.invalid` origin is a local-only documentation identity, not upstream Git history.

Memory and CCR are independent features. Cache HIT/MISS applies with both off; either on bypasses response caching. Probes/metrics are public, and chat keeps authentication. Conditional branches describe alternatives, not multiple responses from one request.
