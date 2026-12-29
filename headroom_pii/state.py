"""Authenticated, encrypted state shared by native Memory and CCR adapters."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .config import Settings
from .errors import InvalidRequest, ProtectionError
from .token_store import ALIAS_RE, AliasSession


@dataclass
class StateContext:
    session: AliasSession
    principal: str
    session_id: str
    settings: Settings
    failed: bool = False


CURRENT_STATE: ContextVar[StateContext | None] = ContextVar("pii_state", default=None)


def context() -> StateContext:
    value = CURRENT_STATE.get()
    if value is None:
        raise ProtectionError("State operation has no authenticated request context")
    return value


def create_context(session: AliasSession, settings: Settings, headers: dict) -> StateContext:
    credential = headers.get(b"authorization", b"")
    if not credential.lower().startswith(b"bearer ") or not credential[7:].strip():
        raise InvalidRequest("Stateful chat requires a provider Bearer credential")
    secret = base64.urlsafe_b64decode(settings.state_key.encode())
    principal = hmac.new(secret, b"principal\0" + credential, hashlib.sha256).hexdigest()
    try:
        session_id = headers.get(b"x-headroom-session-id", b"").decode("ascii")
    except UnicodeError as exc:
        raise InvalidRequest("Invalid state session identifier") from exc
    if session_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id):
        raise InvalidRequest("Invalid state session identifier")
    scope = hmac.new(
        secret, b"session\0" + (session_id or session.request_id).encode(), hashlib.sha256
    ).hexdigest()
    return StateContext(session, principal, scope, settings)


def identity_resolver(request, *, default: str) -> str:
    return context().principal


def source_value(value: Any) -> Any:
    """Materialize only the current request's aliases inside an encrypted bundle."""
    if isinstance(value, list):
        return [source_value(item) for item in value]
    if isinstance(value, dict):
        return {key: source_value(item) for key, item in value.items()}
    if not isinstance(value, str) or not ALIAS_RE.search(value):
        return value
    # Preserve embedded JSON escaping in tool arguments / JSON tool outputs.
    try:
        parsed = json.loads(value)
        if isinstance(parsed, (dict, list)):
            return json.dumps(source_value(parsed), ensure_ascii=True, separators=(",", ":"))
    except ValueError:
        pass
    originals = context().session.originals

    def replace(match):
        if match.group() not in originals:
            raise ProtectionError("Unbound alias cannot be persisted")
        return originals[match.group()]

    return ALIAS_RE.sub(replace, value)


class StateCipher:
    def __init__(self, settings: Settings):
        self.cipher = Fernet(settings.state_key.encode())

    def seal(self, value: Any, *, owner: str, purpose: str) -> bytes:
        envelope = {"owner": owner, "purpose": purpose, "value": source_value(value)}
        return self.cipher.encrypt(json.dumps(envelope, ensure_ascii=True).encode())

    def open(self, value: bytes, *, owner: str, purpose: str) -> Any:
        try:
            envelope = json.loads(self.cipher.decrypt(value))
            if envelope["owner"] != owner or envelope["purpose"] != purpose:
                raise ProtectionError("Encrypted state ownership mismatch")
            return envelope["value"]
        except (InvalidToken, ValueError, KeyError, TypeError, ProtectionError) as exc:
            current = CURRENT_STATE.get()
            if current:
                current.failed = True
            raise ProtectionError("Encrypted state could not be verified") from exc
