"""Guarded app factory: verify installation before Uvicorn can bind a socket."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

import uvicorn

from .config import Settings
from .middleware import PiiMiddleware


def require_middleware(app):
    entries = [entry for entry in app.user_middleware if entry.cls is PiiMiddleware]
    if not getattr(app.state, "pii_installed", False) or len(entries) != 1:
        raise RuntimeError("Mandatory PII extension did not install; refusing to serve")


def create_app():
    # Validate before entering Headroom's fail-open extension loader.
    settings = Settings.from_env()
    from headroom.proxy.server import ProxyConfig
    from headroom.proxy.server import create_app as headroom_app

    upstream = os.getenv("LITELLM_BASE_URL", "http://127.0.0.1:4000")
    if not upstream.startswith(("http://", "https://")):
        raise ValueError("LITELLM_BASE_URL must use HTTP(S)")
    config = ProxyConfig(
        host=os.getenv("HEADROOM_PII_HOST", "127.0.0.1"),
        port=int(os.getenv("HEADROOM_PII_PORT", "8788")),
        # In 0.44.0 this selects direct HTTP forwarding. backend="openai"
        # instead instantiates an embedded LiteLLM provider backend that ignores
        # openai_api_url and can route to OpenAI itself.
        backend="anthropic",
        openai_api_url=upstream.rstrip("/"),
        # The generic /health upstream probe follows the historical backend
        # field, so direct both provider bases at the same local LiteLLM service.
        anthropic_api_url=upstream.rstrip("/"),
        image_optimize=False,
        proxy_extensions=["pii"],
        proxy_token=os.getenv("HEADROOM_PROXY_TOKEN") or None,
        cache_enabled=bool(settings.response_cache_url),
        cache_ttl_seconds=settings.cache_ttl_seconds,
        cache_max_entries=settings.cache_max_entries,
        prefix_freeze_enabled=False,
        memory_enabled=settings.memory_enabled,
        memory_db_path="/home/pii/.headroom/memory.db",
        memory_storage_mode="user",
        memory_mode=settings.memory_mode,
        traffic_learning_enabled=False,
        log_requests=False,
        log_full_messages=False,
        stateless=not settings.memory_enabled,
        offline=True,
        discover_pipeline_extensions=False,
        subscription_tracking_enabled=False,
        periodic_toin_stats_enabled=False,
        ccr_inject_tool=settings.ccr_enabled,
        ccr_inject_marker=settings.ccr_enabled,
        ccr_handle_responses=settings.ccr_enabled,
        ccr_max_retrieval_rounds=settings.ccr_max_rounds,
        ccr_context_tracking=False,
        ccr_proactive_expansion=False,
        disable_kompress=False,
        disable_kompress_fallback=False,
    )
    app = headroom_app(config)
    require_middleware(app)
    from .operations import install_public_operations

    install_public_operations(app, settings)
    if app.state.proxy.anthropic_backend is not None:
        raise RuntimeError("Direct HTTP forwarding required; refusing translated provider backend")
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        require_middleware(app)
        # Prove the actual middleware route is present and all protection dependencies
        # work before completing startup. The socket is not accepting requests yet.
        sent = []
        middleware = PiiMiddleware(app, app.state.pii_settings)
        await middleware.ready(lambda_message_sender(sent))
        if not sent or sent[0].get("status") != 200:
            raise RuntimeError("PII readiness check failed; refusing to serve")
        try:
            async with original_lifespan(app):
                if settings.stateful:
                    from .outbound import install_outbound_guard

                    install_outbound_guard(app.state.proxy.http_client, upstream)
                if settings.memory_enabled:
                    handler = app.state.proxy.memory_handler
                    await handler.ensure_initialized()
                    if not handler.initialized:
                        raise RuntimeError("Mandatory protected memory did not initialize")
                yield
        finally:
            cache = app.state.proxy.cache
            if cache is not None and hasattr(cache, "aclose"):
                await cache.aclose()

    app.router.lifespan_context = lifespan
    return app


def lambda_message_sender(messages):
    async def append(message):
        messages.append(message)

    return append


def main():
    uvicorn.run(
        "headroom_pii.launcher:create_app",
        factory=True,
        host=os.getenv("HEADROOM_PII_HOST", "127.0.0.1"),
        port=int(os.getenv("HEADROOM_PII_PORT", "8788")),
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
