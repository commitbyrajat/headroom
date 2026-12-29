from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

import httpx
from redis.asyncio import Redis
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import Settings
from .errors import InvalidRequest, ProtectionError
from .payloads import dumps, loads, protect_request, restore_tree
from .presidio_client import PresidioClient
from .response_cache import CURRENT_CACHE_SCOPE, make_cache_scope
from .streaming import restore_sse
from .token_store import AliasSession

log = logging.getLogger(__name__)
CHAT_PATHS = {"/v1/chat/completions", "/chat/completions"}


class PiiMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path, method = scope["path"], scope["method"]
        if path == "/pii/ready" and method == "GET":
            await self.ready(send)
            return
        # An allowlist prevents Headroom's catch-all upstream relay bypassing protection.
        operational_paths = {"/health", "/livez", "/readyz"}
        if self.settings.metrics_enabled:
            operational_paths.add("/metrics")
        if path in operational_paths and method == "GET" and not scope.get("query_string"):
            await self.app(scope, receive, send)
            return
        if path not in CHAT_PATHS or method != "POST" or scope.get("query_string"):
            await self.error(send, 404, "unsupported_route")
            return
        headers = dict(scope.get("headers", []))
        if (
            headers.get(b"content-type", b"").split(b";")[0].lower() != b"application/json"
            or headers.get(b"content-encoding", b"identity").lower() != b"identity"
        ):
            await self.error(send, 415, "json_required")
            return
        async with httpx.AsyncClient(
            timeout=self.settings.timeout_seconds, trust_env=False
        ) as client:
            redis = None
            session = AliasSession(
                PresidioClient(self.settings, client), cache_key=self.settings.response_cache_key
            )
            session.presidio.request_id = session.request_id
            response_started = False

            async def tracked_send(message):
                nonlocal response_started
                if message["type"] == "http.response.start":
                    response_started = True
                    message = {
                        **message,
                        "headers": [
                            *message.get("headers", []),
                            (b"x-headroom-pii-request-id", session.request_id.encode()),
                        ],
                    }
                await send(message)

            try:
                redis = self.make_redis()
                session.redis = redis
                await asyncio.wait_for(
                    self.protected(scope, receive, tracked_send, session),
                    timeout=self.settings.request_timeout_seconds,
                )
            except InvalidRequest:
                await self.error(send, 400, "unsupported_or_invalid_chat_request")
            except Exception:
                if response_started:
                    raise  # A disconnected client cannot receive a second HTTP response.
                # Neither exception values nor tracebacks are safe to log here:
                # dependency exceptions may embed plaintext, keys, or HTTP bodies.
                log.warning("PII protection failed; request blocked")
                await self.error(send, 503, "pii_protection_unavailable")
            finally:
                with suppress(Exception):
                    await session.close()
                if redis is not None:
                    with suppress(Exception):
                        await redis.aclose()

    def make_redis(self) -> Redis | None:
        if not self.settings.redis_url:
            return None
        return Redis.from_url(
            self.settings.redis_url,
            socket_timeout=self.settings.timeout_seconds,
            socket_connect_timeout=self.settings.timeout_seconds,
        )

    async def protected(self, scope: Scope, receive: Receive, send: Send, session: AliasSession):
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                raise InvalidRequest("Invalid ASGI request")
            body.extend(message.get("body", b""))
            if len(body) > self.settings.max_body_bytes:
                await self.error(send, 413, "request_too_large")
                return
            if not message.get("more_body", False):
                break
        try:
            payload = loads(bytes(body))
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise InvalidRequest("Invalid JSON") from exc
        if session.redis is not None:
            await session.redis.ping()
        try:
            protected = await protect_request(payload, session)
        except (ValueError, TypeError, RecursionError) as exc:
            raise InvalidRequest("Invalid payload shape") from exc
        client_stream = bool(protected.get("stream"))
        # Native OpenAI memory/CCR tool continuations execute on the buffered path.
        # The public transport remains SSE when the client requested it.
        if self.settings.stateful and client_stream:
            protected["stream"] = False
            protected.pop("stream_options", None)
        if self.settings.memory_enabled:
            from headroom.memory.tools import get_memory_tools_optimized

            memory_tools = get_memory_tools_optimized()
            reserved = {tool["function"]["name"] for tool in memory_tools}
            tools = protected.get("tools", [])
            if any(tool["function"]["name"] in reserved for tool in tools):
                raise InvalidRequest("Headroom memory tool names are reserved")
            # The gateway owns execution of these tools, including for clients
            # that did not declare any application tools. Headroom otherwise
            # skips its memory path for a tool-free chat client.
            protected["tools"] = tools + memory_tools
        if self.settings.ccr_enabled and any(
            tool["function"]["name"] == "headroom_retrieve" for tool in protected.get("tools", [])
        ):
            raise InvalidRequest("Headroom CCR tool name is reserved")
        encoded = dumps(protected)
        if len(encoded) > self.settings.max_body_bytes:
            await self.error(send, 413, "protected_request_too_large")
            return
        # Never forward arbitrary caller headers or query parameters as hidden PII channels.
        # Authorization is reserved for the operator/client's LiteLLM credential.
        inner_scope = dict(scope)
        inner_scope["headers"] = [
            (key, value)
            for key, value in scope.get("headers", [])
            if key.lower() in {b"authorization", b"content-type"}
        ]
        inner_scope["headers"].append((b"content-length", str(len(encoded)).encode()))
        response_start: Message | None = None
        response_body = bytearray()
        request_sent = False
        response_complete = False

        async def rewritten_receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": encoded, "more_body": False}
            return await receive()

        async def capture(message: Message):
            nonlocal response_start, response_complete
            if response_complete:
                raise ProtectionError("Data after response completion")
            if message["type"] == "http.response.start":
                if response_start is not None:
                    raise ProtectionError("Duplicate response start")
                response_start = message
            elif message["type"] == "http.response.body":
                if response_start is None:
                    raise ProtectionError("Body before response start")
                response_body.extend(message.get("body", b""))
                if len(response_body) > self.settings.max_response_bytes:
                    raise ProtectionError("Upstream response exceeded limit")
                response_complete = not message.get("more_body", False)
            else:
                raise ProtectionError("Unsupported ASGI response")

        cache_scope = None
        cache_token = None
        state_token = None
        ccr_store = None
        state_context = None
        if self.settings.response_cache_url:
            cache_scope = make_cache_scope(session, protected)
            cache_scope.stateful = self.settings.stateful
            cache_token = CURRENT_CACHE_SCOPE.set(cache_scope)
        try:
            if self.settings.stateful:
                from .state import CURRENT_STATE, create_context

                state_context = create_context(session, self.settings, dict(scope["headers"]))
                state_token = CURRENT_STATE.set(state_context)
                # Native prefix replay cannot retain request-scoped PII aliases.
                # Keep its tracker per HTTP request; CCR's encrypted owner/session
                # scope remains stable separately for cross-turn marker retrieval.
                tracker = state_context.principal + ":" + session.request_id
                inner_scope["headers"].append((b"x-headroom-session-id", tracker.encode()))
                if self.settings.ccr_enabled:
                    from headroom.cache.compression_store import set_request_compression_store

                    from .ccr import request_store

                    ccr_store = request_store(state_context)
                    set_request_compression_store(ccr_store)
            await self.app(inner_scope, rewritten_receive, capture)
            if state_context and state_context.failed:
                raise ProtectionError("Protected state operation failed")
        finally:
            if ccr_store is not None:
                from headroom.cache.compression_store import clear_request_compression_store

                clear_request_compression_store()
                ccr_store._backend.close()
            if state_token is not None:
                CURRENT_STATE.reset(state_token)
            if cache_token is not None:
                CURRENT_CACHE_SCOPE.reset(cache_token)
        if response_start is None or not response_complete:
            raise ProtectionError("Incomplete upstream response")
        if response_start["status"] != 200:
            # Upstream errors can echo request bodies. Return a fixed error instead.
            await self.error(send, 502, "upstream_request_failed")
            return
        response_headers = dict(response_start.get("headers", []))
        content_type = response_headers.get(b"content-type", b"").split(b";")[0].lower()
        if response_headers.get(b"content-encoding", b"identity") != b"identity":
            raise ProtectionError("Encoded upstream responses are unsupported")
        try:
            response_format = protected.get("response_format", {})
            json_content = isinstance(response_format, dict) and response_format.get("type") in {
                "json_object",
                "json_schema",
            }
            if content_type == b"application/json" and not protected.get("stream"):
                result = loads(bytes(response_body))
                if not isinstance(result, dict) or not isinstance(result.get("choices"), list):
                    raise ProtectionError("Expected chat completion response")
                internal_tools = set()
                if self.settings.memory_enabled:
                    internal_tools.update(
                        {
                            "memory_save",
                            "memory_search",
                            "memory_update",
                            "memory_delete",
                            "memory_list",
                        }
                    )
                if self.settings.ccr_enabled:
                    internal_tools.add("headroom_retrieve")
                for choice in result["choices"]:
                    for tool in choice.get("message", {}).get("tool_calls", []) or []:
                        if tool.get("function", {}).get("name") in internal_tools:
                            raise ProtectionError("Internal state tool loop did not complete")
                result = await restore_tree(result, session, json_content=json_content)
                if self.settings.stateful and client_stream:
                    from .streaming import completion_to_sse

                    restored = completion_to_sse(
                        result,
                        include_usage=bool(payload.get("stream_options", {}).get("include_usage")),
                    )
                    content_type = b"text/event-stream"
                else:
                    restored = dumps(result)
            elif content_type == b"text/event-stream" and protected.get("stream"):
                restored = await restore_sse(
                    bytes(response_body), session, json_content=json_content
                )
            else:
                raise ProtectionError("Unexpected upstream content type")
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError) as exc:
            raise ProtectionError("Invalid upstream response") from exc
        if len(restored) > self.settings.max_response_bytes:
            raise ProtectionError("Restored response exceeded limit")
        # Nothing has been emitted yet, so decryption failures can still return HTTP 503.
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", content_type),
                    (b"content-length", str(len(restored)).encode()),
                    (b"cache-control", b"no-store"),
                    (b"x-accel-buffering", b"no"),
                    (
                        b"x-headroom-cache",
                        cache_scope.status.encode() if cache_scope else b"DISABLED",
                    ),
                ],
            }
        )
        await send({"type": "http.response.body", "body": restored})

    async def ready(self, send: Send):
        redis = None
        cache_redis = None
        state_redis = None
        async with httpx.AsyncClient(
            timeout=self.settings.timeout_seconds, trust_env=False
        ) as client:
            session = AliasSession(
                PresidioClient(self.settings, client, purpose="readiness"), redis
            )
            session.presidio.request_id = session.request_id
            try:
                redis = self.make_redis()
                session.redis = redis
                if self.settings.response_cache_url:
                    cache_redis = Redis.from_url(
                        self.settings.response_cache_url,
                        socket_timeout=self.settings.timeout_seconds,
                        socket_connect_timeout=self.settings.timeout_seconds,
                    )
                if self.settings.stateful:
                    state_redis = Redis.from_url(
                        self.settings.state_redis_url,
                        socket_timeout=self.settings.timeout_seconds,
                        socket_connect_timeout=self.settings.timeout_seconds,
                    )

                async def probe():
                    if redis is not None:
                        await redis.ping()
                    if cache_redis is not None:
                        await cache_redis.ping()
                    if state_redis is not None:
                        import secrets

                        from .state import StateCipher

                        cipher = StateCipher(self.settings)
                        retention = (
                            max(
                                self.settings.memory_ttl_seconds
                                if self.settings.memory_enabled
                                else 0,
                                self.settings.ccr_ttl_seconds if self.settings.ccr_enabled else 0,
                            )
                            + 60
                        )
                        key_check = f"headroom:{self.settings.state_namespace}:key-check"
                        check_value = cipher.seal({"version": 1}, owner="deployment", purpose="key")
                        await state_redis.set(key_check, check_value, ex=retention, nx=True)
                        if cipher.open(
                            await state_redis.get(key_check), owner="deployment", purpose="key"
                        ) != {"version": 1}:
                            raise ProtectionError("State encryption key changed")
                        await state_redis.expire(key_check, retention, gt=True)
                        nonce = secrets.token_hex(16)
                        key = f"headroom:{self.settings.state_namespace}:probe:{nonce}"
                        try:
                            value = cipher.seal({"probe": "ready"}, owner="probe", purpose="ready")
                            await state_redis.set(key, value, ex=30)
                            read = await state_redis.get(key)
                            if cipher.open(read, owner="probe", purpose="ready") != {
                                "probe": "ready"
                            }:
                                raise ProtectionError("Encrypted state probe failed")
                        finally:
                            await state_redis.delete(key)
                    sample = "headroom-readiness@example.com"
                    protected = await session.protect(sample)
                    if protected == sample or await session.restore(protected) != sample:
                        raise ProtectionError("PII round-trip probe failed")

                await asyncio.wait_for(probe(), timeout=self.settings.timeout_seconds * 3)
                await send(
                    {
                        "type": "http.response.start",
                        "status": 200,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"cache-control", b"no-store"),
                        ],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": dumps(
                            {
                                "status": "ready",
                                "pii_installed": True,
                                "memory_enabled": self.settings.memory_enabled,
                                "ccr_enabled": self.settings.ccr_enabled,
                            }
                        ),
                    }
                )
            except Exception:
                await self.error(send, 503, "pii_not_ready")
            finally:
                with suppress(Exception):
                    await session.close()
                if redis is not None:
                    with suppress(Exception):
                        await redis.aclose()
                if cache_redis is not None:
                    with suppress(Exception):
                        await cache_redis.aclose()
                if state_redis is not None:
                    with suppress(Exception):
                        await state_redis.aclose()

    @staticmethod
    async def error(send: Send, status: int, code: str):
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": dumps({"error": {"code": code}})})
