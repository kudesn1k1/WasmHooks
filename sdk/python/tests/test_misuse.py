import logging

import httpx
import pytest

from tests.conftest import FakeDataPlane, make_client, problem
from wasmhooks import HookClient, HookMisuseError, Outcome

MISUSE = [
    (400, "Payload does not match hook input schema", "/customer: required"),
    (401, "Invalid API key", "no active key"),
    (404, "Unknown hook", "no hook named 'checkout.x'"),
    (413, "Request body too large", "2 MiB"),
]


@pytest.mark.parametrize(("status", "title", "detail"), MISUSE)
async def test_misuse_returns_the_default_and_logs(
    hooks: HookClient,
    dataplane: FakeDataPlane,
    caplog: pytest.LogCaptureFixture,
    status: int,
    title: str,
    detail: str,
) -> None:
    dataplane.answers(lambda _: problem(status, title, detail))
    with caplog.at_level(logging.WARNING, logger="wasmhooks"):
        res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=200, default="d")
    assert (res.outcome, res.fallback, res.value, res.attempts) == (Outcome.ERROR, True, "d", 1)
    assert res.error == f"{status} {title}: {detail}"
    assert f"{status} {title}" in caplog.text


@pytest.mark.parametrize(("status", "title", "detail"), MISUSE)
async def test_misuse_raises_when_asked(
    dataplane: FakeDataPlane, status: int, title: str, detail: str
) -> None:
    dataplane.answers(lambda _: problem(status, title, detail))
    async with make_client(dataplane, raise_on_misuse=True) as hooks:
        with pytest.raises(HookMisuseError) as info:
            await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=200, default=None)
    assert (info.value.status, info.value.title, info.value.detail) == (status, title, detail)


async def test_misuse_without_a_problem_body(hooks: HookClient, dataplane: FakeDataPlane) -> None:
    dataplane.answers(lambda _: httpx.Response(401, text="unauthorized"))
    res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=200, default=None)
    assert res.error == "401 Unauthorized: unauthorized"


async def test_raise_on_misuse_leaves_outcomes_alone(dataplane: FakeDataPlane) -> None:
    dataplane.answers(lambda _: httpx.Response(503, text="<html>"))
    async with make_client(dataplane, raise_on_misuse=True) as hooks:
        res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=200, default=None)
    assert res.outcome is Outcome.ERROR
