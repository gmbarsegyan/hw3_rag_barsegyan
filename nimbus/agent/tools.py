import os
import time
import httpx
from fastapi import HTTPException
from pydantic import ValidationError
from nimbus.api.contracts import (
    Account,
    Status,
    Ticket,
    Identity,
    Empty,
    Lookup,
    CheckService,
    Created,
    Draft,
    Search,
    Proposal,
)
from nimbus.storage.db import one
from nimbus.config import cfg, digest
from psycopg.types.json import Jsonb
from uuid import uuid4


class Limit(Exception):
    pass


class BadTool(Exception):
    pass


READS = {
    "get_account": (Empty, Account, "/account"),
    "get_service_status": (CheckService, Status, "/services/{service_id}/status"),
    "get_ticket": (Lookup, Ticket, "/tickets/{ticket_id}"),
}


class Domain:
    def __init__(self, authorization, rid):
        self.rid = rid
        self.headers = {
            "Authorization": authorization,
            "X-Domain-Key": os.environ["DOMAIN_API_KEY"],
            "X-Request-ID": rid,
        }
        self.events = []
        self.calls = {}

    async def http(self, path, model, body=None, key=None):
        async with httpx.AsyncClient(
            base_url=os.environ["DOMAIN_URL"], timeout=cfg.runtime.http_timeout, headers=self.headers
        ) as client:
            if body is None:
                for attempt in range(2):
                    try:
                        response = await client.get(path)
                        break
                    except httpx.TransportError:
                        if attempt:
                            raise
                        self.events.append(dict(stage="read_retry"))
            else:
                response = await client.post(path, json=body, headers={"Idempotency-Key": key})
            if response.status_code in (401, 404, 409):
                raise HTTPException(response.status_code)
            response.raise_for_status()
            return model.model_validate(response.json())

    async def authenticate(self):
        self.user = await self.http("/me", Identity)
        self.owner = self.user.owner

    def count(self, name, args):
        ident = digest([name, args])
        self.calls[ident] = self.calls.get(ident, 0) + 1
        if sum(self.calls.values()) > cfg.runtime.max_calls or self.calls[ident] > cfg.runtime.max_same:
            raise Limit("tool_limit")

    def validate(self, name, args):
        self.count(name, args)
        schemas = {
            **{k: v[0] for k, v in READS.items()},
            "search_knowledge": Search,
            "prepare_ticket": Draft,
        }
        if name not in schemas:
            raise BadTool("unknown_or_forbidden_tool")
        try:
            return schemas[name].model_validate(args)
        except ValidationError:
            raise BadTool("invalid_arguments") from None

    async def read(self, name, args):
        data = self.validate(name, args).model_dump()
        _, model, path = READS[name]
        entry = dict(tool=name, args=data)
        self.events.append(entry)
        start = time.monotonic()
        try:
            response = await self.http(path.format(**data), model)
            if isinstance(response, Account) and response.tenant_id != self.user.tenant_id:
                raise BadTool("wrong_tenant")
            entry["result"] = response.model_dump()
            return entry["result"]
        except HTTPException as e:
            entry["error"] = e.status_code
            raise
        finally:
            entry["ms"] = round(1000 * (time.monotonic() - start), 2)


async def prepare(c, domain, dialog, args):
    draft = domain.validate("prepare_ticket", args)
    if draft.priority == "P1":
        status = await domain.read("get_service_status", {"service_id": draft.service_id})
        if status["status"] != "outage":
            raise BadTool("P1_requires_outage")
    proposal = Proposal(proposal_id=uuid4().hex, body=draft).model_dump()
    domain.events.append(dict(tool="prepare_ticket", result=proposal))
    return proposal


async def save_proposal(c, dialog, p):
    await c.execute(
        "UPDATE proposals SET state='obsolete' WHERE dialog_id=%s AND state='draft'", (dialog,)
    )
    await c.execute(
        "INSERT INTO proposals(proposal_id,dialog_id,body,fingerprint) VALUES(%s,%s,%s,%s)",
        (p["proposal_id"], dialog, Jsonb(p["body"]), digest(p["body"])),
    )


async def confirm(c, domain, dialog, pid, key):
    async with c.transaction():
        p = await one(
            c,
            """SELECT p.* FROM proposals p JOIN dialogs d ON d.id=p.dialog_id
        WHERE proposal_id=%s AND dialog_id=%s AND owner=%s FOR UPDATE""",
            (pid, dialog, domain.owner),
        )
        if not p:
            raise HTTPException(404)
        if p["state"] == "obsolete" or digest(p["body"]) != p["fingerprint"]:
            raise HTTPException(409)
        await c.execute(
            "INSERT INTO confirmations VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
            (domain.owner, key, pid),
        )
        saved = await one(
            c,
            "SELECT proposal_id FROM confirmations WHERE owner=%s AND client_key=%s",
            (domain.owner, key),
        )
        if saved["proposal_id"] != pid:
            raise HTTPException(409)
        if p["ticket_id"]:
            domain.events.append(dict(tool="create_ticket", result=p["ticket_id"], replay="agent"))
            return dict(ticket_id=p["ticket_id"], replay=True)
        await c.execute("UPDATE proposals SET state='confirmed' WHERE proposal_id=%s", (pid,))
    ev = dict(tool="create_ticket", proposal_id=pid, body_hash=p["fingerprint"])
    domain.events.append(ev)
    try:
        result = await domain.http(
            "/tickets", Created, Draft(**p["body"]).model_dump(), digest([domain.owner, pid])
        )
    except httpx.HTTPError:
        await c.execute("UPDATE proposals SET state='outcome_unknown' WHERE proposal_id=%s", (pid,))
        ev["error"] = "outcome_unknown"
        raise HTTPException(502, "outcome_unknown") from None
    ev["result"] = result.model_dump()
    await c.execute(
        "UPDATE proposals SET ticket_id=%s,state='created' WHERE proposal_id=%s",
        (result.ticket_id, pid),
    )
    return result.model_dump()
