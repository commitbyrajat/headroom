import json

import pytest

from headroom_pii.errors import ProtectionError
from headroom_pii.streaming import restore_sse


def event(index, delta):
    return (
        "data: "
        + json.dumps(
            {
                "id": "test",
                "choices": [
                    {
                        "index": index,
                        "delta": delta,
                        "finish_reason": None,
                    }
                ],
            }
        )
        + "\n\n"
    )


def frames(body):
    return [
        json.loads(part[6:])
        for part in body.decode().split("\n\n")
        if part and part != "data: [DONE]"
    ]


@pytest.mark.parametrize("split", range(1, 40))
async def test_split_alias_every_boundary(session, split):
    alias = await session.protect("alice@example.com")
    body = (
        event(0, {"content": "email " + alias[:split]})
        + event(0, {"content": alias[split:] + "!"})
        + "data: [DONE]\n\n"
    ).encode()
    output = frames(await restore_sse(body, session))
    assert "".join(frame["choices"][0]["delta"]["content"] for frame in output) == (
        "email alice@example.com!"
    )


async def test_parallel_choices_and_tools(session):
    alias = await session.protect('Alice "A"\nSmith')
    arguments = json.dumps({"person": alias})
    body = (
        event(0, {"tool_calls": [{"index": 0, "function": {"arguments": arguments[:15]}}]})
        + event(1, {"content": alias})
        + event(0, {"tool_calls": [{"index": 0, "function": {"arguments": arguments[15:]}}]})
        + "data: [DONE]\n\n"
    ).encode()
    output = frames(await restore_sse(body, session))
    argument_text = "".join(
        frame["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
        for frame in output
        if frame["choices"][0]["index"] == 0
    )
    assert json.loads(argument_text) == {"person": 'Alice "A"\nSmith'}
    assert output[1]["choices"][0]["delta"]["content"] == 'Alice "A"\nSmith'


async def test_truncated_sse_rejected(session):
    with pytest.raises(ProtectionError):
        await restore_sse(event(0, {"content": "partial"}).encode(), session)
