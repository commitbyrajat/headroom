"""Redis adapter for Headroom 0.44.0's proxy cache, before PII restoration.

Cached bodies contain only alias templates. Each hit rebinds those templates to
the current request's aliases; encryption keys and restored PII never enter it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from redis.asyncio import Redis

from .config import Settings
from .payloads import dumps
from .token_store import ALIAS_RE, AliasSession

TEMPLATE_PREFIX = "[[HEADROOM_CACHE:"
TEMPLATE_RE = re.compile(r"\[\[HEADROOM_CACHE:(\d+)\]\]")


@dataclass
class CacheScope:
    canonical_request: bytes
    aliases: list[str]
    status: str = "BYPASS"
    stateful: bool = False


CURRENT_CACHE_SCOPE: ContextVar[CacheScope | None] = ContextVar("pii_cache_scope", default=None)


def make_cache_scope(session: AliasSession, payload: dict) -> CacheScope:
    aliases = list(session.records)
    if aliases and len(session.cache_fingerprints) != len(aliases):
        raise ValueError("Cache fingerprint missing")
    replacements = {alias: f"[[PII:{index:032x}]]" for index, alias in enumerate(aliases)}
    canonical = ALIAS_RE.sub(
        lambda match: replacements.get(match.group(), match.group()), dumps(payload).decode()
    )
    identity = dumps(
        {
            "request": json.loads(canonical),
            "entities": [session.cache_fingerprints[alias] for alias in aliases],
        }
    )
    return CacheScope(identity, aliases)


@dataclass
class CachedReply:
    response_body: bytes
    response_headers: dict[str, str]
    created_at: datetime
    ttl_seconds: int
    hit_count: int = 1
    tokens_saved_per_hit: int = 0


class RedisResponseCache:
    # SET, TTL and bounded LRU bookkeeping are atomic. Every payload has a TTL.
    STORE = """
    redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
    redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', ARGV[3] - ARGV[2])
    redis.call('ZADD', KEYS[2], ARGV[3], KEYS[1])
    local excess = redis.call('ZCARD', KEYS[2]) - tonumber(ARGV[4])
    if excess > 0 then
      local old = redis.call('ZRANGE', KEYS[2], 0, excess - 1)
      for _, key in ipairs(old) do redis.call('DEL', key) end
      redis.call('ZREMRANGEBYRANK', KEYS[2], 0, excess - 1)
    end
    return 1
    """

    def __init__(self, settings: Settings, *, upstream: str):
        self.key_secret = settings.response_cache_key
        if not settings.response_cache_url or not self.key_secret:
            raise ValueError("Redis response cache configuration missing")
        self.redis = Redis.from_url(
            settings.response_cache_url,
            socket_timeout=settings.timeout_seconds,
            socket_connect_timeout=settings.timeout_seconds,
        )
        self.ttl_seconds = settings.cache_ttl_seconds
        self.max_entries = settings.cache_max_entries
        self.max_body_bytes = settings.max_response_bytes
        self.namespace = dumps(
            {
                "upstream": upstream,
                "language": settings.language,
                "threshold": settings.score_threshold,
                "version": 1,
            }
        )
        self.prefix = f"headroom:{settings.cache_namespace}:response:v1:"
        self.index = self.prefix + "index"
        self.metrics = self.prefix + "metrics"
        self.hits = 0
        self.misses = 0

    def _key(self, model: str, partition: str, key_fields: dict) -> str | None:
        scope = CURRENT_CACHE_SCOPE.get()
        if scope is None or not partition or scope.stateful:
            return None
        # The complete validated request covers all output-shaping options. Headroom's
        # partition binds the provider credential and principal; our namespace binds
        # the operator's actual destination and PII policy. The key is a keyed digest,
        # so Redis never receives request text or reusable bare hashes of PII values.
        identity = b"\0".join(
            (self.namespace, model.encode(), partition.encode(), scope.canonical_request)
        )
        return (
            self.prefix
            + hmac.new(self.key_secret, b"response\0" + identity, hashlib.sha256).hexdigest()
        )

    async def get(self, messages, model, *, partition, **key_fields):
        scope = CURRENT_CACHE_SCOPE.get()
        key = self._key(model, partition, key_fields)
        if key is None:
            return None
        raw = await self.redis.get(key)
        if raw is None:
            self.misses += 1
            scope.status = "MISS"
            await self.redis.hincrby(self.metrics, "misses", 1)
            return None
        try:
            envelope = json.loads(raw)
            body = base64.b64decode(envelope["body"], validate=True).decode()
            if envelope["aliases"] != len(scope.aliases):
                raise ValueError("Alias count mismatch")
            body = TEMPLATE_RE.sub(lambda match: scope.aliases[int(match[1])], body).encode()
            created_at = datetime.fromtimestamp(envelope["created"])
            if len(body) > self.max_body_bytes:
                raise ValueError("Cached body too large")
        except (ValueError, KeyError, TypeError, IndexError, UnicodeError):
            await self.redis.delete(key)
            scope.status = "MISS"
            return None
        self.hits += 1
        scope.status = "HIT"
        await self.redis.zadd(self.index, {key: time.time()})
        await self.redis.hincrby(self.metrics, "hits", 1)
        return CachedReply(
            body,
            {"content-type": "application/json"},
            created_at,
            self.ttl_seconds,
            tokens_saved_per_hit=envelope.get("tokens_saved", 0),
        )

    async def set(
        self,
        messages,
        model,
        response_body,
        response_headers,
        tokens_saved=0,
        *,
        partition,
        **key_fields,
    ):
        scope = CURRENT_CACHE_SCOPE.get()
        key = self._key(model, partition, key_fields)
        if key is None or len(response_body) > self.max_body_bytes:
            return
        # Keep Headroom's incomplete/tool-call cache veto. A response with an active
        # function invocation must be generated again, never replayed to execute twice.
        from headroom.proxy.semantic_cache import _is_cacheable_reply

        if not _is_cacheable_reply(response_body):
            return
        text = response_body.decode()
        if TEMPLATE_PREFIX in text:
            return  # Never interpret a model-generated template as our own binding.
        replacements = {
            alias: f"[[HEADROOM_CACHE:{index}]]" for index, alias in enumerate(scope.aliases)
        }
        text = ALIAS_RE.sub(lambda match: replacements.get(match.group(), match.group()), text)
        envelope = dumps(
            {
                "body": base64.b64encode(text.encode()).decode(),
                "created": time.time(),
                "aliases": len(scope.aliases),
                "tokens_saved": tokens_saved,
            }
        )
        await self.redis.eval(
            self.STORE,
            2,
            key,
            self.index,
            envelope,
            self.ttl_seconds,
            time.time(),
            self.max_entries,
        )

    async def stats(self):
        counters = await self.redis.hgetall(self.metrics)
        keys = await self.redis.zrange(self.index, 0, -1)
        pipeline = self.redis.pipeline()
        for key in keys:
            pipeline.exists(key)
        present = await pipeline.execute()
        expired = [key for key, exists in zip(keys, present, strict=True) if not exists]
        if expired:
            await self.redis.zrem(self.index, *expired)
        return {
            "backend": "redis",
            "entries": sum(bool(exists) for exists in present),
            "max_entries": self.max_entries,
            "ttl_seconds": self.ttl_seconds,
            "total_hits": int(counters.get(b"hits", 0)),
            "misses": int(counters.get(b"misses", 0)),
        }

    async def clear(self):
        keys = await self.redis.zrange(self.index, 0, -1)
        await self.redis.delete(*keys, self.index, self.metrics)

    def get_memory_stats(self):
        from headroom.memory.tracker import ComponentStats

        return ComponentStats(
            name="semantic_cache",
            entry_count=0,
            size_bytes=0,
            budget_bytes=None,
            hits=self.hits,
            misses=self.misses,
            evictions=0,
        )

    async def aclose(self):
        await self.redis.aclose()
