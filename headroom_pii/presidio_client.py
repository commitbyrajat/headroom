from __future__ import annotations

import logging
import math
from typing import Any

import httpx

from .config import Settings
from .errors import ProtectionError

log = logging.getLogger(__name__)


class PresidioClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient, *, purpose: str = "chat"):
        self.settings = settings
        self.client = client
        self.purpose = purpose
        self.request_id = "unassigned"

    async def _post(self, base: str, path: str, payload: dict) -> Any:
        status = 0
        try:
            async with self.client.stream("POST", base + path, json=payload) as response:
                status = response.status_code
                response.raise_for_status()
                data = bytearray()
                async for part in response.aiter_bytes():
                    data.extend(part)
                    if len(data) > self.settings.max_response_bytes:
                        raise ProtectionError("Presidio response exceeded limit")
            import json

            result = json.loads(data)
        except (httpx.HTTPError, ValueError, RecursionError, ProtectionError) as exc:
            log.warning(
                "event=presidio_api request_id=%s purpose=%s method=POST path=%s "
                "http_status=%s outcome=failure",
                self.request_id,
                self.purpose,
                path,
                status,
            )
            if isinstance(exc, ProtectionError):
                raise
            raise ProtectionError("Presidio operation failed") from exc
        # Metadata only: bodies, entity values, URLs, exceptions and keys are omitted.
        log.info(
            "event=presidio_api request_id=%s purpose=%s method=POST path=%s "
            "http_status=%s outcome=success",
            self.request_id,
            self.purpose,
            path,
            status,
        )
        return result

    async def analyze(self, text: str) -> list[tuple[int, int]]:
        if not text:
            return []
        result = await self._post(
            self.settings.analyzer_url,
            "/analyze",
            {
                "text": text,
                "language": self.settings.language,
                "score_threshold": self.settings.score_threshold,
            },
        )
        if not isinstance(result, list):
            raise ProtectionError("Invalid analyzer result")
        spans = []
        for item in result:
            if not isinstance(item, dict):
                raise ProtectionError("Invalid analyzer entity")
            start, end, score = item.get("start"), item.get("end"), item.get("score")
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(text)
                or type(score) not in (int, float)
                or not math.isfinite(score)
                or not 0 <= score <= 1
                or not isinstance(item.get("entity_type"), str)
            ):
                raise ProtectionError("Invalid analyzer offsets or score")
            if score >= self.settings.score_threshold:
                spans.append((start, end))
        # Union overlapping detections rather than risk dropping part of a larger entity.
        merged: list[tuple[int, int]] = []
        for start, end in sorted(spans):
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        return merged

    async def encrypt(self, text: str, key: str) -> str:
        result = await self._post(
            self.settings.anonymizer_url,
            "/anonymize",
            {
                "text": text,
                "analyzer_results": [
                    {"start": 0, "end": len(text), "score": 1.0, "entity_type": "PII"}
                ],
                "anonymizers": {"DEFAULT": {"type": "encrypt", "key": key}},
            },
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("text"), str)
            or not result["text"]
            or result["text"] == text
        ):
            raise ProtectionError("Invalid encryption result")
        return result["text"]

    async def decrypt(self, ciphertext: str, key: str) -> str:
        result = await self._post(
            self.settings.anonymizer_url,
            "/deanonymize",
            {
                "text": ciphertext,
                "anonymizer_results": [{"start": 0, "end": len(ciphertext), "entity_type": "PII"}],
                "deanonymizers": {"DEFAULT": {"type": "decrypt", "key": key}},
            },
        )
        if not isinstance(result, dict) or not isinstance(result.get("text"), str):
            raise ProtectionError("Invalid decryption result")
        return result["text"]
