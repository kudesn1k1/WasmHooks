import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest_asyncio

from wasmhooks import HookClient

API_KEY = "whk_test-key"
HASH = "sha256:" + "ab" * 32

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


def answer(outcome: str = "ok", status: int = 200, **fields: Any) -> httpx.Response:
    body: dict[str, Any] = {
        "outcome": outcome,
        "result": {"discount_percent": 10, "reason": "loyal"} if outcome == "ok" else None,
        "effects": [],
        "error": None,
        "duration_ms": 3,
        "module_hash": HASH if outcome in ("ok", "timeout", "handler_error") else None,
    } | fields
    return httpx.Response(status, json=body, headers={"X-Hook-Outcome": outcome})


def problem(status: int, title: str = "nope", detail: str = "because") -> httpx.Response:
    body = {"type": "about:blank", "title": title, "status": status, "detail": detail}
    return httpx.Response(status, json=body, headers={"Content-Type": "application/problem+json"})


class FakeDataPlane:
    """Answers each request with the next handler; the last one repeats."""

    def __init__(self) -> None:
        self.handlers: list[Handler] = [lambda _: answer()]
        self.requests: list[httpx.Request] = []

    def answers(self, *handlers: Handler) -> None:
        self.handlers = list(handlers)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        handler = self.handlers[min(len(self.requests), len(self.handlers) - 1)]
        self.requests.append(request)
        response = handler(request)
        return response if isinstance(response, httpx.Response) else await response


@pytest_asyncio.fixture
async def dataplane() -> FakeDataPlane:
    return FakeDataPlane()


def make_client(dataplane: FakeDataPlane, **kwargs: Any) -> HookClient:
    return HookClient(
        "http://dp", API_KEY, transport=httpx.MockTransport(dataplane), retry_base_ms=1, **kwargs
    )


@pytest_asyncio.fixture
async def hooks(dataplane: FakeDataPlane) -> AsyncIterator[HookClient]:
    async with make_client(dataplane) as client:
        yield client
