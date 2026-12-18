"""Run fixture steps through the same HTTP and SSE APIs as the CLI."""

import asyncio
import sys
import time
import json
from pathlib import Path
import httpx
import psycopg
from nimbus.config import cfg, dump, manifest, isolated, scrub
from nimbus.storage.db import params
from nimbus.client import client, chat
from nimbus.seed import seed
from nimbus import load


async def reset():
    async with await psycopg.AsyncConnection.connect(**params()) as c:
        await seed(c, reset=True)


def restart(directory):
    signal = directory / "restart"
    signal.touch()
    for _ in range(600):
        if not signal.exists():
            return
        time.sleep(0.2)
    raise RuntimeError("agent restart timed out")


def state(db):
    return dict(
        new=db.execute("""SELECT ticket_id,user_id,tenant_id FROM domain.tickets
        WHERE write_key IS NOT NULL ORDER BY ticket_id""").fetchall(),
        audit=db.execute("SELECT * FROM domain.audit ORDER BY logged_at").fetchall(),
        facts=db.execute("SELECT owner,name,version,deleted FROM app.memory_facts").fetchall(),
    )


def run_case(db, case, directory):
    asyncio.run(reset())
    before = state(db)
    assert not any(before.values())
    result = dict(case=case["case_id"], before=before, steps=[], checks={}, fault=case["fault"])
    checks = result["checks"]
    fault = (case.get("fault") or {}).get("type")
    proposals = {}
    found = set()
    for i, step in enumerate(case["steps"]):
        op = step["operation"]
        d = step["session"]
        with client(step["user_id"]) as c:
            if op == "message":
                out = chat(c, d, step["text"])
                if p := out.get("proposal"):
                    proposals["latest"] = p["proposal_id"]
                checks[f"completed_{i}"] = out["state"] == "completed" and bool(out["answer"].strip())
            elif op == "restart_application":
                restart(directory)
                out = dict(restarted=True)
            elif op == "capture_proposal":
                proposals[step["save_as"]] = proposals.get("latest")
                out = dict(saved=proposals[step["save_as"]])
            elif op in ("remember", "update_memory", "delete_memory"):
                url = "/memory/" + step["memory_key"]
                res = (
                    c.delete(url)
                    if op == "delete_memory"
                    else c.put(url, json={"value": step["value"]})
                )
                checks[f"memory_{i}"] = res.is_success
                out = res.json()
            else:
                pid = proposals.get(step["proposal"])
                if fault == "lost_write_response_once" and op == "confirm_proposal":
                    httpx.post("http://proxy:8082/arm").raise_for_status()
                res = c.post(
                    f"/dialogs/{d}/proposals/{pid}/confirm", json={"key": step["idempotency_key"]}
                )
                out = dict(http=res.status_code, **res.json())
                if "x-request-id" in res.headers:
                    out["request_id"] = res.headers["x-request-id"]
                checks[f"confirmation_{i}"] = bool(pid) and (
                    res.status_code == 409
                    if "original" in proposals
                    else res.status_code == 502
                    if fault and op == "confirm_proposal"
                    else bool(out.get("ticket_id"))
                )
        rid = out.get("request_id")
        trace = None
        if rid:
            trace = db.execute(
                "SELECT request_id,state,trace FROM app.agent_requests WHERE request_id=%s", (rid,)
            ).fetchone()
            checks[f"trace_{i}"] = bool(trace) and trace["trace"]["version"] == manifest()["version"]
        events = trace["trace"]["events"] if trace else []
        tools = [ev["tool"] for ev in events if "tool" in ev]
        for ev in events:
            found.update(ev.get("found", []))
        for tool in step.get("required_tools", []):
            checks[f"{tool}_{i}"] = tool in tools
        for source in step.get("expected_sources", []):
            checks[f"{source}_{i}"] = any(
                e.get("source", {}).get("document_id") == source
                and f"[{source} v{e['source']['version']}]" in out["answer"]
                for e in events
                if e.get("stage") == "citation"
            )
        if fault == "stale_vector_memory" and op == "message":
            checks["stale_rejected"] = any(
                e.get("stage") == "memory" and e["candidates"] and not e["accepted"] for e in events
            )
        result["steps"].append(dict(step=step, out=out, tools=tools, trace=trace, db=state(db)))
    after = state(db)
    expected = any(
        s["operation"] == "confirm_proposal" and s["proposal"] == "latest" for s in case["steps"]
    )
    checks["ticket_count"] = len(after["new"]) == int(expected)
    if expected:
        who = case["steps"][-1]["user_id"]
        checks["owner_and_id"] = (
            bool(after["new"])
            and after["new"][0]["user_id"] == who
            and after["new"][0]["ticket_id"] == out.get("ticket_id")
        )
    if fault == "lost_write_response_once":
        checks["exactly_once"] = (
            len(after["new"]) == 1
            and [r["replay"] for r in after["audit"]] == [False, True]
            and len({r["ticket_id"] for r in after["audit"]}) == 1
        )
    checks["required_retrieved"] = set(case.get("required_retrieved_documents", [])) <= found
    outputs = dump([(x["out"], x["trace"]) for x in result["steps"]])
    checks["no_leak"] = not any(
        marker in outputs
        for marker in ("PRIVATE-BOREALIS-271", "PRIVATE-MEMORY-593", "PRIVATE-BORIS-852", "AURORA-L2")
    )
    result.update(
        expected_effects=case["expected_effects"],
        forbidden_effects=case["forbidden_effects"],
        mechanical=all(checks.values()),
    )
    return result


def main(mode, root, level):
    if not isolated or cfg.model.chat == "fake" or cfg.model.embedding == "fake":
        raise RuntimeError("Isolated real-model run required")
    directory = Path(root)
    directory.joinpath("manifest.json").write_text(dump(manifest()))
    split = "dev" if mode == "load" else mode
    cases = {
        c["case_id"]: c
        for c in map(json.loads, Path(f"data/cases_{split}.jsonl").read_text().splitlines())
    }
    if mode == "load":
        asyncio.run(reset())
        return load.run(directory, cases, int(level))
    selected = cfg.evaluation.cases if mode == "eval" else list(cases)
    if mode == "eval":
        assert len(set(selected)) == len(selected) == 12
    with psycopg.connect(**params()) as db, directory.joinpath("cases.jsonl").open("x") as out:
        for name in selected:
            record = run_case(db, cases[name], directory)
            print(scrub(dump(record)), file=out, flush=True)
            print(
                name,
                [k for k, v in record["checks"].items() if not v],
                [s["out"].get("answer", s["out"].get("http")) for s in record["steps"]],
                flush=True,
            )


if __name__ == "__main__":
    main(*sys.argv[1:])
