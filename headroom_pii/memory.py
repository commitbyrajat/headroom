"""Native Headroom memory tools with encrypted Redis storage and local search."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime

from redis.asyncio import Redis

from .bounded_state import STORE_ITEM
from .errors import ProtectionError
from .state import CURRENT_STATE, StateCipher, context, source_value
from .token_store import ALIAS_RE


class EncryptedMemoryBackend:
    def __init__(self, settings, embedder):
        self.settings = settings
        self.embedder = embedder
        self.cipher = StateCipher(settings)
        self.redis = Redis.from_url(
            settings.state_redis_url,
            socket_timeout=settings.timeout_seconds,
            socket_connect_timeout=settings.timeout_seconds,
        )

    def _owner(self, user_id=None):
        ctx = context()
        if user_id is not None and user_id != ctx.principal:
            ctx.failed = True
            raise ProtectionError("Memory principal mismatch")
        return ctx.principal

    def _prefix(self, owner):
        return f"headroom:{self.settings.state_namespace}:memory:{owner}:"

    async def _guard(self, operation):
        try:
            return await operation()
        except asyncio.CancelledError:
            ctx = CURRENT_STATE.get()
            if ctx:
                ctx.failed = True
            raise
        except Exception as exc:
            ctx = CURRENT_STATE.get()
            if ctx:
                ctx.failed = True
            raise ProtectionError("Encrypted memory operation failed") from exc

    def _memory(self, row):
        from headroom.memory.models import Memory

        ctx = CURRENT_STATE.get()
        if ctx:
            ctx.session.opaque_tokens.add(row["id"])
        return Memory(
            id=row["id"],
            user_id=row["owner"],
            content=row["content"],
            created_at=datetime.fromtimestamp(row["created"], UTC),
            importance=row["importance"],
            metadata=row.get("metadata", {}),
        )

    async def _rows(self, owner):
        prefix = self._prefix(owner)
        keys = [key async for key in self.redis.scan_iter(match=prefix + "entry:*")]
        # Capacity is bounded per credential owner; records expire natively in Redis.
        rows = []
        for start in range(0, len(keys), 100):
            for raw in await self.redis.mget(keys[start : start + 100]):
                if raw:
                    rows.append(self.cipher.open(raw, owner=owner, purpose="memory"))
        return rows

    async def save_memory(self, content, user_id, importance=0.5, metadata=None, **kwargs):
        async def save():
            owner = self._owner(user_id)
            if not isinstance(content, str) or not content or len(content) > 65_536:
                raise ProtectionError("Memory content must be nonempty bounded text")
            vector = await self.embedder.embed(ALIAS_RE.sub("[redacted]", content))
            row = {
                "id": uuid.uuid4().hex,
                "owner": owner,
                "content": source_value(content),
                "created": time.time(),
                "importance": float(importance),
                "metadata": metadata or {},
                "embedding": vector.tolist(),
            }
            raw = self.cipher.seal(row, owner=owner, purpose="memory")
            stored = await self.redis.eval(
                STORE_ITEM,
                2,
                self._prefix(owner) + "entry:" + row["id"],
                self._prefix(owner) + "index",
                raw,
                self.settings.memory_ttl_seconds,
                time.time(),
                self.settings.memory_max_entries,
            )
            if not stored:
                raise ProtectionError("Memory capacity reached; delete an entry first")
            return self._memory(row)

        return await self._guard(save)

    async def search_memories(self, query, user_id, top_k=5, **kwargs):
        async def search():
            import numpy as np
            from headroom.memory.ports import MemorySearchResult

            owner = self._owner(user_id)
            rows = await self._rows(owner)
            if not rows:
                return []
            vector = await self.embedder.embed(ALIAS_RE.sub("[redacted]", query)) if query else None
            results = []
            for row in rows:
                if vector is None:
                    score = 1.0
                else:
                    stored = np.asarray(row["embedding"], dtype=np.float32)
                    denom = float(np.linalg.norm(vector) * np.linalg.norm(stored))
                    score = float(np.dot(vector, stored) / denom) if denom else 0.0
                results.append(MemorySearchResult(memory=self._memory(row), score=score))
            results.sort(key=lambda result: (result.score, result.memory.created_at), reverse=True)
            return results[: max(1, min(100, int(top_k)))]

        return await self._guard(search)

    async def list_memories(self, user_id, limit=10):
        return await self.search_memories("", user_id, top_k=limit)

    async def get_user_memories(self, user_id, **kwargs):
        return [result.memory for result in await self.list_memories(user_id, limit=100)]

    async def update_memory(self, memory_id, new_content, user_id, reason=None):
        async def update():
            owner = self._owner(user_id)
            key = self._prefix(owner) + "entry:" + memory_id
            raw = await self.redis.get(key)
            if raw is None:
                raise ProtectionError("Memory not found")
            row = self.cipher.open(raw, owner=owner, purpose="memory")
            if not isinstance(new_content, str) or not new_content or len(new_content) > 65_536:
                raise ProtectionError("Invalid updated memory")
            vector = await self.embedder.embed(ALIAS_RE.sub("[redacted]", new_content))
            row["content"] = source_value(new_content)
            row["embedding"] = vector.tolist()
            # Preserve original creation and retention; an update does not extend TTL.
            ttl = await self.redis.ttl(key)
            if ttl <= 0:
                raise ProtectionError("Memory expired")
            await self.redis.set(key, self.cipher.seal(row, owner=owner, purpose="memory"), ex=ttl)
            return self._memory(row)

        return await self._guard(update)

    async def delete_memory(self, memory_id):
        async def delete():
            owner = self._owner()
            key = self._prefix(owner) + "entry:" + memory_id
            pipe = self.redis.pipeline(transaction=True)
            pipe.delete(key)
            pipe.zrem(self._prefix(owner) + "index", key)
            deleted, _ = await pipe.execute()
            return bool(deleted)

        return await self._guard(delete)

    async def prepare_search_query(self, user_text, *parts):
        async def prepare():
            return await self.embedder.prepare_query(user_text, "\n".join(parts))

        return await self._guard(prepare)

    async def record_access(self, ids):
        return None

    async def close(self):
        await self.redis.aclose()
        await self.embedder.close()


def create_handler(settings):
    from headroom.memory.adapters.embedders import OnnxLocalEmbedder
    from headroom.memory.storage_router import MemoryStorageMode
    from headroom.proxy.memory_handler import MemoryConfig, MemoryHandler, MemoryMode

    class ProtectedMemoryHandler(MemoryHandler):
        async def _execute_memory_tool(
            self, tool_name, input_data, user_id, provider="anthropic", *, request_context=None
        ):
            from .outbound import protect_tree

            ctx = context()
            try:
                if tool_name in {"memory_update", "memory_delete"}:
                    import re

                    memory_id = source_value(input_data.get("memory_id", ""))
                    if not isinstance(memory_id, str) or not re.fullmatch(
                        r"[0-9a-f]{32}", memory_id
                    ):
                        raise ProtectionError("Invalid memory identifier")
                    await self.ensure_initialized()
                    owned_key = self._backend._prefix(ctx.principal) + "entry:" + memory_id
                    if not await self._backend.redis.exists(owned_key):
                        raise ProtectionError("Memory identifier not owned or expired")
                    ctx.session.opaque_tokens.add(memory_id)
                    input_data = {**input_data, "memory_id": memory_id}
                safe_input = await protect_tree(input_data, ctx.session)
                return await super()._execute_memory_tool(
                    tool_name, safe_input, user_id, provider, request_context=request_context
                )
            except Exception as exc:
                ctx.failed = True
                raise ProtectionError("Memory tool protection failed") from exc

        async def _init_backend_locked(self):
            embedder = OnnxLocalEmbedder()
            backend = EncryptedMemoryBackend(settings, embedder)
            try:
                await backend.redis.ping()
                await embedder.embed("Headroom memory readiness")
            except Exception:
                await backend.close()
                raise ProtectionError("Protected memory backend could not initialize") from None
            self._backend = backend
            self._router = None  # Credential principal is the physical Redis partition.
            self._initialized = True

        async def warmup_embedder(self):
            await self.ensure_initialized()
            return self._initialized

        def health_status(self):
            return {
                **super().health_status(),
                "backend": "encrypted-redis",
                "embedding_backend": "onnx",
                "scope": "provider-credential",
            }

    return ProtectedMemoryHandler(
        MemoryConfig(
            enabled=True,
            storage_mode=MemoryStorageMode.USER,
            mode=MemoryMode(settings.memory_mode),
            inject_tools=True,
            inject_context=True,
            top_k=settings.memory_top_k,
            min_similarity=settings.memory_min_similarity,
        )
    )
