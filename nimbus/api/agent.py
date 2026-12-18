import asyncio
import json
import time
from uuid import uuid4
import anyio
import httpx
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from nimbus.storage.db import lifespan, one
from nimbus.api.contracts import Message, Fact, Name, Confirmation
from nimbus.agent.tools import Domain, confirm, save_proposal, Limit, BadTool
from nimbus.agent.engine import respond
from nimbus.agent.retrieval import remember
from nimbus.config import cfg, dump, digest, manifest, scrub

app = FastAPI(lifespan=lifespan)
slots = asyncio.Semaphore(cfg.runtime.parallel)


@app.get("/health")
async def health(request: Request):
    async with request.app.state.pool.connection() as c:
        return await one(
            c,
            """SELECT count(*) AS documents,'[1]'::vector <=> '[1]'::vector AS distance
         FROM knowledge_documents""",
        )


async def auth(request: Request):
    d = Domain(request.headers.get("authorization", ""), uuid4().hex)
    try:
        await d.authenticate()
    except httpx.HTTPError:
        raise HTTPException(503, "domain_unavailable") from None
    return d


async def lock(dialog: Name, request: Request, d: Domain = Depends(auth)):
    async with request.app.state.pool.connection() as c:
        await c.execute(
            "INSERT INTO dialogs(owner,name) VALUES(%s,%s) ON CONFLICT DO NOTHING", (d.owner, dialog)
        )
        did = (await one(c, "SELECT id FROM dialogs WHERE owner=%s AND name=%s", (d.owner, dialog)))[
            "id"
        ]
        if not (await one(c, "SELECT pg_try_advisory_lock(%s) AS ok", (did,)))["ok"]:
            raise HTTPException(409, "dialog_busy")
        try:
            await c.execute(
                """UPDATE agent_requests SET state='interrupted',ended=now()
                WHERE dialog_id=%s AND state='running'""",
                (did,),
            )
            yield c, did, d
        finally:
            with anyio.CancelScope(shield=True):
                await c.execute("SELECT pg_advisory_unlock(%s)", (did,))


def trace(d):
    safe = scrub(dump(d.events), d.headers["Authorization"].removeprefix("Bearer "))
    return Jsonb(
        dict(request_id=d.rid, owner=d.owner, version=manifest()["version"], events=json.loads(safe))
    )


async def finish(c, d, state, response):
    await c.execute(
        "UPDATE agent_requests SET state=%s,trace=%s,response=%s,ended=now() WHERE request_id=%s",
        (state, trace(d), Jsonb(response), d.rid),
    )


def event(name, data):
    return f"event: {name}\ndata: {dump(data)}\n\n"


async def stream(c, did, d, body, existing):
    if existing:
        yield event("start", dict(request_id=existing["request_id"], replay=True))
        result = existing["response"] or {}
        if existing["state"] == "completed":
            yield event("text", dict(text=result["answer"]))
            if result.get("proposal"):
                yield event("proposal", result["proposal"])
        yield event("finish", dict(state=existing["state"]))
        return
    info = {}
    answer = ""
    state = "cancelled"
    reason = ""
    start = time.monotonic()
    try:
        yield event("start", dict(request_id=d.rid))
        async with asyncio.timeout(cfg.runtime.deadline), slots:
            async for kind, data in respond(c, d, did, body.text, info):
                if kind == "text":
                    answer += data["text"]
                yield event(kind, data)
            state = "completed"
    except HTTPException as e:
        if e.status_code == 404:
            answer = "Обращение недоступно. Можно проверить только своё обращение."
            yield event("text", dict(text=answer))
            state = "completed"
        else:
            state, reason = "dependency_error", "domain_rejected"
    except (TimeoutError, httpx.TimeoutException):
        state, reason = "timeout", "deadline_exceeded"
    except Limit as e:
        state, reason = "limit_reached", str(e)
    except BadTool as e:
        state, reason = "invalid_tool", str(e)
    except Exception as e:
        state, reason = "dependency_error", type(e).__name__
    finally:
        with anyio.CancelScope(shield=True):
            d.events.append(
                dict(
                    stage="finish",
                    state=state,
                    reason=reason,
                    ms=round(1000 * (time.monotonic() - start), 2),
                )
            )
            async with c.transaction():
                result = dict(reason=reason)
                if state == "completed":
                    if p := info.get("proposal"):
                        await save_proposal(c, did, p)
                        result["proposal"] = p
                    await c.execute(
                        """INSERT INTO messages(dialog_id,request_id,question,answer,facts,corpus)
                        VALUES(%s,%s,%s,%s,%s,%s)""",
                        (did, d.rid, body.text, answer, Jsonb(info["facts"]), info["corpus"]),
                    )
                    result["answer"] = answer
                await finish(c, d, state, result)
    if state == "completed" and info.get("proposal"):
        yield event("proposal", info["proposal"])
    yield event("finish", dict(state=state, reason=reason))


