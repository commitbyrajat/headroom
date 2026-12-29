import httpx
import pytest

from headroom_pii.config import Settings
from headroom_pii.presidio_client import PresidioClient
from headroom_pii.token_store import AliasSession


class FakePresidio:
    def __init__(self):
        self.settings = Settings()
        self.values = {}
        self.fail = None
        self.calls = []

    async def analyze(self, text):
        self.calls.append(("analyze", text))
        if self.fail == "analyze":
            raise RuntimeError("secret error text must never be exposed")
        spans = []
        for needle in ("alice@example.com", 'Alice "A"\nSmith'):
            start = 0
            while (start := text.find(needle, start)) != -1:
                spans.append((start, start + len(needle)))
                start += len(needle)
        return spans

    async def encrypt(self, text, key):
        if self.fail == "encrypt":
            raise RuntimeError("encryption failed")
        cipher = f"cipher-{len(self.values)}"
        self.values[(cipher, key)] = text
        return cipher

    async def decrypt(self, ciphertext, key):
        self.calls.append(("decrypt", ciphertext))
        if self.fail == "decrypt":
            raise RuntimeError("decryption failed")
        if self.fail == "wrong":
            return "incorrect plaintext"
        return self.values[(ciphertext, key)]


@pytest.fixture
def presidio():
    return FakePresidio()


@pytest.fixture
def session(presidio):
    return AliasSession(presidio)


@pytest.fixture
def mock_services(monkeypatch, presidio):
    async def analyze(self, text):
        return await presidio.analyze(text)

    async def encrypt(self, text, key):
        return await presidio.encrypt(text, key)

    async def decrypt(self, text, key):
        return await presidio.decrypt(text, key)

    monkeypatch.setattr(PresidioClient, "analyze", analyze)
    monkeypatch.setattr(PresidioClient, "encrypt", encrypt)
    monkeypatch.setattr(PresidioClient, "decrypt", decrypt)
    return presidio


async def request(app, payload=None, path="/v1/chat/completions", headers=None):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.post(
            path,
            json=payload
            or {
                "model": "test",
                "messages": [{"role": "user", "content": "alice@example.com"}],
            },
            headers=headers,
        )
