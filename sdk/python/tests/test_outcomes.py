from decimal import Decimal

import httpx
import pytest

from tests.conftest import API_KEY, HASH, FakeDataPlane, answer
from wasmhooks import Effect, HookClient, InvokeResult, Outcome

DEFAULT = {"discount_percent": 0, "reason": "default"}
PAYLOAD = {"cart_total": 1550.0, "customer": {"id": "c-1", "lifetime_spend": 2400.0}}


async def call(hooks: HookClient, **overrides: object) -> InvokeResult[dict[str, object]]:
    kwargs: dict[str, object] = {
        "tenant_id": "merchant-a",
        "payload": PAYLOAD,
        "deadline_ms": 200,
        "default": DEFAULT,
    } | overrides
    return await hooks.invoke("checkout.discount", **kwargs)  # type: ignore[arg-type]


async def test_ok_returns_the_scripts_result(hooks: HookClient) -> None:
    res = await call(hooks)
    assert res == InvokeResult(
        value={"discount_percent": 10, "reason": "loyal"},
        outcome=Outcome.OK,
        fallback=False,
        error=None,
        effects=(),
        duration_ms=3,
        module_hash=HASH,
        attempts=1,
    )


async def test_request_follows_the_invoke_contract(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    await call(hooks, idempotency_key="order-1")
    [request] = dataplane.requests
    assert request.method == "POST"
    assert str(request.url) == "http://dp/v1/hooks/checkout.discount/invoke"
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"
    body = dataplane.bodies[0]
    assert body["tenant_id"] == "merchant-a"
    assert body["payload"] == PAYLOAD
    assert body["idempotency_key"] == "order-1"
    # The rest of the deadline minus the network margin.
    assert 170 <= body["deadline_ms"] <= 180


async def test_idempotency_key_is_sent_only_when_given(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    await call(hooks)
    assert "idempotency_key" not in dataplane.bodies[0]


async def test_hook_name_is_escaped_in_the_path(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    await hooks.invoke("a/b", tenant_id="t", payload={}, deadline_ms=200, default=None)
    assert dataplane.requests[0].url.raw_path == b"/v1/hooks/a%2Fb/invoke"


async def test_ok_returns_effects(hooks: HookClient, dataplane: FakeDataPlane) -> None:
    effect = {"type": "analytics.event", "key": "order-1:0", "payload": {"name": "x"}}
    dataplane.answers(lambda _: answer(effects=[effect, {"type": "t"}]))
    res = await call(hooks)
    assert res.effects == (
        Effect(type="analytics.event", key="order-1:0", payload={"name": "x"}),
        Effect(type="t", key="", payload={}),
    )


@pytest.mark.parametrize(
    ("outcome", "status", "error"),
    [
        ("no_handler", 200, None),
        ("timeout", 200, None),
        ("handler_error", 200, "guest error: boom"),
        ("quota_exceeded", 429, None),
    ],
)
async def test_other_outcomes_return_the_default_without_retry(
    hooks: HookClient, dataplane: FakeDataPlane, outcome: str, status: int, error: str | None
) -> None:
    dataplane.answers(lambda _: answer(outcome, status, error=error))
    res = await call(hooks)
    assert res.value is DEFAULT
    assert res.outcome == outcome
    assert res.fallback is True
    assert res.error == error
    assert res.effects == ()
    assert res.attempts == 1


async def test_unknown_fields_are_ignored(hooks: HookClient, dataplane: FakeDataPlane) -> None:
    dataplane.answers(
        lambda _: answer(result={"discount_percent": 5, "extra": 1}, trace_id="t-1", region="eu")
    )
    res = await call(hooks)
    assert res.outcome is Outcome.OK
    assert res.value == {"discount_percent": 5, "extra": 1}


@pytest.mark.parametrize(
    ("status", "content"),
    [
        (200, b"not json"),
        (200, b"[1, 2]"),
        (200, b'{"outcome": "teleported"}'),
        (200, b'{"outcome": "error"}'),
        (200, b'{"outcome": ["ok"]}'),
        (200, b'{"outcome": "ok", "result": null}'),
        (200, b'{"outcome": "ok", "result": {}, "effects": [{"key": "k"}]}'),
        (200, b'{"outcome": "ok", "result": {}, "duration_ms": "3"}'),
        (200, b'{"outcome": "ok", "result": {}, "duration_ms": true}'),
        (429, b"<html>Too Many Requests</html>"),
        (503, b"<html>Bad Gateway</html>"),
    ],
    ids=[
        "not-json",
        "not-object",
        "unknown-outcome",
        "sdk-only-outcome",
        "outcome-not-string",
        "ok-without-result",
        "effect-without-type",
        "duration-string",
        "duration-bool",
        "429-html",
        "503-html",
    ],
)
async def test_answer_off_contract_is_error_without_retry(
    hooks: HookClient, dataplane: FakeDataPlane, status: int, content: bytes
) -> None:
    dataplane.answers(lambda _: httpx.Response(status, content=content))
    res = await call(hooks)
    assert (res.outcome, res.fallback, res.value) == (Outcome.ERROR, True, DEFAULT)
    assert res.error is not None and "off contract" in res.error
    assert res.attempts == 1


@pytest.mark.parametrize("status", [500, 502, 504])
async def test_unexpected_status_is_error_without_retry(
    hooks: HookClient, dataplane: FakeDataPlane, status: int
) -> None:
    dataplane.answers(lambda _: httpx.Response(status, text="upstream failed"))
    res = await call(hooks)
    assert (res.outcome, res.fallback) == (Outcome.ERROR, True)
    assert res.error == f"data plane answered {status}: upstream failed"
    assert res.attempts == 1


async def test_undecodable_body_is_error_without_retry(
    hooks: HookClient, dataplane: FakeDataPlane
) -> None:
    dataplane.answers(
        lambda _: httpx.Response(200, content=b"not gzip", headers={"Content-Encoding": "gzip"})
    )
    res = await call(hooks)
    assert (res.outcome, res.fallback, res.attempts) == (Outcome.ERROR, True, 1)


async def test_read_failure_is_not_retried(hooks: HookClient, dataplane: FakeDataPlane) -> None:
    # The request reached the data plane: the script may have run.
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("connection reset", request=request)

    dataplane.answers(broken, lambda _: answer())
    res = await call(hooks)
    assert (res.outcome, res.attempts) == (Outcome.ERROR, 1)


async def test_deadline_below_one_is_a_programming_error(hooks: HookClient) -> None:
    with pytest.raises(ValueError, match="deadline_ms"):
        await call(hooks, deadline_ms=0)


@pytest.mark.parametrize(
    "payload",
    [{"x": float("nan")}, {"x": float("inf")}, {"x": Decimal("1.5")}, {"x": object()}],
    ids=["nan", "inf", "decimal", "object"],
)
async def test_payload_that_is_not_json_is_a_programming_error(
    hooks: HookClient, dataplane: FakeDataPlane, payload: dict[str, object]
) -> None:
    with pytest.raises(ValueError, match="payload is not JSON"):
        await call(hooks, payload=payload)
    assert dataplane.requests == []


def test_retry_base_below_one_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="retry_base_ms"):
        HookClient("http://dp", API_KEY, retry_base_ms=0)


async def test_client_ignores_proxy_settings() -> None:
    # The data plane sits next to the operator; HTTP_PROXY must not reroute it.
    async with HookClient("http://dp", API_KEY) as client:
        assert client._http.trust_env is False
