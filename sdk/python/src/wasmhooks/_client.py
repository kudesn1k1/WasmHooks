import asyncio
import json
import logging
import random
import time
from collections.abc import Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self, TypeVar
from urllib.parse import quote

import httpx

from wasmhooks._errors import HookMisuseError
from wasmhooks._models import Answer, InvokeResult, Outcome, parse_answer

T = TypeVar("T")

logger = logging.getLogger("wasmhooks")

# The data plane gets this much less than what is left of the deadline, so
# that its answer (a timeout included) still arrives in time.
_NETWORK_MARGIN_MS = 20
# A retry is worth it only if the data plane still gets some time to work.
_MIN_RETRY_BUDGET_MS = 2 * _NETWORK_MARGIN_MS
_MAX_BACKOFF_MS = 1000
# Statuses whose body is an InvokeResponse (api/invoke.openapi.yaml).
_OUTCOME_STATUSES = frozenset({200, 429, 503})
# Statuses that mean the call itself is wrong: a bug on the operator's side.
_MISUSE_STATUSES = frozenset({400, 401, 404, 413})
# The request never left: the script surely did not run, a retry is safe.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


@dataclass(frozen=True)
class _Attempt:
    answer: Answer | None
    error: str | None
    retry: bool


class HookClient:
    """Invokes tenants' hooks on the data plane. One per application: it
    keeps a connection pool; close it with aclose() or `async with`."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        raise_on_misuse: bool = False,
        retry_base_ms: int = 10,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if retry_base_ms < 1:
            raise ValueError("retry_base_ms must be at least 1")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            transport=transport,
            # The data plane sits next to the operator: never via HTTP_PROXY.
            trust_env=False,
        )
        self._raise_on_misuse = raise_on_misuse
        self._retry_base_ms = retry_base_ms

    async def invoke(
        self,
        hook: str,
        *,
        tenant_id: str,
        payload: Mapping[str, Any],
        deadline_ms: int,
        default: T,
        idempotency_key: str | None = None,
    ) -> InvokeResult[T]:
        """Calls the hook for the tenant within deadline_ms, retries included.
        Any outcome but ok returns the default with fallback=True. Raises
        ValueError only for bad arguments, before any request."""
        if deadline_ms < 1:
            raise ValueError("deadline_ms must be at least 1")
        started = time.monotonic()

        def left_ms() -> float:
            return deadline_ms - (time.monotonic() - started) * 1000

        body: dict[str, Any] = {"tenant_id": tenant_id, "payload": dict(payload)}
        if idempotency_key is not None:
            body["idempotency_key"] = idempotency_key
        try:
            # httpx would fail on these only inside the request, as an error
            # indistinguishable from the call's own.
            json.dumps(body, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"payload is not JSON: {exc}") from exc
        url = f"/v1/hooks/{quote(hook, safe='')}/invoke"

        attempts = 1
        attempt = await self._attempt(url, body, left_ms())
        while attempt.retry:
            delay = random.uniform(0, min(_MAX_BACKOFF_MS, self._retry_base_ms * 2**attempts))  # noqa: S311
            if left_ms() - delay < _MIN_RETRY_BUDGET_MS:
                break
            logger.debug("retrying %s for %s in %.0f ms: %s", hook, tenant_id, delay, attempt)
            await asyncio.sleep(delay / 1000)
            if left_ms() < _MIN_RETRY_BUDGET_MS:
                break  # the event loop stalled: keep the last real outcome
            attempts += 1
            attempt = await self._attempt(url, body, left_ms())
        return _result(attempt, attempts, default)

    async def _attempt(self, url: str, body: dict[str, Any], left_ms: float) -> _Attempt:
        sent = body | {"deadline_ms": max(1, int(left_ms) - _NETWORK_MARGIN_MS)}
        try:
            # httpx timeouts are per phase; asyncio.timeout bounds the whole call.
            async with asyncio.timeout(left_ms / 1000):
                response = await self._http.post(url, json=sent, timeout=left_ms / 1000)
        except TimeoutError:
            return _Attempt(None, f"no answer within {left_ms:.0f} ms", retry=False)
        except _NOT_SENT as exc:
            return _Attempt(None, f"data plane unreachable: {exc!r}", retry=True)
        except httpx.HTTPError as exc:
            # The request may have reached the script: never retried.
            return _Attempt(None, f"request to the data plane failed: {exc!r}", retry=False)

        status = response.status_code
        if status in _OUTCOME_STATUSES:
            try:
                answer = parse_answer(json.loads(response.content))
            except ValueError as exc:  # bad JSON or MalformedAnswer
                return _Attempt(None, f"data plane answered {status} off contract: {exc}", False)
            return _Attempt(answer, answer.error, retry=answer.outcome is Outcome.UNAVAILABLE)
        if status in _MISUSE_STATUSES:
            return self._misuse(response)
        return _Attempt(None, f"data plane answered {status}: {response.text[:500]}", False)

    def _misuse(self, response: httpx.Response) -> _Attempt:
        title, detail = _problem(response)
        if self._raise_on_misuse:
            raise HookMisuseError(response.status_code, title, detail)
        logger.warning("hook call rejected: %s %s: %s", response.status_code, title, detail)
        return _Attempt(None, f"{response.status_code} {title}: {detail}", retry=False)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


def _result(attempt: _Attempt, attempts: int, default: T) -> InvokeResult[T]:
    answer = attempt.answer
    if answer is None:
        return InvokeResult(
            value=default,
            outcome=Outcome.ERROR,
            fallback=True,
            error=attempt.error,
            effects=(),
            duration_ms=None,
            module_hash=None,
            attempts=attempts,
        )
    ok = answer.outcome is Outcome.OK and answer.result is not None
    return InvokeResult(
        value=answer.result if ok and answer.result is not None else default,
        outcome=answer.outcome,
        fallback=not ok,
        error=answer.error,
        effects=answer.effects,
        duration_ms=answer.duration_ms,
        module_hash=answer.module_hash,
        attempts=attempts,
    )


def _problem(response: httpx.Response) -> tuple[str, str | None]:
    """Title and detail of a problem+json answer, whatever its shape."""
    try:
        body = response.json()
    except ValueError:
        return response.reason_phrase, response.text[:500] or None
    if not isinstance(body, dict):
        return response.reason_phrase, None
    title = body.get("title")
    detail = body.get("detail")
    return (
        title if isinstance(title, str) else response.reason_phrase,
        detail if isinstance(detail, str) else None,
    )
