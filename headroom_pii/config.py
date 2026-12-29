from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name, "1" if default else "0").strip().lower()
    if value not in {"0", "1", "false", "true", "no", "yes", "off", "on"}:
        raise ValueError(f"{name} must be a boolean")
    return value in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    analyzer_url: str = "http://127.0.0.1:5002"
    anonymizer_url: str = "http://127.0.0.1:5001"
    language: str = "en"
    score_threshold: float = 0.35
    timeout_seconds: float = 10
    request_timeout_seconds: float = 300
    max_body_bytes: int = 1_048_576
    max_response_bytes: int = 4_194_304
    max_strings: int = 512
    max_entities: int = 256
    redis_url: str | None = None
    alias_ttl_seconds: int = 600
    cache_redis_url: str | None = None
    response_cache_enabled: bool = True
    cache_ttl_seconds: int = 3600
    cache_max_entries: int = 1000
    cache_secret: str | None = field(default=None, repr=False)
    cache_namespace: str = "pii"
    memory_enabled: bool = False
    ccr_enabled: bool = False
    state_redis_url: str | None = None
    state_key: str | None = field(default=None, repr=False)
    state_namespace: str = "pii-state"
    memory_mode: str = "auto_tail"
    memory_ttl_seconds: int = 2_592_000
    memory_max_entries: int = 1000
    memory_top_k: int = 5
    memory_min_similarity: float = 0.3
    ccr_ttl_seconds: int = 1800
    ccr_max_entries: int = 1000
    ccr_max_rounds: int = 3
    metrics_enabled: bool = True

    def __post_init__(self):
        for url in (self.analyzer_url, self.anonymizer_url):
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError("Presidio URLs must use HTTP(S)")
            if parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError("Presidio URLs must not contain credentials, queries or fragments")
        if not math.isfinite(self.score_threshold) or not 0 <= self.score_threshold <= 1:
            raise ValueError("PII_SCORE_THRESHOLD must be in [0,1]")
        for value in (self.timeout_seconds, self.request_timeout_seconds):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("PII timeouts must be positive")
        for value in (
            self.max_body_bytes,
            self.max_response_bytes,
            self.max_strings,
            self.max_entities,
            self.alias_ttl_seconds,
            self.cache_ttl_seconds,
            self.cache_max_entries,
            self.memory_ttl_seconds,
            self.memory_max_entries,
            self.memory_top_k,
            self.ccr_ttl_seconds,
            self.ccr_max_entries,
            self.ccr_max_rounds,
        ):
            if value <= 0:
                raise ValueError("PII limits must be positive")
        if self.alias_ttl_seconds <= self.request_timeout_seconds:
            raise ValueError("Alias TTL must exceed the total request timeout")
        if self.memory_mode not in {"auto_tail", "tool"}:
            raise ValueError("HEADROOM_MEMORY_MODE must be auto_tail or tool")
        if (
            not math.isfinite(self.memory_min_similarity)
            or not 0 <= self.memory_min_similarity <= 1
        ):
            raise ValueError("HEADROOM_MEMORY_MIN_SIMILARITY must be in [0,1]")
        if self.stateful:
            if not self.state_redis_url or not self.state_key:
                raise ValueError("Memory/CCR require PII_STATE_REDIS_URL and PII_STATE_KEY")
            from cryptography.fernet import Fernet

            Fernet(self.state_key.encode())

    @property
    def stateful(self) -> bool:
        return self.memory_enabled or self.ccr_enabled

    @property
    def response_cache_url(self) -> str | None:
        return (self.cache_redis_url or self.redis_url) if self.response_cache_enabled else None

    @property
    def response_cache_key(self) -> bytes | None:
        if not self.response_cache_url:
            return None
        if not self.cache_secret:
            raise ValueError(
                "Redis response caching requires PII_CACHE_KEY or HEADROOM_PROXY_TOKEN"
            )
        import hashlib

        return hashlib.sha256(
            b"headroom-pii-response-cache-v1\0" + self.cache_secret.encode()
        ).digest()

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            analyzer_url=os.getenv("PRESIDIO_ANALYZER_URL", cls.analyzer_url).rstrip("/"),
            anonymizer_url=os.getenv("PRESIDIO_ANONYMIZER_URL", cls.anonymizer_url).rstrip("/"),
            language=os.getenv("PII_LANGUAGE", cls.language),
            score_threshold=float(os.getenv("PII_SCORE_THRESHOLD", cls.score_threshold)),
            timeout_seconds=float(os.getenv("PII_TIMEOUT_SECONDS", cls.timeout_seconds)),
            request_timeout_seconds=float(
                os.getenv("PII_REQUEST_TIMEOUT_SECONDS", cls.request_timeout_seconds)
            ),
            max_body_bytes=int(os.getenv("PII_MAX_BODY_BYTES", cls.max_body_bytes)),
            max_response_bytes=int(os.getenv("PII_MAX_RESPONSE_BYTES", cls.max_response_bytes)),
            max_strings=int(os.getenv("PII_MAX_STRINGS", cls.max_strings)),
            max_entities=int(os.getenv("PII_MAX_ENTITIES", cls.max_entities)),
            redis_url=os.getenv("PII_REDIS_URL") or None,
            alias_ttl_seconds=int(os.getenv("PII_ALIAS_TTL_SECONDS", cls.alias_ttl_seconds)),
            cache_redis_url=os.getenv("PII_CACHE_REDIS_URL") or None,
            response_cache_enabled=os.getenv("PII_RESPONSE_CACHE_ENABLED", "1").lower()
            not in {"0", "false", "no", "off"},
            cache_ttl_seconds=int(os.getenv("PII_CACHE_TTL_SECONDS", cls.cache_ttl_seconds)),
            cache_max_entries=int(os.getenv("PII_CACHE_MAX_ENTRIES", cls.cache_max_entries)),
            cache_secret=os.getenv("PII_CACHE_KEY") or os.getenv("HEADROOM_PROXY_TOKEN") or None,
            cache_namespace=os.getenv("PII_CACHE_NAMESPACE", cls.cache_namespace),
            memory_enabled=env_bool("HEADROOM_MEMORY_ENABLED"),
            ccr_enabled=env_bool("HEADROOM_CCR_ENABLED"),
            state_redis_url=os.getenv("PII_STATE_REDIS_URL") or None,
            state_key=os.getenv("PII_STATE_KEY") or None,
            state_namespace=os.getenv("PII_STATE_NAMESPACE", cls.state_namespace),
            memory_mode=os.getenv("HEADROOM_MEMORY_MODE", cls.memory_mode),
            memory_ttl_seconds=int(
                os.getenv("HEADROOM_MEMORY_TTL_SECONDS", cls.memory_ttl_seconds)
            ),
            memory_max_entries=int(
                os.getenv("HEADROOM_MEMORY_MAX_ENTRIES", cls.memory_max_entries)
            ),
            memory_top_k=int(os.getenv("HEADROOM_MEMORY_TOP_K", cls.memory_top_k)),
            memory_min_similarity=float(
                os.getenv("HEADROOM_MEMORY_MIN_SIMILARITY", cls.memory_min_similarity)
            ),
            ccr_ttl_seconds=int(os.getenv("HEADROOM_CCR_TTL_SECONDS", cls.ccr_ttl_seconds)),
            ccr_max_entries=int(os.getenv("HEADROOM_CCR_MAX_ENTRIES", cls.ccr_max_entries)),
            ccr_max_rounds=int(os.getenv("HEADROOM_CCR_MAX_ROUNDS", cls.ccr_max_rounds)),
            metrics_enabled=env_bool("HEADROOM_METRICS_ENABLED", True),
        )
