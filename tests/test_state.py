import json
from dataclasses import replace

import httpx
import pytest
from cryptography.fernet import Fernet

from headroom_pii.config import Settings, env_bool
from headroom_pii.errors import InvalidRequest, ProtectionError
from headroom_pii.outbound import install_outbound_guard
from headroom_pii.response_cache import CURRENT_CACHE_SCOPE, CacheScope, RedisResponseCache
from headroom_pii.state import CURRENT_STATE, StateCipher, create_context, source_value
from headroom_pii.streaming import completion_to_sse


@pytest.fixture
def state_settings():
    return replace(
        Settings(),
        memory_enabled=True,
        state_redis_url="redis://localhost/3",
        state_key=Fernet.generate_key().decode(),
    )


@pytest.mark.parametrize("memory,ccr", [(False, False), (True, False), (False, True), (True, True)])
def test_independent_switches(state_settings, memory, ccr):
    settings = replace(state_settings, memory_enabled=memory, ccr_enabled=ccr)
    assert settings.stateful == (memory or ccr)
    assert settings.memory_enabled == memory and settings.ccr_enabled == ccr


@pytest.mark.parametrize(
    "kwargs", [{"state_key": None}, {"state_key": "bad"}, {"state_redis_url": None}]
)
def test_state_fails_closed_on_invalid_configuration(state_settings, kwargs):
    with pytest.raises((ValueError, TypeError)):
        replace(state_settings, **kwargs)


def test_feature_boolean_validation(monkeypatch):
    monkeypatch.setenv("HEADROOM_CCR_ENABLED", "maybe")
    with pytest.raises(ValueError):
        env_bool("HEADROOM_CCR_ENABLED")


def test_identity_and_session_scoping(session, state_settings):
    first = create_context(
        session,
        state_settings,
        {b"authorization": b"Bearer caller-a", b"x-headroom-session-id": b"session-one"},
    )
    same = create_context(
        session,
        state_settings,
        {b"authorization": b"Bearer caller-a", b"x-headroom-session-id": b"session-one"},
    )
    other = create_context(
        session,
        state_settings,
        {b"authorization": b"Bearer caller-b", b"x-headroom-session-id": b"session-one"},
    )
    assert first.principal == same.principal and first.session_id == same.session_id
    assert first.principal != other.principal
    assert "caller-a" not in first.principal and "session-one" not in first.session_id
    with pytest.raises(InvalidRequest):
        create_context(session, state_settings, {})


async def test_encrypted_state_roundtrip_and_binding(session, state_settings):
    alias = await session.protect("alice@example.com")
    ctx = create_context(session, state_settings, {b"authorization": b"Bearer caller"})
    token = CURRENT_STATE.set(ctx)
    try:
        cipher = StateCipher(state_settings)
        raw = cipher.seal({"content": alias}, owner=ctx.principal, purpose="memory")
        assert b"alice@example.com" not in raw and alias.encode() not in raw
        assert cipher.open(raw, owner=ctx.principal, purpose="memory") == {
            "content": "alice@example.com"
        }
        with pytest.raises(ProtectionError):
            cipher.open(raw, owner="other-owner", purpose="memory")
        assert ctx.failed
    finally:
        CURRENT_STATE.reset(token)


async def test_state_materialization_preserves_json_escaping(session, state_settings):
    alias = await session.protect('Alice "A"\nSmith')
    token = CURRENT_STATE.set(
        create_context(session, state_settings, {b"authorization": b"Bearer caller"})
    )
    try:
        text = source_value(json.dumps({"person": alias}))
        assert json.loads(text) == {"person": 'Alice "A"\nSmith'}
    finally:
        CURRENT_STATE.reset(token)


async def test_internal_alias_protection_preserves_known_alias(session):
    alias = await session.protect("alice@example.com")
    text = await session.protect_internal(alias + " alice@example.com")
    assert text.startswith(alias) and "alice@example.com" not in text
    assert await session.restore(text) == "alice@example.com alice@example.com"
    with pytest.raises(ProtectionError):
        await session.protect_internal("[[PII:" + "0" * 32 + "]]")


async def test_owned_memory_ids_are_kept_as_metadata(session, presidio):
    opaque = "12345678901234567890123456789012"
    session.opaque_tokens.add(opaque)
    value = await session.protect_internal("Memory " + opaque + " alice@example.com")
    assert opaque in value and "alice@example.com" not in value
    assert all(opaque not in text for operation, text in presidio.calls if operation == "analyze")
    await session.close()
    assert not session.opaque_tokens


async def test_outbound_guard_redacts_loaded_state(session, state_settings):
    seen = []

    def transport(request):
        seen.append(request.content)
        assert b"alice@example.com" not in request.content
        return httpx.Response(200, json={"ok": True})

    token = CURRENT_STATE.set(
        create_context(session, state_settings, {b"authorization": b"Bearer caller"})
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            install_outbound_guard(client, "http://litellm:4000")
            await client.post(
                "http://litellm:4000/v1/chat/completions",
                json={
                    "model": "test",
                    "messages": [{"role": "user", "content": "alice@example.com"}],
                },
            )
            assert len(seen) == 1
            with pytest.raises(ProtectionError):
                await client.post("https://other.example/v1/chat/completions", json={})
            assert len(seen) == 1
    finally:
        CURRENT_STATE.reset(token)


async def test_outbound_guard_blocks_after_state_failure(session, state_settings):
    ctx = create_context(session, state_settings, {b"authorization": b"Bearer caller"})
    ctx.failed = True
    token = CURRENT_STATE.set(ctx)
    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: pytest.fail("request reached network"))
        ) as client:
            install_outbound_guard(client, "http://litellm:4000")
            with pytest.raises(ProtectionError):
                await client.post("http://litellm:4000/v1/chat/completions", json={})
    finally:
        CURRENT_STATE.reset(token)


def test_buffered_state_sse_preserves_usage():
    result = completion_to_sse(
        {
            "id": "test",
            "model": "test",
            "created": 1,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "restored"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"total_tokens": 3},
        },
        include_usage=True,
    )
    assert result.endswith(b"data: [DONE]\n\n")
    assert b'"content":"restored"' in result and b'"total_tokens":3' in result


async def test_cancelled_memory_retrieval_marks_request_failed(session, state_settings):
    import asyncio

    from headroom_pii.memory import EncryptedMemoryBackend

    backend = EncryptedMemoryBackend(state_settings, embedder=None)
    ctx = create_context(session, state_settings, {b"authorization": b"Bearer caller"})
    token = CURRENT_STATE.set(ctx)

    async def cancelled():
        raise asyncio.CancelledError

    try:
        with pytest.raises(asyncio.CancelledError):
            await backend._guard(cancelled)
        assert ctx.failed
    finally:
        CURRENT_STATE.reset(token)
        await backend.redis.aclose()


async def test_stateful_requests_bypass_response_cache():
    settings = replace(Settings(), cache_redis_url="redis://localhost/1", cache_secret="test")
    cache = RedisResponseCache(settings, upstream="http://litellm:4000")
    token = CURRENT_CACHE_SCOPE.set(CacheScope(b"request", [], stateful=True))
    try:
        assert await cache.get([], "test", partition="owner") is None
    finally:
        CURRENT_CACHE_SCOPE.reset(token)
        await cache.aclose()
