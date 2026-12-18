import os
from pathlib import Path
from contextlib import asynccontextmanager
from psycopg import sql, AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def params(role=None):
    return dict(
        host=os.getenv("DB_HOST", "db"),
        dbname=os.environ["POSTGRES_DB"],
        user=role or os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        row_factory=dict_row,
        autocommit=True,
        connect_timeout=5,
    )


async def one(c, query, args=()):
    return await (await c.execute(query, args)).fetchone()


async def rows(c, query, args=()):
    return await (await c.execute(query, args)).fetchall()


@asynccontextmanager
async def lifespan(app):
    async with AsyncConnectionPool(
        kwargs=params(), min_size=2, max_size=24, timeout=5, open=False
    ) as pool:
        await pool.wait(timeout=15)
        app.state.pool = pool
        yield


async def migrate():
    async with await AsyncConnection.connect(**params()) as c, c.transaction():
        for role, schema, var in [
            ("agent", "app", "AGENT_DB_PASSWORD"),
            ("nimbus_domain", "domain", "DOMAIN_DB_PASSWORD"),
        ]:
            if not await one(c, "select 1 from pg_roles where rolname=%s", (role,)):
                await c.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(os.environ[var])
                    )
                )
            await c.execute(
                sql.SQL("ALTER ROLE {} SET search_path TO {}, public").format(
                    sql.Identifier(role), sql.Identifier(schema)
                )
            )
        await c.execute(Path("nimbus/storage/schema.sql").read_text())


if __name__ == "__main__":
    import asyncio

    asyncio.run(migrate())
