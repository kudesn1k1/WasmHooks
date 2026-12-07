"""Against a real data plane, e.g. from compose:

    export WASMHOOKS_LIVE_URL=http://localhost:8080 WASMHOOKS_LIVE_KEY=whk_...
    uv run pytest tests/test_live.py

The installation needs the hook checkout.discount (docs/handoff/backend.md,
section 3).
"""

import os
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from wasmhooks import HookClient, HookMisuseError, Outcome

URL = os.environ.get("WASMHOOKS_LIVE_URL")
KEY = os.environ.get("WASMHOOKS_LIVE_KEY")

pytestmark = pytest.mark.skipif(
    not (URL and KEY), reason="WASMHOOKS_LIVE_URL and WASMHOOKS_LIVE_KEY are not set"
)
PAYLOAD = {"cart_total": 100.0, "customer": {"id": "c-1", "lifetime_spend": 0.0}}


@pytest_asyncio.fixture
async def hooks() -> AsyncIterator[HookClient]:
    assert URL and KEY
    async with HookClient(URL, KEY, raise_on_misuse=True) as client:
        yield client


async def test_unknown_tenant_has_no_handler(hooks: HookClient) -> None:
    res = await hooks.invoke(
        "checkout.discount",
        tenant_id="sdk-live-test-nobody",
        payload=PAYLOAD,
        deadline_ms=500,
        default="d",
    )
    assert (res.outcome, res.fallback, res.value) == (Outcome.NO_HANDLER, True, "d")


async def test_unknown_hook_is_misuse(hooks: HookClient) -> None:
    with pytest.raises(HookMisuseError) as info:
        await hooks.invoke(
            "sdk.live-test-unknown", tenant_id="t", payload={}, deadline_ms=500, default=None
        )
    assert info.value.status == 404


async def test_payload_off_schema_is_misuse(hooks: HookClient) -> None:
    with pytest.raises(HookMisuseError) as info:
        await hooks.invoke(
            "checkout.discount", tenant_id="t", payload={"x": 1}, deadline_ms=500, default=None
        )
    assert info.value.status == 400


async def test_wrong_key_is_misuse() -> None:
    assert URL
    async with HookClient(URL, "whk_wrong", raise_on_misuse=True) as client:
        with pytest.raises(HookMisuseError) as info:
            await client.invoke(
                "checkout.discount", tenant_id="t", payload={}, deadline_ms=500, default=None
            )
    assert info.value.status == 401
