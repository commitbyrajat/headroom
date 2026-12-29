import json
from dataclasses import replace

import pytest

from headroom_pii.config import Settings
from headroom_pii.payloads import protect_request
from headroom_pii.response_cache import CURRENT_CACHE_SCOPE, RedisResponseCache, make_cache_scope
from headroom_pii.token_store import AliasSession


async def protected(presidio, value, *, temperature=0):
    session = AliasSession(presidio, cache_key=b"test-key" * 4)
    payload = await protect_request(
        {
            "model": "test",
            "temperature": temperature,
            "messages": [{"role": "user", "content": value}],
        },
        session,
    )
    return session, make_cache_scope(session, payload)


async def test_identical_pii_canonicalizes_across_fresh_aliases(presidio):
    first, left = await protected(presidio, "alice@example.com")
    second, right = await protected(presidio, "alice@example.com")
    assert left.aliases != right.aliases
    assert first.key != second.key
    assert left.canonical_request == right.canonical_request
    assert b"alice@example.com" not in left.canonical_request


async def test_distinct_pii_values_have_distinct_cache_identity(presidio):
    _, left = await protected(presidio, "alice@example.com")
    _, right = await protected(presidio, 'Alice "A"\nSmith')
    assert (
        json.loads(left.canonical_request)["request"]
        == json.loads(right.canonical_request)["request"]
    )
    assert left.canonical_request != right.canonical_request


async def test_generation_options_are_part_of_cache_identity(presidio):
    _, left = await protected(presidio, "alice@example.com", temperature=0)
    _, right = await protected(presidio, "alice@example.com", temperature=1)
    assert left.canonical_request != right.canonical_request


async def test_credential_and_upstream_partitioning(presidio):
    _, scope = await protected(presidio, "alice@example.com")
    cache = RedisResponseCache(
        replace(Settings(), cache_redis_url="redis://localhost/1", cache_secret="test-secret"),
        upstream="http://litellm:4000",
    )
    token = CURRENT_CACHE_SCOPE.set(scope)
    try:
        assert cache._key("test", "caller-a", {}) != cache._key("test", "caller-b", {})
        assert cache._key("other-model", "caller-a", {}) != cache._key("test", "caller-a", {})
        assert cache._key("test", "", {}) is None
    finally:
        CURRENT_CACHE_SCOPE.reset(token)
        await cache.aclose()
    assert cache._key("test", "caller-a", {}) is None


def test_cache_requires_a_secret():
    settings = replace(Settings(), cache_redis_url="redis://localhost/1")
    with pytest.raises(ValueError):
        _ = settings.response_cache_key


def test_cache_can_be_disabled():
    settings = replace(Settings(), redis_url="redis://localhost", response_cache_enabled=False)
    assert settings.response_cache_url is None and settings.response_cache_key is None