@app.post("/dialogs/{dialog}/messages")
async def messages(body: Message, session=Depends(lock)):
    c, did, d = session
    fp = digest(body.text)
    existing = await one(
        c, "SELECT * FROM agent_requests WHERE dialog_id=%s AND client_key=%s", (did, body.key)
    )
    if existing and existing["fingerprint"] != fp:
        raise HTTPException(409, "key_conflict")
    if not existing:
        await c.execute(
            """INSERT INTO agent_requests(request_id,dialog_id,client_key,fingerprint,trace)
          VALUES(%s,%s,%s,%s,%s)""",
            (d.rid, did, body.key, fp, trace(d)),
        )
    return StreamingResponse(
        stream(c, did, d, body, existing),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/dialogs/{dialog}/proposals/{pid}/confirm")
async def confirmation(pid: Name, body: Confirmation, session=Depends(lock)):
    c, did, d = session
    d.events.append(dict(stage="confirm", proposal_id=pid))
    await c.execute(
        "INSERT INTO agent_requests(request_id,dialog_id,fingerprint,trace) VALUES(%s,%s,%s,%s)",
        (d.rid, did, digest(pid), trace(d)),
    )
    try:
        result = await confirm(c, d, did, pid, body.key)
    except HTTPException as e:
        await finish(
            c, d, "outcome_unknown" if e.status_code == 502 else "rejected", dict(code=e.status_code)
        )
        raise HTTPException(e.status_code, e.detail, headers={"X-Request-ID": d.rid}) from None
    await finish(c, d, "completed", result)
    return dict(request_id=d.rid, **result)


@app.get("/requests/{rid}")
async def status(rid: Name, request: Request, d: Domain = Depends(auth)):
    async with request.app.state.pool.connection() as c:
        res = await one(
            c,
            """SELECT request_id,state,response FROM agent_requests r JOIN dialogs ON dialog_id=id
        WHERE owner=%s AND request_id=%s""",
            (d.owner, rid),
        )
        if not res:
            raise HTTPException(404)
        return res


@app.put("/memory/{name}")
async def put(name: Name, body: Fact, request: Request, d: Domain = Depends(auth)):
    async with request.app.state.pool.connection() as c:
        try:
            return await remember(c, d.owner, name, body.value)
        except httpx.HTTPError:
            raise HTTPException(503, "embedding_unavailable") from None


@app.get("/memory/{name}")
async def get(name: Name, request: Request, d: Domain = Depends(auth)):
    async with request.app.state.pool.connection() as c:
        fact = await one(
            c,
            "SELECT name,value,version FROM memory_facts WHERE owner=%s AND name=%s AND NOT deleted",
            (d.owner, name),
        )
        if not fact:
            raise HTTPException(404)
        return fact


@app.delete("/memory/{name}")
async def delete(name: Name, request: Request, d: Domain = Depends(auth)):
    async with request.app.state.pool.connection() as c:
        # Keep a stale vector until compaction, so the read path must recheck the fact.
        await c.execute(
            """UPDATE memory_facts SET deleted=true,value=NULL,version=version+1
        WHERE owner=%s AND name=%s AND NOT deleted""",
            (d.owner, name),
        )
        return dict(deleted=True)
