"""Bounded, fully buffered OpenAI SSE restoration, including split tool arguments."""

from __future__ import annotations

from .errors import ProtectionError
from .payloads import dumps, loads, restore_tree
from .token_store import AliasSession


def completion_to_sse(response: dict, *, include_usage: bool = False) -> bytes:
    """Emit a completed native tool loop as buffered OpenAI chat SSE."""
    common = {
        key: response[key]
        for key in ("id", "created", "model", "system_fingerprint")
        if key in response
    }
    common["object"] = "chat.completion.chunk"
    choices = []
    for choice in response["choices"]:
        delta = dict(choice["message"])
        if delta.get("tool_calls"):
            delta["tool_calls"] = [
                {**tool, "index": index} for index, tool in enumerate(delta["tool_calls"])
            ]
        choices.append(
            {
                "index": choice["index"],
                "delta": delta,
                "finish_reason": choice.get("finish_reason"),
                "logprobs": choice.get("logprobs"),
            }
        )
    body = b"data: " + dumps({**common, "choices": choices}) + b"\n\n"
    if include_usage and response.get("usage") is not None:
        body += b"data: " + dumps({**common, "choices": [], "usage": response["usage"]}) + b"\n\n"
    return body + b"data: [DONE]\n\n"


async def restore_sse(body: bytes, session: AliasSession, *, json_content: bool = False) -> bytes:
    text = body.decode("utf-8").replace("\r\n", "\n")
    frames: list[dict] = []
    # Each logical string is assembled across every choice/tool delta independently.
    fragments: dict[tuple, list[tuple[dict, str, str]]] = {}
    done = False
    for event in text.split("\n\n"):
        if not event.strip():
            continue
        lines = event.splitlines()
        data = []
        for line in lines:
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            elif line:
                raise ProtectionError("Unsupported SSE event")
        if not data:
            continue
        if done:
            raise ProtectionError("Unexpected SSE data after completion")
        raw = "\n".join(data)
        if raw == "[DONE]":
            done = True
            continue
        frame = loads(raw)
        if not isinstance(frame, dict) or not isinstance(frame.get("choices"), list):
            raise ProtectionError("Invalid chat SSE frame")
        frames.append(frame)
        for choice in frame["choices"]:
            index = choice["index"]
            if type(index) is not int:
                raise ProtectionError("Invalid choice index")
            delta = choice.get("delta", {})
            for field in ("content", "refusal"):
                if field in delta and delta[field] is not None:
                    if not isinstance(delta[field], str):
                        raise ProtectionError("Unsupported content delta")
                    fragments.setdefault((index, field), []).append((delta, field, delta[field]))
            for tool in delta.get("tool_calls", []):
                tool_index = tool["index"]
                if type(tool_index) is not int:
                    raise ProtectionError("Invalid tool index")
                function = tool.get("function", {})
                for field in ("arguments", "name"):
                    if field in function:
                        if not isinstance(function[field], str):
                            raise ProtectionError("Unsupported function delta")
                        fragments.setdefault((index, "tool", tool_index, field), []).append(
                            (function, field, function[field])
                        )
    if not done:
        raise ProtectionError("Incomplete SSE response")
    for entries in fragments.values():
        full = "".join(value for _, _, value in entries)
        for parent, key, _ in entries:
            parent[key] = ""
        parent, key, _ = entries[-1]
        parent[key] = full
    frames = await restore_tree(frames, session, json_content=json_content)
    return b"".join(b"data: " + dumps(frame) + b"\n\n" for frame in frames) + b"data: [DONE]\n\n"
