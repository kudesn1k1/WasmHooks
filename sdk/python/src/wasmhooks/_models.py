from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Generic, TypeVar

T = TypeVar("T")


class Outcome(StrEnum):
    """How a call ended. The first six are the Invoke outcomes
    (api/invoke.openapi.yaml); ERROR means there was no outcome at all."""

    OK = "ok"
    NO_HANDLER = "no_handler"
    TIMEOUT = "timeout"
    HANDLER_ERROR = "handler_error"
    QUOTA_EXCEEDED = "quota_exceeded"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


# The values the data plane may send; ERROR is the SDK's own.
_INVOKE_OUTCOMES = frozenset(o.value for o in Outcome if o is not Outcome.ERROR)


@dataclass(frozen=True)
class Effect:
    type: str
    key: str
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class InvokeResult(Generic[T]):
    value: dict[str, Any] | T
    """The script's result on ok, the caller's default otherwise."""
    outcome: Outcome
    fallback: bool
    """True when value is the default."""
    error: str | None
    effects: tuple[Effect, ...]
    duration_ms: int | None
    module_hash: str | None
    attempts: int


@dataclass(frozen=True)
class Answer:
    """One InvokeResponse of the data plane, checked against the contract."""

    outcome: Outcome
    result: dict[str, Any] | None
    error: str | None
    effects: tuple[Effect, ...]
    duration_ms: int | None
    module_hash: str | None


class MalformedAnswer(ValueError):
    pass


def parse_answer(body: Any) -> Answer:
    """Reads the fields the SDK knows and ignores the rest (tolerant reader)."""
    if not isinstance(body, dict):
        raise MalformedAnswer("body is not a JSON object")
    raw_outcome = body.get("outcome")
    if not isinstance(raw_outcome, str) or raw_outcome not in _INVOKE_OUTCOMES:
        raise MalformedAnswer(f"unknown outcome {raw_outcome!r}")
    outcome = Outcome(raw_outcome)
    result = body.get("result")
    if outcome is Outcome.OK and not isinstance(result, dict):
        raise MalformedAnswer("outcome ok without an object result")
    return Answer(
        outcome=outcome,
        result=result if outcome is Outcome.OK else None,
        error=_optional(body, "error", str),
        effects=_effects(body.get("effects")) if outcome is Outcome.OK else (),
        duration_ms=_optional(body, "duration_ms", int),
        module_hash=_optional(body, "module_hash", str),
    )


def _optional(body: dict[str, Any], name: str, kind: type[T]) -> T | None:
    value = body.get(name)
    if value is None:
        return None
    # bool is an int in Python, but not a duration.
    if not isinstance(value, kind) or isinstance(value, bool):
        raise MalformedAnswer(f"{name} is not a {kind.__name__}")
    return value


def _effects(raw: Any) -> tuple[Effect, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise MalformedAnswer("effects is not a list")
    effects = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("type"), str):
            raise MalformedAnswer("effect without a type")
        key = item.get("key") or ""
        payload = item.get("payload") or {}
        if not isinstance(key, str) or not isinstance(payload, dict):
            raise MalformedAnswer("effect with a malformed key or payload")
        effects.append(Effect(type=item["type"], key=key, payload=payload))
    return tuple(effects)
