from __future__ import annotations

from fastapi import FastAPI

from .config import Settings
from .middleware import PiiMiddleware
from .response_cache import RedisResponseCache


def install(app: FastAPI, config) -> None:
    settings = Settings.from_env()
    # Native tools stay in Headroom; content persistence is protected by our adapters.
    for field in (
        "prefix_freeze_enabled",
        "traffic_learning_enabled",
        "log_requests",
        "log_full_messages",
    ):
        setattr(config, field, False)
    config.cache_enabled = bool(settings.response_cache_url)
    if settings.response_cache_url:
        app.state.proxy.cache = RedisResponseCache(settings, upstream=config.openai_api_url or "")
    from headroom.proxy.identity import set_identity_resolver

    from .state import identity_resolver

    set_identity_resolver(identity_resolver if settings.stateful else None)
    if settings.memory_enabled:
        from .memory import create_handler

        app.state.proxy.memory_handler = create_handler(settings)
    app.add_middleware(PiiMiddleware, settings=settings)
    app.state.pii_installed = True
    app.state.pii_settings = settings
