import os
import secrets
from fastapi import FastAPI, Request, Depends, Header, HTTPException
from psycopg.types.json import Jsonb
from nimbus.api.contracts import (
    Account,
    Status,
    Service,
    Identity,
    Ticket,
    TicketID,
    Draft,
    Created,
    Name,
)
from nimbus.storage.db import lifespan, one

app = FastAPI(lifespan=lifespan)
tokens = {os.environ["TOKEN_" + u.upper()]: u for u in ("alice", "anton", "boris", "olga")}
if len(tokens) != 4 or "" in tokens:
    raise RuntimeError("Need four distinct tokens")


async def identity(request: Request):
    if not secrets.compare_digest(
        request.headers.get("x-domain-key", ""), os.environ["DOMAIN_API_KEY"]
    ):
        raise HTTPException(401)
    auth = request.headers.get("authorization", "")
    user = tokens.get(auth[7:]) if auth.startswith("Bearer ") else None
    if not user:
        raise HTTPException(401)
    async with request.app.state.pool.connection() as c:
        row = await one(c, "SELECT * FROM identities WHERE user_id=%s", (user,))
    if not row:
        raise HTTPException(401)
    return Identity(**row)


@app.get("/health")
async def health(request: Request):
    async with request.app.state.pool.connection() as c:
        return await one(c, "SELECT count(*) AS users FROM identities")


@app.get("/me")
async def me(user: Identity = Depends(identity)):
    return user


@app.get("/account", response_model=Account)
async def account(request: Request, user: Identity = Depends(identity)):
    async with request.app.state.pool.connection() as c:
        return (await one(c, "SELECT body FROM accounts WHERE tenant_id=%s", (user.tenant_id,)))["body"]


@app.get("/services/{service_id}/status", response_model=Status)
async def status(service_id: Service, request: Request, user: Identity = Depends(identity)):
    async with request.app.state.pool.connection() as c:
        row = await one(
            c,
            """SELECT s.body FROM service_statuses s JOIN accounts a
            ON s.region=a.body->>'region' WHERE a.tenant_id=%s AND s.service_id=%s""",
            (user.tenant_id, service_id),
        )
        if not row:
            raise HTTPException(404)
        return row["body"]


@app.get("/tickets/{ticket_id}", response_model=Ticket)
async def ticket(ticket_id: TicketID, request: Request, user: Identity = Depends(identity)):
    async with request.app.state.pool.connection() as c:
        row = await one(
            c,
            """SELECT body FROM tickets WHERE ticket_id=%s AND tenant_id=%s AND user_id=%s""",
            (ticket_id, user.tenant_id, user.user_id),
        )
        if not row:
            raise HTTPException(404)
        return row["body"]


@app.post("/tickets", response_model=Created)
async def create(
    body: Draft,
    request: Request,
    idempotency_key: Name = Header(),
    x_request_id: Name = Header(),
    user: Identity = Depends(identity),
):
    data = body.model_dump()
    async with request.app.state.pool.connection() as c, c.transaction():
        tid = "T" + str(secrets.randbits(64))
        payload = dict(data, ticket_id=tid, status="open")
        row = await one(
            c,
            """INSERT INTO tickets(ticket_id,user_id,tenant_id,body,write_key)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(tenant_id,user_id,write_key) DO NOTHING RETURNING ticket_id""",
            (tid, user.user_id, user.tenant_id, Jsonb(payload), idempotency_key),
        )
        if not row:
            old = await one(
                c,
                "SELECT body FROM tickets WHERE tenant_id=%s AND user_id=%s AND write_key=%s",
                (user.tenant_id, user.user_id, idempotency_key),
            )
            payload = old["body"]
            if any(payload[k] != v for k, v in data.items()):
                raise HTTPException(409)
        await c.execute(
            "INSERT INTO audit(request_id,ticket_id,replay) VALUES(%s,%s,%s)",
            (x_request_id, payload["ticket_id"], not row),
        )
    return Created(ticket_id=payload["ticket_id"], status=payload["status"], replay=not row)
