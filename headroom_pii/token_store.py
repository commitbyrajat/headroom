from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass

from redis.asyncio import Redis

from .errors import InvalidRequest, ProtectionError
from .presidio_client import PresidioClient

ALIAS_PREFIX = "[[PII:"
ALIAS_RE = re.compile(r"\[\[PII:[0-9a-f]{32}\]\]")


@dataclass(frozen=True)
class Record:
    ciphertext: str
    digest: str


class AliasSession:
    """One request's capabilities; no caller-selected tenant/session identifiers."""

    def __init__(
        self,
        presidio: PresidioClient,
        redis: Redis | None = None,
        *,
        cache_key: bytes | None = None,
    ):
        self.presidio = presidio
        self.redis = redis
        self.key = secrets.token_hex(16)  # 32 ASCII bytes, accepted by Presidio AES.
        self.integrity_key = secrets.token_bytes(32)
        self.request_id = secrets.token_hex(24)
        self.records: dict[str, Record] = {}
        self.strings = 0
        self.cache_key = cache_key
        self.cache_fingerprints: dict[str, str] = {}
        # Request-local source values let encrypted state outlive random aliases.
        # Cleared at completion; persistent state only receives encrypted bundles.
        self.originals: dict[str, str] = {}
        self.internal_strings = 0
        self.opaque_tokens: set[str] = set()

    def digest(self, value: str) -> str:
        return hmac.new(self.integrity_key, value.encode(), hashlib.sha256).hexdigest()

    async def protect(self, text: str, *, _internal: bool = False) -> str:
        if _internal:
            self.internal_strings += 1
            count, limit = self.internal_strings, self.presidio.settings.max_strings * 8
        else:
            self.strings += 1
            count, limit = self.strings, self.presidio.settings.max_strings
        if count > limit:
            raise InvalidRequest("Too many strings")
        if ALIAS_PREFIX in text:
            raise InvalidRequest("Reserved alias syntax in input")
        spans = await self.presidio.analyze(text)
        if len(self.records) + len(spans) > self.presidio.settings.max_entities:
            raise InvalidRequest("Too many PII entities")
        for start, end in reversed(spans):
            value = text[start:end]
            alias = f"[[PII:{secrets.token_hex(16)}]]"
            record = Record(await self.presidio.encrypt(value, self.key), self.digest(value))
            self.records[alias] = record
            self.originals[alias] = value
            if self.cache_key:
                self.cache_fingerprints[alias] = hmac.new(
                    self.cache_key, b"entity\0" + value.encode(), hashlib.sha256
                ).hexdigest()
            if self.redis is not None:
                # Set the record and expiry atomically: a crash cannot strand a key
                # without its TTL between separate HSET and EXPIRE commands.
                pipeline = self.redis.pipeline(transaction=True)
                pipeline.hset(self.redis_key, alias, json.dumps(record.__dict__))
                pipeline.expire(self.redis_key, self.presidio.settings.alias_ttl_seconds)
                await pipeline.execute()
            text = text[:start] + alias + text[end:]
        return text

    async def protect_internal(self, text: str) -> str:
        """Protect internally loaded text while preserving this request's aliases."""
        parts = []
        offset = 0
        tokens = [ALIAS_RE.pattern] + [re.escape(value) for value in self.opaque_tokens]
        pattern = re.compile("|".join(tokens))
        for match in pattern.finditer(text):
            if match.group() not in self.records and match.group() not in self.opaque_tokens:
                raise ProtectionError("Unbound alias in internal context")
            parts.extend(
                (await self.protect(text[offset : match.start()], _internal=True), match.group())
            )
            offset = match.end()
        parts.append(await self.protect(text[offset:], _internal=True))
        return "".join(parts)

    @property
    def redis_key(self) -> str:
        return "headroom:pii:" + self.request_id

    async def restore(self, text: str) -> str:
        # Replacement is a single pass. Restored plaintext is never interpreted as aliases.
        parts = []
        offset = 0
        for match in ALIAS_RE.finditer(text):
            alias = match.group()
            if alias not in self.records:
                continue  # Unknown aliases are never looked up or decrypted.
            record = self.records[alias]
            if self.redis is not None:
                stored = await self.redis.hget(self.redis_key, alias)
                if not stored or json.loads(stored) != record.__dict__:
                    raise ProtectionError("Alias store unavailable or changed")
            value = await self.presidio.decrypt(record.ciphertext, self.key)
            if not hmac.compare_digest(self.digest(value), record.digest):
                raise ProtectionError("Decrypted entity did not match")
            parts.extend((text[offset : match.start()], value))
            offset = match.end()
        parts.append(text[offset:])
        return "".join(parts)

    async def close(self):
        try:
            if self.redis is not None:
                await self.redis.delete(self.redis_key)
        finally:
            self.records.clear()
            self.key = ""
            self.integrity_key = b""
            self.cache_fingerprints.clear()
            self.cache_key = None
            self.originals.clear()
            self.opaque_tokens.clear()
