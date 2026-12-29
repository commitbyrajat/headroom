"""Request-scoped native CCR store backed by encrypted, scoped Redis entries."""

from __future__ import annotations

from dataclasses import asdict

from redis import Redis

from .bounded_state import STORE_ITEM
from .errors import ProtectionError
from .state import StateCipher, StateContext


class EncryptedCCRBackend:
    expires_entries = True

    def __init__(self, ctx: StateContext):
        self.ctx = ctx
        self.cipher = StateCipher(ctx.settings)
        self.redis = Redis.from_url(
            ctx.settings.state_redis_url,
            socket_timeout=ctx.settings.timeout_seconds,
            socket_connect_timeout=ctx.settings.timeout_seconds,
        )
        self.owner = ctx.principal + ":" + ctx.session_id
        self.prefix = f"headroom:{ctx.settings.state_namespace}:ccr:{self.owner}:"
        self.entry_prefix = self.prefix + "entry:"

    def _call(self, operation):
        try:
            return operation()
        except Exception:
            self.ctx.failed = True
            raise ProtectionError("Encrypted CCR operation failed") from None

    def get(self, hash_key):
        from headroom.cache.compression_store import CompressionEntry

        def read():
            data = self.redis.get(self.entry_prefix + hash_key)
            if data is None:
                return None
            return CompressionEntry(**self.cipher.open(data, owner=self.owner, purpose="ccr"))

        return self._call(read)

    def set(self, hash_key, entry):
        def write():
            value = self.cipher.seal(asdict(entry), owner=self.owner, purpose="ccr")
            # Bound every write by remaining retention, including retrieval metadata updates.
            import time

            ttl = max(1, int(entry.created_at + entry.ttl - time.time()))
            key = self.entry_prefix + hash_key
            if not self.redis.eval(
                STORE_ITEM,
                2,
                key,
                self.prefix + "index",
                value,
                ttl,
                time.time(),
                self.ctx.settings.ccr_max_entries,
            ):
                raise ProtectionError("CCR session capacity reached")
            return True

        return self._call(write)

    def delete(self, hash_key):
        def remove():
            key = self.entry_prefix + hash_key
            pipe = self.redis.pipeline(transaction=True)
            pipe.delete(key)
            pipe.zrem(self.prefix + "index", key)
            deleted, _ = pipe.execute()
            return bool(deleted)

        return self._call(remove)

    def exists(self, hash_key):
        return bool(self._call(lambda: self.redis.exists(self.entry_prefix + hash_key)))

    def keys(self):
        return [
            key.decode()[len(self.entry_prefix) :]
            for key in self._call(lambda: list(self.redis.scan_iter(match=self.entry_prefix + "*")))
        ]

    def count(self):
        return len(self.keys())

    def clear(self):
        keys = self.keys()
        if keys:
            self._call(
                lambda: self.redis.delete(
                    *(self.entry_prefix + key for key in keys), self.prefix + "index"
                )
            )

    def items(self):
        return [(key, entry) for key in self.keys() if (entry := self.get(key)) is not None]

    def get_stats(self):
        return {"entry_count": self.count(), "backend_type": "encrypted-redis"}

    def close(self):
        self.redis.close()


def request_store(ctx: StateContext):
    from headroom.cache.compression_store import CompressionStore

    return CompressionStore(
        max_entries=ctx.settings.ccr_max_entries,
        default_ttl=ctx.settings.ccr_ttl_seconds,
        enable_feedback=False,
        backend=EncryptedCCRBackend(ctx),
    )
