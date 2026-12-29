from dataclasses import replace

import httpx
import pytest
from starlette.responses import JSONResponse, PlainTextResponse

from headroom_pii.config import Settings
from headroom_pii.operations import PublicOperationsMiddleware


def public_app(settings=None):
    async def authenticated_app(scope, receive, send):
        await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)

    async def livez():
        return JSONResponse({"alive": True})

    async def readyz():
        return JSONResponse({"ready": False}, status_code=503)

    async def health(request):
        return JSONResponse({"path": request.url.path})

    async def metrics():
        return PlainTextResponse("headroom_tokens_output_total 10\n")

    return PublicOperationsMiddleware(
        authenticated_app,
        endpoints={"/livez": livez, "/readyz": readyz, "/health": health, "/metrics": metrics},
        settings=settings or Settings(),
    )


@pytest.mark.parametrize(
    "path,status", [("/livez", 200), ("/readyz", 503), ("/health", 200), ("/metrics", 200)]
)
async def test_operational_endpoints_are_public_and_preserve_native_status(path, status):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public_app()), base_url="http://test"
    ) as client:
        response = await client.get(path)
    assert response.status_code == status


async def test_public_pii_readiness_bypasses_authentication(monkeypatch):
    async def ready(self, send):
        await send({"type": "http.response.start", "status": 503, "headers": []})
        await send({"type": "http.response.body", "body": b"pii unavailable"})

    monkeypatch.setattr("headroom_pii.middleware.PiiMiddleware.ready", ready)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public_app()), base_url="http://test"
    ) as client:
        response = await client.get("/pii/ready")
    assert response.status_code == 503 and response.text == "pii unavailable"


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/models", "/metrics/extra"])
async def test_public_operations_do_not_bypass_data_plane_authentication(path):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public_app()), base_url="http://test"
    ) as client:
        response = await client.post(path, json={})
    assert response.status_code == 401


@pytest.mark.parametrize("path", ["/metrics?text=secret", "/readyz?text=secret"])
async def test_operational_query_parameters_are_rejected(path):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public_app()), base_url="http://test"
    ) as client:
        response = await client.get(path)
    assert response.status_code == 404


async def test_disabled_metrics_are_not_public():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public_app(replace(Settings(), metrics_enabled=False))),
        base_url="http://test",
    ) as client:
        response = await client.get("/metrics")
    assert response.status_code == 404
