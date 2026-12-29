"""Native Memory/CCR loops against live Redis/Presidio and a synthetic LLM."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx
from redis.asyncio import Redis

from headroom_pii.launcher import create_app
from headroom_pii.token_store import ALIAS_RE

EMAIL = "alice@example.com"
seen = []
last_hash = None
memory_id = None


def check(condition, label):
    if not condition:
        raise AssertionError(label)
    print("PASS:", label, flush=True)


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.reply({"data": [{"id": "test-model"}]})

    def reply(self, value):
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        global last_hash, memory_id
        body = self.rfile.read(int(self.headers["Content-Length"]))
        assert EMAIL not in body.decode(), "Raw PII escaped on internal continuation"
        assert "bob@example.com" not in body.decode(), "Raw updated PII escaped upstream"
        payload = json.loads(body)
        seen.append(payload)
        text = json.dumps(payload["messages"])
        aliases = ALIAS_RE.findall(text)
        contact = re.search(r"email is (\[\[PII:[0-9a-f]{32}\]\])", text)
        selected = contact[1] if contact else aliases[0] if aliases else "No saved facts"
        tools = {tool["function"]["name"] for tool in payload.get("tools", [])}
        message = {"role": "assistant", "content": selected}
        finish = "stop"
        if payload["messages"][-1]["role"] == "tool":
            result = json.loads(payload["messages"][-1]["content"])
            memory_id = result.get("memory_id", memory_id)
            if result.get("status") in {"updated", "deleted"}:
                message["content"] = result["status"]
        if payload["messages"][-1]["role"] != "tool":
            if "SAVE_CONTACT" in text and "memory_save" in tools:
                name, args = "memory_save", {"content": f"Contact email is {selected}."}
            elif "RECALL_TOOL" in text and "memory_search" in tools:
                name, args = "memory_search", {"query": "contact email", "top_k": 5}
            elif "UPDATE_CONTACT" in text and "memory_update" in tools:
                first = ALIAS_RE.findall(payload["messages"][-1]["content"])[0]
                name, args = (
                    "memory_update",
                    {"memory_id": memory_id, "new_content": f"Contact email is {first}."},
                )
            elif "DELETE_CONTACT" in text and "memory_delete" in tools:
                name, args = "memory_delete", {"memory_id": memory_id}
            elif "CCR_TEST" in text and "headroom_retrieve" in tools:
                from headroom.ccr.tool_injection import CCRToolInjector

                hashes = CCRToolInjector(provider="openai").scan_for_markers(payload["messages"])
                assert hashes, "CCR tool injected without a marker"
                last_hash = hashes[-1]
                name, args = "headroom_retrieve", {"hash": last_hash}
            else:
                name, args = None, None
            if name:
                finish = "tool_calls"
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_state_1",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                }
        self.reply(
            {
                "id": "chatcmpl-state",
                "created": 1,
                "model": "test-model",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50},
            }
        )


async def chat(client, content, *, headers, stream=False, messages=None, tools=None):
    response = await client.post(
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "test-model",
            "messages": messages or [{"role": "user", "content": content}],
            "stream": stream,
            **({"tools": tools} if tools else {}),
        },
    )
    if response.status_code != 200:
        raise AssertionError(f"Chat failed: {response.status_code} {response.text}")
    if stream:
        frames = [
            json.loads(line[6:])
            for line in response.text.split("\n\n")
            if line and line != "data: [DONE]"
        ]
        text = "".join(
            choice["delta"].get("content", "") for frame in frames for choice in frame["choices"]
        )
    else:
        text = response.json()["choices"][0]["message"].get("content", "")
    return response, text


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["LITELLM_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
    os.environ["HEADROOM_PII_HOST"] = "127.0.0.1"
    os.environ["HEADROOM_PROXY_TOKEN"] = "synthetic-state-token"
    os.environ["HEADROOM_MEMORY_MIN_SIMILARITY"] = "0"
    namespace = "verification-" + secrets.token_hex(8)
    os.environ["PII_STATE_NAMESPACE"] = namespace
    headers = {
        "X-Headroom-Proxy-Token": "synthetic-state-token",
        "Authorization": "Bearer synthetic-owner-a",
        "X-Headroom-Session-Id": "case-one",
    }
    other = {**headers, "Authorization": "Bearer synthetic-owner-b"}
    redis = Redis.from_url(os.environ["PII_STATE_REDIS_URL"])
    try:
        for memory, ccr in ((False, False), (True, False), (False, True), (True, True)):
            os.environ["HEADROOM_MEMORY_ENABLED"] = "1" if memory else "0"
            os.environ["HEADROOM_CCR_ENABLED"] = "1" if ccr else "0"
            app = create_app()
            check(bool(app.state.proxy.memory_handler) == memory, f"Memory switch={memory}")
            check(bool(app.state.proxy.ccr_response_handler) == ccr, f"CCR switch={ccr}")
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, client=("192.0.2.1", 12345)),
                    base_url="http://gateway",
                    timeout=120,
                ) as client:
                    if memory:
                        if ccr:
                            _, text = await chat(client, "Recall contact email", headers=headers)
                            check(EMAIL in text, "memory survives app recreation")
                        before = len(seen)
                        response, text = await chat(
                            client, "SAVE_CONTACT " + EMAIL, headers=headers
                        )
                        check(EMAIL in text, "native memory_save loop restores PII")
                        check(len(seen) >= before + 2, "memory_save was executed, not echoed")
                        check(
                            response.headers["x-headroom-cache"] == "BYPASS",
                            "stateful response caching bypasses mutable memory",
                        )
                        _, text = await chat(client, "Recall contact email", headers=headers)
                        check(EMAIL in text, "memory recalls PII across HTTP requests")
                        _, text = await chat(client, "Recall contact email", headers=other)
                        check(EMAIL not in text, "another credential cannot read saved memory")
                        _, text = await chat(
                            client, "Recall contact email", headers=headers, stream=True
                        )
                        check(EMAIL in text, "memory works through buffered client SSE")
                        before = len(seen)
                        with patch.object(
                            app.state.proxy.memory_handler.backend.redis,
                            "mget",
                            side_effect=ConnectionError("synthetic outage"),
                        ):
                            response = await client.post(
                                "/v1/chat/completions",
                                headers=headers,
                                json={
                                    "model": "test-model",
                                    "messages": [
                                        {"role": "user", "content": "Recall contact email"}
                                    ],
                                },
                            )
                        check(
                            response.status_code == 503 and len(seen) == before,
                            "memory storage failure blocks the upstream request",
                        )
                    if ccr:
                        document = (
                            "The support team reviewed the request carefully and explained "
                            "the available options in detail. The customer asked for a concise "
                            "answer that preserves the essential facts while removing "
                            "repeated background information. "
                        ) * 25
                        document += " Contact email is " + EMAIL
                        messages = [
                            {"role": "user", "content": "CCR_TEST inspect records"},
                            {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_fetch",
                                        "type": "function",
                                        "function": {"name": "fetch_records", "arguments": "{}"},
                                    }
                                ],
                            },
                            {
                                "role": "tool",
                                "tool_call_id": "call_fetch",
                                "content": document,
                            },
                        ]
                        for _ in range(5):
                            messages.extend(
                                [
                                    {"role": "user", "content": "CCR_TEST continue"},
                                    {"role": "assistant", "content": "Inspecting"},
                                ]
                            )
                        messages.append({"role": "user", "content": "CCR_TEST retrieve evidence"})
                        before = len(seen)
                        _, text = await chat(client, "", messages=messages, headers=headers)
                        check(
                            last_hash is not None and len(seen) >= before + 2,
                            "native CCR compression stores source and executes retrieval",
                        )
                        check(EMAIL in text, "CCR-retrieved PII is protected upstream and restored")
                        marker = f"CCR_TEST retrieve <<ccr:{last_hash}>>"
                        _, text = await chat(client, marker, headers=headers, stream=True)
                        check(EMAIL in text, "CCR survives a later request in the same session")
                        _, text = await chat(client, marker, headers=other)
                        check(EMAIL not in text, "another caller cannot redeem a CCR marker")
                        _, text = await chat(
                            client,
                            marker,
                            headers={**headers, "X-Headroom-Session-Id": "different-session"},
                        )
                        check(EMAIL not in text or memory, "CCR session separation is enforced")
        os.environ["HEADROOM_MEMORY_ENABLED"] = "1"
        os.environ["HEADROOM_CCR_ENABLED"] = "0"
        os.environ["HEADROOM_MEMORY_MODE"] = "tool"
        app = create_app()
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("192.0.2.1", 12345)),
                base_url="http://gateway",
                timeout=120,
            ) as client:
                _, text = await chat(client, "RECALL_TOOL contact", headers=headers)
                check(EMAIL in text, "explicit memory_search works in tool mode")
                await chat(client, "UPDATE_CONTACT bob@example.com", headers=headers)
                _, text = await chat(client, "RECALL_TOOL contact", headers=headers)
                check("bob@example.com" in text, "native memory_update changes the saved fact")
                await chat(client, "DELETE_CONTACT", headers=headers)
                _, text = await chat(client, "RECALL_TOOL contact", headers=headers)
                check("bob@example.com" not in text, "native memory_delete removes the saved fact")
        keys = [key async for key in redis.scan_iter(match=f"headroom:{namespace}:*")]
        check(bool(keys), "persistent state was written to Redis")
        for key in keys:
            if await redis.type(key) != b"string":
                continue
            value = await redis.get(key)
            check(EMAIL.encode() not in value, "state at rest is encrypted")
            check(await redis.ttl(key) > 0, "persistent state has a bounded TTL")
        print("Memory/CCR live verification passed; no model provider called.", flush=True)
    finally:
        keys = [key async for key in redis.scan_iter(match=f"headroom:{namespace}:*")]
        if keys:
            await redis.delete(*keys)
        await redis.aclose()
        server.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
