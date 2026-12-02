import os
from collections.abc import AsyncIterator

import httpx
import pytest

from ai_service.config import Settings
from tests.unit.tiny_app import build_app


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings also read the process environment; a developer's exported keys must not leak in."""
    fields = set(Settings.model_fields)
    for name in list(os.environ):
        if name.lower() in fields:
            monkeypatch.delenv(name)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    # An unhandled error comes back as the 500 its handler wrote instead of re-raising into the test.
    transport = httpx.ASGITransport(app=build_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://ai.test") as client:
        yield client
