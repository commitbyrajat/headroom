from __future__ import annotations

import json
import re
from typing import Any

from .errors import InvalidRequest, ProtectionError
from .token_store import ALIAS_PREFIX, AliasSession

MODEL_RE = re.compile(r"[A-Za-z0-9_./:@-]{1,200}\Z")
NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
ROLES = {"system", "developer", "user", "assistant", "tool"}
NUMBER_FIELDS = {
    "temperature",
    "top_p",
    "n",
    "seed",
    "max_tokens",
    "max_completion_tokens",
    "frequency_penalty",
    "presence_penalty",
}


def loads(data: str | bytes) -> Any:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def constant(_):
        raise ValueError("Invalid JSON number")

    return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)


def dumps(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()


async def protect_tree(value: Any, session: AliasSession, depth: int = 0) -> Any:
    if depth > 32:
        raise InvalidRequest("JSON nesting exceeded")
    if isinstance(value, str):
        return await session.protect(value)
    if isinstance(value, list):
        return [await protect_tree(item, session, depth + 1) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            # Keys cannot be renamed without changing tool/JSON-schema semantics.
            if await session.protect(key) != key:
                raise InvalidRequest("PII in JSON keys is unsupported")
            result[key] = await protect_tree(item, session, depth + 1)
        return result
    return value


async def identifier(value: Any, session: AliasSession) -> str:
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise InvalidRequest("Invalid protocol identifier")
    if await session.protect(value) != value:
        raise InvalidRequest("PII in protocol identifiers is unsupported")
    return value


async def protect_function(function: Any, session: AliasSession, *, call: bool) -> dict:
    allowed = {"name", "arguments"} if call else {"name", "description", "parameters", "strict"}
    if not isinstance(function, dict) or set(function) - allowed or "name" not in function:
        raise InvalidRequest("Unsupported function shape")
    result = {"name": await identifier(function["name"], session)}
    for key, value in function.items():
        if key == "name":
            continue
        if key == "arguments":
            if not isinstance(value, str):
                raise InvalidRequest("Tool arguments must be JSON strings")
            result[key] = dumps(await protect_tree(loads(value), session)).decode()
        else:
            result[key] = await protect_tree(value, session)
    return result


async def protect_request(payload: Any, session: AliasSession) -> dict:
    allowed = NUMBER_FIELDS | {
        "model",
        "messages",
        "stream",
        "stream_options",
        "stop",
        "user",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "response_format",
    }
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise InvalidRequest("Unsupported chat parameters")
    model = payload.get("model")
    if not isinstance(model, str) or not MODEL_RE.fullmatch(model) or ALIAS_PREFIX in model:
        raise InvalidRequest("Invalid model identifier")
    if await session.protect(model) != model:
        raise InvalidRequest("PII in model identifiers is unsupported")
    # The configured model is a routing identifier, not an application data field.
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        raise InvalidRequest("Expected chat messages")
    result: dict = {"model": model, "messages": []}
    for message in messages:
        if (
            not isinstance(message, dict)
            or set(message) - {"role", "content", "name", "tool_calls", "tool_call_id", "refusal"}
            or message.get("role") not in ROLES
        ):
            raise InvalidRequest("Unsupported message shape")
        protected = {"role": message["role"]}
        for key, value in message.items():
            if key == "role":
                continue
            if key in {"name", "tool_call_id"}:
                protected[key] = await identifier(value, session)
            elif key == "tool_calls":
                if not isinstance(value, list):
                    raise InvalidRequest("Expected tool calls")
                calls = []
                for tool in value:
                    if (
                        not isinstance(tool, dict)
                        or set(tool) != {"id", "type", "function"}
                        or tool["type"] != "function"
                    ):
                        raise InvalidRequest("Unsupported tool call")
                    calls.append(
                        {
                            "id": await identifier(tool["id"], session),
                            "type": "function",
                            "function": await protect_function(
                                tool["function"], session, call=True
                            ),
                        }
                    )
                protected[key] = calls
            else:
                if isinstance(value, list):
                    if any(
                        not isinstance(part, dict)
                        or set(part) != {"type", "text"}
                        or part["type"] != "text"
                        or not isinstance(part["text"], str)
                        for part in value
                    ):
                        raise InvalidRequest("Only text content is supported")
                elif value is not None and not isinstance(value, str):
                    raise InvalidRequest("Only text content is supported")
                protected[key] = await protect_tree(value, session)
        result["messages"].append(protected)
    for key, value in payload.items():
        if key in {"model", "messages"}:
            continue
        if key in NUMBER_FIELDS:
            if type(value) not in (int, float):
                raise InvalidRequest("Expected numeric chat option")
            result[key] = value
        elif key in {"stream", "parallel_tool_calls"}:
            if type(value) is not bool:
                raise InvalidRequest("Expected boolean chat option")
            result[key] = value
        elif key == "stream_options":
            if (
                not isinstance(value, dict)
                or set(value) != {"include_usage"}
                or type(value["include_usage"]) is not bool
            ):
                raise InvalidRequest("Unsupported stream options")
            result[key] = value
        elif key == "tools":
            if not isinstance(value, list):
                raise InvalidRequest("Expected tools")
            result[key] = []
            for tool in value:
                if (
                    not isinstance(tool, dict)
                    or set(tool) != {"type", "function"}
                    or tool["type"] != "function"
                ):
                    raise InvalidRequest("Only function tools are supported")
                result[key].append(
                    {
                        "type": "function",
                        "function": await protect_function(tool["function"], session, call=False),
                    }
                )
        else:
            result[key] = await protect_tree(value, session)
    return result


async def restore_tree(
    value: Any, session: AliasSession, depth: int = 0, *, json_content: bool = False
) -> Any:
    if depth > 64:
        raise ProtectionError("Upstream JSON nesting exceeded")
    if isinstance(value, str):
        return await session.restore(value)
    if isinstance(value, list):
        return [
            await restore_tree(item, session, depth + 1, json_content=json_content)
            for item in value
        ]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            restored_key = await session.restore(key)
            if restored_key in result:
                raise ProtectionError("Restoration produced duplicate JSON keys")
            if (key == "arguments" or (json_content and key == "content")) and isinstance(
                item, str
            ):
                # Restore parsed argument strings so quotes, slashes and newlines remain valid JSON.
                if ALIAS_PREFIX in item:
                    item = dumps(await restore_tree(loads(item), session, depth + 1)).decode()
            else:
                item = await restore_tree(item, session, depth + 1, json_content=json_content)
            result[restored_key] = item
        return result
    return value
