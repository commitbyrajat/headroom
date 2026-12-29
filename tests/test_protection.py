import json

import pytest

from headroom_pii.errors import InvalidRequest, ProtectionError
from headroom_pii.payloads import loads, protect_request, restore_tree
from headroom_pii.token_store import AliasSession


async def test_aliases_are_request_scoped(session, presidio):
    text = "Email alice@example.com please"
    protected = await session.protect(text)
    assert "alice@example.com" not in protected
    assert await session.restore(protected) == text
    other = AliasSession(presidio)
    before = len(presidio.calls)
    assert await other.restore(protected) == protected
    assert len(presidio.calls) == before
    assert "alice@example.com" not in str(session.records)


async def test_unknown_alias_is_unchanged(session):
    unknown = "[[PII:" + "a" * 32 + "]]"
    assert await session.restore(unknown) == unknown


async def test_reserved_alias_rejected(session):
    with pytest.raises(InvalidRequest):
        await session.protect("[[PII:forged]]")


@pytest.mark.parametrize("failure", ["decrypt", "wrong"])
async def test_decryption_failure_never_silently_restores(session, presidio, failure):
    value = await session.protect("alice@example.com")
    presidio.fail = failure
    with pytest.raises((ProtectionError, RuntimeError)):
        await session.restore(value)


async def test_tool_json_escaping(session):
    value = 'Alice "A"\nSmith'
    protected = await protect_request(
        {
            "model": "test",
            "messages": [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "lookup",
                                "arguments": json.dumps({"person": value}),
                            },
                        }
                    ],
                }
            ],
        },
        session,
    )
    function = protected["messages"][0]["tool_calls"][0]["function"]
    assert value not in function["arguments"]
    restored = await restore_tree(function, session)
    assert json.loads(restored["arguments"]) == {"person": value}


@pytest.mark.parametrize(
    "field,value",
    [
        ("metadata", {"secret": "alice@example.com"}),
        ("store", True),
        ("temperature", "alice@example.com"),
    ],
)
async def test_unknown_and_invalid_fields_rejected(session, field, value):
    with pytest.raises(InvalidRequest):
        await protect_request(
            {"model": "test", "messages": [{"role": "user", "content": "hi"}], field: value},
            session,
        )


async def test_multimodal_rejected(session):
    with pytest.raises(InvalidRequest):
        await protect_request(
            {
                "model": "test",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": "https://example.com"}},
                        ],
                    }
                ],
            },
            session,
        )


async def test_pii_in_keys_rejected(session):
    with pytest.raises(InvalidRequest):
        await protect_request(
            {
                "model": "test",
                "messages": [{"role": "user", "content": "hi"}],
                "response_format": {"alice@example.com": "value"},
            },
            session,
        )


def test_duplicate_keys_and_nan_rejected():
    for text in ('{"messages":[],"messages":[1]}', '{"x":NaN}'):
        with pytest.raises(ValueError):
            loads(text)


async def test_cleanup_drops_key_and_records(session):
    await session.protect("alice@example.com")
    await session.close()
    assert session.key == "" and not session.records


async def test_json_mode_content_preserves_escaping(session):
    original = 'Alice "A"\nSmith'
    alias = await session.protect(original)
    response = {"choices": [{"message": {"content": json.dumps({"person": alias})}}]}
    restored = await restore_tree(response, session, json_content=True)
    assert json.loads(restored["choices"][0]["message"]["content"]) == {"person": original}
