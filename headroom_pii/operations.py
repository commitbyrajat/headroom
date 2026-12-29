"""Public operational routes around Headroom's authenticated data plane."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse

from .middleware import PiiMiddleware

NATIVE_PATHS = frozenset({"/livez", "/readyz", "/health", "/metrics"})


class PublicOperationsMiddleware:
    def __init__(self, app, *, endpoints, settings):
        self.app = app
        self.endpoints = endpoints
        self.settings = settings
        self.pii = PiiMiddleware(app, settings)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in NATIVE_PATHS | {"/pii/ready"}:
            await self.app(scope, receive, send)
            return
        if scope["method"] != "GET" or scope.get("query_string"):
            await JSONResponse({"error": "unsupported_route"}, status_code=404)(
                scope, receive, send
            )
            return
        path = scope["path"]
        if path == "/pii/ready":
            await self.pii.ready(send)
            return
        if path == "/metrics" and not self.settings.metrics_enabled:
            await JSONResponse({"error": "unsupported_route"}, status_code=404)(
                scope, receive, send
            )
            return
        # Reuse native handlers, including their status codes and health checks.
        # This explicit public surface omits the native metrics auth dependency;
        # all other paths continue through Headroom's full authentication stack.
        endpoint = self.endpoints[path]
        response = (
            await endpoint(Request(scope, receive)) if path == "/health" else await endpoint()
        )
        await response(scope, receive, send)


def install_public_operations(app, settings):
    endpoints = {
        route.path: route.endpoint
        for route in app.routes
        if getattr(route, "path", None) in NATIVE_PATHS
    }
    if set(endpoints) != NATIVE_PATHS:
        raise RuntimeError("Native operational endpoints missing; refusing to serve")
    app.add_middleware(PublicOperationsMiddleware, endpoints=endpoints, settings=settings)
