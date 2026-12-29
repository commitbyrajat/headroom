import json
import logging
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from headroom_pii.config import Settings
from headroom_pii.errors import ProtectionError
from headroom_pii.launcher import require_middleware
from headroom_pii.middleware import PiiMiddleware
from headroom_pii.presidio_client import PresidioClient
from headroom_pii.token_store import AliasSession


@pytest.mark.parametrize(
    "result",
    [
        {},
        [{"start": 0, "end": 100, "score": 1, "entity_type": "PII"}],
        [{"start": True, "end": 2, "score": 1, "entity_type": "PII"}],
    ],
)
async def test_invalid_analyzer_results_block(result):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))
    ) as client:
        with pytest.raises(ProtectionError):
            await PresidioClient(Settings(), client).analyze("abc")


async def test_analyzer_overlaps_are_merged():
    result = [
        {"start": 0, "end": 4, "score": 0.9, "entity_type": "PII"},
        {"start": 2, "end": 8, "score": 0.9, "entity_type": "PII"},
    ]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))
    ) as client:
        assert await PresidioClient(Settings(), client).analyze("0123456789") == [(0, 8)]


def operator_handler():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"text": "ciphertext"})

    return handler, seen


async def test_operator_contract():
    handler, seen = operator_handler()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        presidio = PresidioClient(Settings(), client)
        await presidio.encrypt("private", "x" * 32)
        await presidio.decrypt("ciphertext", "x" * 32)
    assert seen[0]["anonymizers"]["DEFAULT"] == {"type": "encrypt", "key": "x" * 32}
    assert seen[1]["deanonymizers"]["DEFAULT"] == {"type": "decrypt", "key": "x" * 32}


@pytest.mark.parametrize("status", [200, 503])
async def test_presidio_audit_logs_contain_only_metadata(caplog, status):
    private = "private-person@example.com"
    key = "sensitive-key-must-not-appear"
    caplog.set_level(logging.INFO, logger="headroom_pii.presidio_client")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(status, json={"text": private, "key": key})
        )
    ) as client:
        presidio = PresidioClient(Settings(), client, purpose="readiness")
        presidio.request_id = "synthetic-request-id"
        if status == 200:
            await presidio._post("http://presidio", "/anonymize", {"text": private, "key": key})
        else:
            with pytest.raises(ProtectionError):
                await presidio._post("http://presidio", "/anonymize", {"text": private, "key": key})
    messages = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == "headroom_pii.presidio_client"
    )
    assert "request_id=synthetic-request-id purpose=readiness" in messages
    assert f"method=POST path=/anonymize http_status={status}" in messages
    assert f"outcome={'success' if status == 200 else 'failure'}" in messages
    assert private not in messages and key not in messages


async def test_presidio_transport_error_does_not_log_exception_details(caplog):
    caplog.set_level(logging.INFO, logger="headroom_pii.presidio_client")

    def unavailable(request):
        raise httpx.ConnectError("private-api-key-in-exception", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as client:
        with pytest.raises(ProtectionError):
            await PresidioClient(Settings(), client).analyze("private-person@example.com")
    assert "http_status=0 outcome=failure" in caplog.text
    assert "private-api-key-in-exception" not in caplog.text
    assert "private-person@example.com" not in caplog.text


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.ttl = None

    def pipeline(self, transaction):
        assert transaction is True
        store = self

        class Pipeline:
            def hset(self, key, alias, value):
                self.record = (key, alias, value)

            def expire(self, key, ttl):
                self.ttl = ttl

            async def execute(self):
                await store.hset(*self.record)
                store.ttl = self.ttl

        return Pipeline()

    async def hset(self, key, alias, value):
        self.data[(key, alias)] = value

    async def hget(self, key, alias):
        return self.data.get((key, alias))

    async def expire(self, key, ttl):
        self.ttl = ttl

    async def delete(self, key):
        self.data = {k: v for k, v in self.data.items() if k[0] != key}


async def test_redis_ciphertext_ttl_and_cleanup(presidio):
    redis = FakeRedis()
    session = AliasSession(presidio, redis)
    alias = await session.protect("alice@example.com")
    assert "alice@example.com" not in str(redis.data)
    assert session.key not in str(redis.data)
    assert redis.ttl == 600
    assert await session.restore(alias) == "alice@example.com"
    await session.close()
    assert not redis.data


async def test_missing_redis_record_blocks(presidio):
    redis = FakeRedis()
    session = AliasSession(presidio, redis)
    alias = await session.protect("alice@example.com")
    redis.data.clear()
    with pytest.raises(ProtectionError):
        await session.restore(alias)


def test_guard_requires_actual_middleware():
    app = SimpleNamespace(state=SimpleNamespace(pii_installed=True), user_middleware=[])
    with pytest.raises(RuntimeError):
        require_middleware(app)
    app.user_middleware = [SimpleNamespace(cls=PiiMiddleware)]
    require_middleware(app)
    app.user_middleware *= 2
    with pytest.raises(RuntimeError):
        require_middleware(app)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"score_threshold": float("nan")},
        {"analyzer_url": "ftp://host"},
        {"max_body_bytes": 0},
        {"alias_ttl_seconds": 100},
    ],
)
def test_invalid_configuration_rejected(kwargs):
    with pytest.raises(ValueError):
        replace(Settings(), **kwargs)
