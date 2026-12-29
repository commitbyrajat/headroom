"""Protect every native internal memory/CCR continuation at the HTTP boundary."""

from __future__ import annotations

import httpx

from .errors import ProtectionError
from .payloads import dumps, loads
from .state import CURRENT_STATE


async def protect_tree(value, session, *, key="", depth=0):
    if depth > 64:
        raise ProtectionError("Internal context nesting exceeded")
    if isinstance(value, str):
        if key in {"arguments", "content"}:
            try:
                parsed = loads(value)
                if key == "arguments" or isinstance(parsed, (dict, list)):
                    return dumps(await protect_tree(parsed, session, depth=depth + 1)).decode()
            except ValueError:
                if key == "arguments":
                    raise ProtectionError("Invalid internally generated tool arguments") from None
        protected = await session.protect_internal(value)
        if key in {"model", "role", "type", "id", "name", "tool_call_id"} and protected != value:
            raise ProtectionError("PII in internal protocol identifiers")
        return protected
    if isinstance(value, list):
        return [await protect_tree(item, session, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        result = {}
        for name, item in value.items():
            if await session.protect_internal(name) != name:
                raise ProtectionError("PII in internally loaded JSON keys")
            result[name] = await protect_tree(item, session, key=name, depth=depth + 1)
        return result
    return value


def install_outbound_guard(client: httpx.AsyncClient, upstream: str):
    origin = httpx.URL(upstream)

    async def guard(request: httpx.Request):
        if request.method != "POST":
            return
        ctx = CURRENT_STATE.get()
        if ctx is None:
            raise ProtectionError("Internal LLM request has no protection context")
        try:
            if ctx.failed:
                raise ProtectionError("A protected state operation failed")
            if (request.url.scheme, request.url.host, request.url.port) != (
                origin.scheme,
                origin.host,
                origin.port,
            ):
                raise ProtectionError("Internal LLM destination changed")
            base = origin.path.rstrip("/")
            if request.url.path not in {base + "/v1/chat/completions", base + "/chat/completions"}:
                raise ProtectionError("Unsupported internal LLM route")
            if request.url.query:
                raise ProtectionError("Internal request query parameters are unsupported")
            raw = await request.aread()
            if len(raw) > ctx.settings.max_response_bytes:
                raise ProtectionError("Internal LLM request exceeded limit")
            body = dumps(await protect_tree(loads(raw), ctx.session))
            if len(body) > ctx.settings.max_response_bytes:
                raise ProtectionError("Protected internal request exceeded limit")
            request.stream = httpx.ByteStream(body)
            # HTTPX caches the read body; synchronize that cache with the wire stream.
            request._content = body
            request.headers["content-length"] = str(len(body))
        except Exception as exc:
            ctx.failed = True
            raise ProtectionError("Internal context protection failed") from exc

    client.event_hooks["request"].append(guard)
