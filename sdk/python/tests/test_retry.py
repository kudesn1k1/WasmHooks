import asyncio
import time

import httpx
import pytest

from tests.conftest import FakeDataPlane, answer, make_client
from wasmhooks import HookClient, Outcome


async def call(hooks: HookClient, deadline_ms: int = 300) -> object:
    return await hooks.invoke(
        "checkout.discount", tenant_id="t", payload={}, deadline_ms=deadline_ms, default="default"
    )


def unavailable(_: httpx.Request) -> httpx.Response:
    return answer("unavailable", 503, error="instance pool saturated")


def refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


async def test_unavailable_is_retried_until_ok(hooks: HookClient, dataplane: FakeDataPlane) -> None:
    dataplane.answers(unavailable, unavailable, lambda _: answer())
    res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=300, default=None)
    assert (res.outcome, res.fallback, res.attempts) == (Outcome.OK, False, 3)


async def test_every_retry_sends_what_is_left_of_the_deadline(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    async def slow_unavailable(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.03)
        return unavailable(_)

    dataplane.answers(slow_unavailable, slow_unavailable, lambda _: answer())
    await call(hooks)
    deadlines = [b["deadline_ms"] for b in dataplane.bodies]
    assert len(deadlines) == 3
    assert deadlines[0] <= 280
    assert deadlines[0] > deadlines[1] > deadlines[2]


async def test_endless_unavailable_stops_within_the_deadline(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    dataplane.answers(unavailable)
    started = time.monotonic()
    res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=150, default="d")
    elapsed_ms = (time.monotonic() - started) * 1000
    assert (res.outcome, res.fallback, res.value) == (Outcome.UNAVAILABLE, True, "d")
    assert res.error == "instance pool saturated"
    assert res.attempts > 1
    assert elapsed_ms < 150


async def test_connection_refused_is_retried(hooks: HookClient, dataplane: FakeDataPlane) -> None:
    dataplane.answers(refuse, lambda _: answer())
    res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=300, default=None)
    assert (res.outcome, res.attempts) == (Outcome.OK, 2)


async def test_data_plane_down_ends_as_error_within_the_deadline(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    dataplane.answers(refuse)
    started = time.monotonic()
    res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=100, default=0)
    assert (time.monotonic() - started) * 1000 < 100
    assert (res.outcome, res.fallback, res.value) == (Outcome.ERROR, True, 0)
    assert res.error is not None and res.error.startswith("data plane unreachable")


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: answer("quota_exceeded", 429),
        lambda _: answer("timeout"),
        lambda _: answer("handler_error", error="boom"),
        lambda _: answer("no_handler"),
    ],
    ids=["quota_exceeded", "timeout", "handler_error", "no_handler"],
)
async def test_outcomes_after_the_script_could_run_are_not_retried(
    hooks: HookClient, dataplane: FakeDataPlane, handler: object
) -> None:
    dataplane.answers(handler, lambda _: answer())  # type: ignore[arg-type]
    await call(hooks)
    assert len(dataplane.requests) == 1


async def test_no_retry_when_too_little_time_is_left(dataplane: FakeDataPlane) -> None:
    # With 30 ms there is no room for a second attempt worth making.
    dataplane.answers(unavailable, lambda _: answer())
    async with make_client(dataplane) as hooks:
        res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=30, default=None)
    assert (res.outcome, res.attempts) == (Outcome.UNAVAILABLE, 1)


async def test_slow_data_plane_is_cut_at_the_deadline(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return answer()

    dataplane.answers(hang)
    started = time.monotonic()
    res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=50, default="d")
    assert (time.monotonic() - started) * 1000 < 500
    assert (res.outcome, res.fallback, res.value, res.attempts) == (Outcome.ERROR, True, "d", 1)
    assert res.error is not None and res.error.startswith("no answer within")


async def test_stalled_event_loop_keeps_the_last_outcome(
    hooks: HookClient, dataplane: FakeDataPlane, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The backoff sleep overruns (a busy worker): no attempt is left worth
    # making, and the answer is the last one actually received.
    real_sleep = asyncio.sleep

    async def overrun(_: float) -> None:
        await real_sleep(0.15)

    dataplane.answers(unavailable, lambda _: answer())
    monkeypatch.setattr("wasmhooks._client.asyncio.sleep", overrun)
    res = await hooks.invoke("h", tenant_id="t", payload={}, deadline_ms=180, default=None)
    assert (res.outcome, res.attempts, len(dataplane.requests)) == (Outcome.UNAVAILABLE, 1, 1)
