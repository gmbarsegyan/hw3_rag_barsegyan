import json
import asyncio
import sys
from pathlib import Path
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from nimbus.config import cfg, isolated
from nimbus.storage.db import params
from nimbus.agent.retrieval import reindex, rebuild
from nimbus.api.contracts import Account, Status, Ticket, Identity


async def seed(c, reset=False):
    data = json.loads(Path(cfg.data.state).read_text())
    async with c.transaction():
        if reset:
            if not isolated or c.info.dbname != "nimbus_experiment":
                raise RuntimeError("Cannot reset main DB")
            await c.execute("""TRUNCATE domain.audit,domain.tickets,domain.identities,domain.accounts,
            domain.service_statuses,app.dialogs,app.memory_facts RESTART IDENTITY CASCADE""")
        for d in data["identities"]:
            x = Identity(**d)
            await c.execute(
                """INSERT INTO domain.identities VALUES(%s,%s,%s) ON CONFLICT(user_id)
            DO UPDATE SET tenant_id=excluded.tenant_id,role=excluded.role""",
                (x.user_id, x.tenant_id, x.role),
            )
        for d in data["accounts"]:
            await c.execute(
                """INSERT INTO domain.accounts VALUES(%s,%s) ON CONFLICT(tenant_id)
            DO UPDATE SET body=excluded.body""",
                (Account(**d).tenant_id, Jsonb(d)),
            )
        for d in data["service_statuses"]:
            x = Status(**d)
            await c.execute(
                """INSERT INTO domain.service_statuses VALUES(%s,%s,%s)
            ON CONFLICT(service_id,region) DO UPDATE SET body=excluded.body""",
                (x.service_id, x.region, Jsonb(d)),
            )
        for d in data["tickets"]:
            u, t = d.pop("user_id"), d.pop("tenant_id")
            await c.execute(
                """INSERT INTO domain.tickets(ticket_id,user_id,tenant_id,body) VALUES(%s,%s,%s,%s)
            ON CONFLICT(ticket_id) DO NOTHING""",
                (Ticket(**d).ticket_id, u, t, Jsonb(d)),
            )


async def main():
    async with await AsyncConnection.connect(**params()) as c:
        if "memory" in sys.argv:
            return await rebuild(c)
        await seed(c)
        await reindex(
            c,
            [
                json.loads(line)
                for line in Path(cfg.data.knowledge).read_text().splitlines()
                if line.strip()
            ],
        )
        print("State and public index ready")


if __name__ == "__main__":
    asyncio.run(main())
