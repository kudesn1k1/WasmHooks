"""Executed inside the defense control-plane pod by defense.py reset."""

import asyncio
import os

from sqlalchemy import delete, select

from controlplane.configstate.version import bump_config_version
from controlplane.db import create_engine
from controlplane.tables import bindings, hooks, modules, tenants


async def reset():
    engine = create_engine(os.environ["CP_DATABASE_URL"])
    try:
        async with engine.begin() as conn:
            tenant_id = (await conn.execute(
                select(tenants.c.id).where(tenants.c.external_id == "merchant-a").with_for_update()
            )).scalar_one()
            hook_id = (await conn.execute(
                select(hooks.c.id).where(hooks.c.name == "checkout.discount")
            )).scalar_one()
            for table in (bindings, modules):
                await conn.execute(delete(table).where(table.c.tenant_id == tenant_id, table.c.hook_id == hook_id))
            await bump_config_version(conn, "defense.reset", {"tenant": "merchant-a", "hook": "checkout.discount"})
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(reset())
