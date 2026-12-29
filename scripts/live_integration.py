"""Run inside the built image: real Headroom + live Presidio + synthetic upstream."""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx

from headroom_pii.launcher import create_app
from headroom_pii.presidio_client import PresidioClient
from headroom_pii.token_store import ALIAS_RE

EMAIL = "alice@example.com"
seen = []


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        body = json.dumps(
            {"object": "list", "data": [{"id": "test-model", "object": "model"}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        payload = json.loads(body)
        seen.append((self.path, payload, dict(self.headers)))
        assert EMAIL not in body.decode(), "Raw PII reached upstream"
        assert "bob@example.com" not in body.decode(), "Raw PII reached upstream"
        assert self.headers.get("Authorization") in {
            "Bearer synthetic-litellm-key",
            "Bearer synthetic-other-key",
        }
        assert self.headers.get("X-Headroom-Proxy-Token") is None
        alias = ALIAS_RE.search(json.dumps(payload)).group()
        common = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": "test-model",
        }
        if payload.get("stream"):
            common["object"] = "chat.completion.chunk"
            frames = []
            for text in (alias[:12], alias[12:]):
                delta = (
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "lookup", "arguments": text},
                            }
                        ]
                    }
                    if payload.get("tools")
                    else {"content": text}
                )
                frames.append(
                    {**common, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
                )
            # Tool args have to be complete JSON after assembly.
            if payload.get("tools"):
                arguments = json.dumps({"email": alias})
                for frame, text in zip(frames, (arguments[:12], arguments[12:]), strict=True):
                    frame["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = text
            frames.append(
                {**common, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            )
            body = b"".join(b"data: " + json.dumps(frame).encode() + b"\n\n" for frame in frames)
            body += b"data: [DONE]\n\n"
            content_type = "text/event-stream"
        else:
            message = {"role": "assistant", "content": alias}
            if payload.get("tools"):
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "lookup",
                                "arguments": json.dumps({"email": alias}),
                            },
                        }
                    ],
                }
            body = json.dumps(
                {
                    **common,
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
                }
            ).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def check(condition, label):
    if not condition:
        raise AssertionError(label)
    print("PASS:", label, flush=True)


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["LITELLM_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
    os.environ["HEADROOM_PROXY_TOKEN"] = "synthetic-gateway-key"
    os.environ["HEADROOM_PII_HOST"] = "127.0.0.1"
    os.environ["PII_CACHE_NAMESPACE"] = "verification-" + secrets.token_hex(8)
    # Fail the test before HTTP egress to anything other than these local services.
    allowed_hosts = {
        "127.0.0.1",
        urlsplit(os.environ["PRESIDIO_ANALYZER_URL"]).hostname,
        urlsplit(os.environ["PRESIDIO_ANONYMIZER_URL"]).hostname,
    }
    original_send = httpx.AsyncClient.send

    async def local_send(client, request, *args, **kwargs):
        if request.url.host not in allowed_hosts:
            raise AssertionError("Unexpected nonlocal HTTP destination")
        return await original_send(client, request, *args, **kwargs)

    httpx.AsyncClient.send = local_send
    allowed_hosts.add("gateway")  # In-process ASGI client, not a network destination.
    entries = importlib.metadata.entry_points(group="headroom.proxy_extension")
    check(any(entry.name == "pii" for entry in entries), "installed entry point discovered")
    app = create_app()
    from headroom.transforms.pipeline import TransformPipeline

    compression_inputs = []
    original_apply = TransformPipeline.apply

    def protected_apply(pipeline, messages, *args, **kwargs):
        serialized = json.dumps(messages)
        assert EMAIL not in serialized, "Raw PII reached the compression pipeline"
        assert "bob@example.com" not in serialized, "Raw PII reached the compression pipeline"
        assert ALIAS_RE.search(serialized), "Expected protected alias at compression entry"
        compression_inputs.append(messages)
        return original_apply(pipeline, messages, *args, **kwargs)

    TransformPipeline.apply = protected_apply
    from headroom_pii.middleware import PiiMiddleware

    index = next(i for i, entry in enumerate(app.user_middleware) if entry.cls is PiiMiddleware)
    check(index >= 2, "PII middleware sits inside Headroom auth and body limit")
    async with app.router.lifespan_context(app):
        from headroom.transforms.kompress_compressor import KompressCompressor, KompressConfig

        compressor = KompressCompressor(KompressConfig(enable_ccr=False))
        backend = await asyncio.to_thread(compressor.preload, allow_download=False)
        sample = (
            "The support team reviewed the request carefully and explained the available "
            "options in detail. The customer asked for a concise answer that preserves "
            "the essential facts while removing repeated background information. "
        ) * 20
        compressed = await asyncio.to_thread(
            compressor.compress, sample, target_ratio=0.6, allow_download=False
        )
        check(
            backend == "onnx" and compressed.compressed_tokens < compressed.original_tokens,
            f"local Kompress inference reduces tokens: {compressed.original_tokens} -> "
            f"{compressed.compressed_tokens}",
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.0.2.1", 12345)),
            base_url="http://gateway",
            timeout=90,
        ) as client:
            headers = {
                "Authorization": "Bearer synthetic-litellm-key",
                "X-Headroom-Proxy-Token": "synthetic-gateway-key",
            }
            with patch.object(PresidioClient, "analyze", side_effect=AssertionError("auth bypass")):
                response = await client.post("/v1/chat/completions", json={})
                check(response.status_code == 401, "authentication runs before PII middleware")
            for path, field in (("/livez", "alive"), ("/readyz", "ready")):
                response = await client.get(path)
                check(
                    response.status_code == 200 and response.json()[field] is True,
                    f"native {path} works without authentication",
                )
            response = await client.get("/metrics")
            check(
                response.status_code == 200
                and "text/plain" in response.headers.get("content-type", ""),
                "Prometheus metrics are public",
            )
            before_metrics = response.text
            response = await client.get("/pii/ready")
            check(
                response.status_code == 200,
                "live Presidio detection/encryption/decryption readiness",
            )
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": "lookup",
                        "parameters": {
                            "type": "object",
                            "properties": {"email": {"type": "string"}},
                        },
                    },
                }
            ]
            for path, stream, tool in (
                ("/v1/chat/completions", False, False),
                ("/chat/completions", False, False),
                ("/v1/chat/completions", True, False),
                ("/v1/chat/completions", False, True),
                ("/v1/chat/completions", True, True),
            ):
                payload = {
                    "model": "test-model",
                    "messages": [{"role": "user", "content": EMAIL}],
                    "stream": stream,
                }
                if tool:
                    payload["tools"] = tools
                response = await client.post(path, json=payload, headers=headers)
                check(
                    response.status_code == 200,
                    f"Headroom chat route {path} stream={stream} tool={tool}",
                )
                if response.status_code != 200:
                    raise AssertionError(response.text)
                if stream:
                    frames = [
                        json.loads(part[6:])
                        for part in response.text.split("\n\n")
                        if part and part != "data: [DONE]"
                    ]
                    if tool:
                        arguments = "".join(
                            choice["delta"]
                            .get("tool_calls", [{}])[0]
                            .get("function", {})
                            .get("arguments", "")
                            for frame in frames
                            for choice in frame["choices"]
                        )
                        check(
                            json.loads(arguments) == {"email": EMAIL},
                            "split SSE tool JSON restored",
                        )
                    else:
                        content = "".join(
                            choice["delta"].get("content", "")
                            for frame in frames
                            for choice in frame["choices"]
                        )
                        check(content == EMAIL, "split SSE content restored")
                else:
                    message = response.json()["choices"][0]["message"]
                    if tool:
                        args = message["tool_calls"][0]["function"]["arguments"]
                        check(json.loads(args) == {"email": EMAIL}, "tool JSON restored")
                    else:
                        check(message["content"] == EMAIL, "JSON response restored")
            count = len(seen)
            check(len(compression_inputs) >= 4, "detected PII is aliased before real compression")
            response = await client.get("/metrics")

            def counter(text, name):
                return next(
                    float(line.split()[1])
                    for line in text.splitlines()
                    if line.startswith(name + " ")
                )

            for name in ("headroom_tokens_input_total", "headroom_tokens_output_total"):
                check(
                    response.status_code == 200
                    and f"# TYPE {name} counter" in response.text
                    and counter(response.text, name) > counter(before_metrics, name),
                    f"Prometheus counter increases after chat: {name}",
                )
            check(
                counter(response.text, "headroom_tokens_saved_total") >= 0,
                "Prometheus saved-token counter is exported",
            )
            if app.state.pii_settings.response_cache_url:
                cached_payload = {
                    "model": "test-model",
                    "messages": [{"role": "user", "content": EMAIL}],
                    "stream": False,
                }
                response = await client.post(
                    "/v1/chat/completions", json=cached_payload, headers=headers
                )
                check(
                    response.status_code == 200
                    and response.headers["x-headroom-cache"] == "HIT"
                    and response.json()["choices"][0]["message"]["content"] == EMAIL
                    and len(seen) == count,
                    "Redis cache hit rebinds aliases and restores current request PII",
                )
                other = {
                    **cached_payload,
                    "messages": [{"role": "user", "content": "bob@example.com"}],
                }
                response = await client.post("/v1/chat/completions", json=other, headers=headers)
                check(
                    response.status_code == 200
                    and response.headers["x-headroom-cache"] == "MISS"
                    and response.json()["choices"][0]["message"]["content"] == "bob@example.com",
                    "different PII values cannot share a cached response",
                )
                other_headers = {**headers, "Authorization": "Bearer synthetic-other-key"}
                response = await client.post(
                    "/v1/chat/completions", json=cached_payload, headers=other_headers
                )
                check(
                    response.status_code == 200 and response.headers["x-headroom-cache"] == "MISS",
                    "Redis responses are partitioned by caller credentials",
                )
                cache = app.state.proxy.cache
                keys = [key async for key in cache.redis.scan_iter(match=cache.prefix + "*")]
                from base64 import b64decode

                for key in keys:
                    if key.decode() in {cache.index, cache.metrics}:
                        continue
                    envelope = json.loads(await cache.redis.get(key))
                    cached_text = b64decode(envelope["body"]).decode()
                    check(
                        EMAIL not in cached_text and "bob@example.com" not in cached_text,
                        "Redis response body contains no restored synthetic PII",
                    )
                    check(await cache.redis.ttl(key) > 0, "Redis cached response has an expiry")
                await cache.clear()
                original_ttl = cache.ttl_seconds
                cache.ttl_seconds = 1
                response = await client.post(
                    "/v1/chat/completions", json=cached_payload, headers=headers
                )
                await asyncio.sleep(1.1)
                response = await client.post(
                    "/v1/chat/completions", json=cached_payload, headers=headers
                )
                check(
                    response.status_code == 200 and response.headers["x-headroom-cache"] == "MISS",
                    "expired Redis response is fetched from upstream again",
                )
                cache.ttl_seconds = original_ttl
                await cache.clear()
                pair = await asyncio.gather(
                    client.post("/v1/chat/completions", json=cached_payload, headers=headers),
                    client.post("/v1/chat/completions", json=other, headers=headers),
                )
                pair = await asyncio.gather(
                    client.post("/v1/chat/completions", json=cached_payload, headers=headers),
                    client.post("/v1/chat/completions", json=other, headers=headers),
                )
                check(
                    all(
                        reply.status_code == 200 and reply.headers["x-headroom-cache"] == "HIT"
                        for reply in pair
                    )
                    and [reply.json()["choices"][0]["message"]["content"] for reply in pair]
                    == [EMAIL, "bob@example.com"],
                    "concurrent Redis cache hits preserve per-request PII isolation",
                )
                await cache.clear()
                count = len(seen)
            with patch.object(PresidioClient, "analyze", side_effect=RuntimeError("unavailable")):
                response = await client.post("/v1/chat/completions", json=payload, headers=headers)
                check(
                    response.status_code == 503 and len(seen) == count,
                    "runtime Presidio outage blocks upstream",
                )
            for path in ("/v1/responses", "/v1/messages", "/v1/embeddings", "/unknown"):
                response = await client.post(path, json=payload, headers=headers)
                check(response.status_code == 404 and len(seen) == count, f"bypass blocked: {path}")
    with patch("headroom.proxy.extensions.discover", return_value=iter([])):
        try:
            create_app()
        except RuntimeError:
            check(True, "missing extension aborts guarded app factory")
        else:
            raise AssertionError("Missing extension allowed startup")

    def failed_install(app, config):
        raise RuntimeError("Synthetic installation failure")

    with patch("headroom.proxy.extensions.discover", return_value=iter([("pii", failed_install)])):
        try:
            create_app()
        except RuntimeError:
            check(True, "extension install failure aborts guarded app factory")
        else:
            raise AssertionError("Failed extension installation allowed startup")
    broken = create_app()
    with patch.object(PresidioClient, "analyze", side_effect=RuntimeError("unavailable")):
        try:
            async with broken.router.lifespan_context(broken):
                raise AssertionError("Broken Presidio allowed startup")
        except RuntimeError:
            check(True, "Presidio outage aborts ASGI startup")
    server.shutdown()
    print(
        "Live integration passed; only synthetic data used; no model provider called.", flush=True
    )


if __name__ == "__main__":
    asyncio.run(main())
