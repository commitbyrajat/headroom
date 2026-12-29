import json
import re
from dataclasses import replace

import httpx
import pytest

from headroom_pii.config import Settings
from headroom_pii.middleware import PiiMiddleware

from .conftest import request


def echo_app(seen, *, status=200):
    async def app(scope, receive, send):
        body = await receive()
        seen.append((scope, json.loads(body["body"])))
        content = seen[-1][1]["messages"][-1]["content"]
        response = {"choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]}
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"x-leaky-header", b"alice@example.com"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": json.dumps(response).encode()})

    return app


async def test_protection_precedes_upstream_and_restores(mock_services):
    seen = []
    app = PiiMiddleware(echo_app(seen), Settings())
    response = await request(app, headers={"X-Secret": "alice@example.com"})
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "alice@example.com"
    assert "alice@example.com" not in json.dumps(seen[0][1])
    assert b"x-secret" not in dict(seen[0][0]["headers"])
    assert "x-leaky-header" not in response.headers
    assert re.fullmatch(r"[0-9a-f]{48}", response.headers["x-headroom-pii-request-id"])


@pytest.mark.parametrize("path", ["/health", "/livez", "/readyz", "/metrics"])
async def test_native_operational_routes_bypass_pii_processing(mock_services, path):
    mock_services.fail = "analyze"

    async def native(scope, receive, send):
        assert scope["path"] == path
        await send({"type": "http.response.start", "status": 503, "headers": []})
        await send({"type": "http.response.body", "body": b"native response"})

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=PiiMiddleware(native, Settings())), base_url="http://test"
    ) as client:
        response = await client.get(path)
    assert response.status_code == 503
    assert response.text == "native response"
    assert not mock_services.calls


async def test_metrics_can_be_disabled(mock_services):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=PiiMiddleware(echo_app([]), replace(Settings(), metrics_enabled=False))
        ),
        base_url="http://test",
    ) as client:
        response = await client.get("/metrics")
    assert response.status_code == 404
    assert not mock_services.calls


@pytest.mark.parametrize("failure", ["analyze", "encrypt"])
async def test_input_failure_does_not_reach_upstream(mock_services, failure):
    mock_services.fail = failure
    seen = []
    response = await request(PiiMiddleware(echo_app(seen), Settings()))
    assert response.status_code == 503
    assert not seen
    assert "secret" not in response.text


@pytest.mark.parametrize("failure", ["decrypt", "wrong"])
async def test_response_failure_sends_no_partial_success(mock_services, failure):
    mock_services.fail = failure
    response = await request(PiiMiddleware(echo_app([]), Settings()))
    assert response.status_code == 503
    assert "alice@example.com" not in response.text


@pytest.mark.parametrize(
    "path",
    [
        "/v1/responses",
        "/v1/embeddings",
        "/v1/messages",
        "/v1/chat/completions/",
        "/anything",
        "/stats",
        "/v1/chat/completions?secret=alice@example.com",
    ],
)
async def test_other_routes_never_forward(mock_services, path):
    seen = []
    response = await request(PiiMiddleware(echo_app(seen), Settings()), path=path)
    assert response.status_code == 404
    assert not seen


async def test_upstream_errors_sanitized(mock_services):
    response = await request(PiiMiddleware(echo_app([], status=500), Settings()))
    assert response.status_code == 502
    assert "alice" not in response.text


async def test_body_limit(mock_services):
    seen = []
    response = await request(PiiMiddleware(echo_app(seen), replace(Settings(), max_body_bytes=20)))
    assert response.status_code == 413 and not seen


async def test_response_limit(mock_services):
    response = await request(
        PiiMiddleware(echo_app([]), replace(Settings(), max_response_bytes=10))
    )
    assert response.status_code == 503


async def test_malformed_payload(mock_services):
    seen = []
    app = PiiMiddleware(echo_app(seen), Settings())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.post(
            "/v1/chat/completions", content=b"{", headers={"Content-Type": "application/json"}
        )
    assert response.status_code == 400 and not seen
