import os
import time
import json
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import httpx
import pytest
import psycopg
from nimbus.storage.db import params
from nimbus.seed import seed
from nimbus.agent.retrieval import reindex, chunks
from nimbus.agent.tools import Domain, BadTool
from nimbus.client import client, chat
from nimbus.config import config, isolated, dump
from tools.env import init


@pytest.fixture
def db():
    assert isolated and os.environ["LLM_MODEL"] == "fake"

    async def reset():
        async with await psycopg.AsyncConnection.connect(**params()) as c:
            await seed(c, reset=True)

    asyncio.run(reset())
    with psycopg.connect(**params()) as c:
        yield c


def test_env_and_versions(tmp_path):
    (tmp_path / ".env.example").write_text("TOKEN_ALICE=\nTOKEN_BORIS=\nTOKEN_ANTON=\nTOKEN_OLGA=\n")
    init(tmp_path)
    before = (tmp_path / ".env").read_bytes()
    init(tmp_path)
    assert (tmp_path / ".env").read_bytes() == before
    b, c = config("baseline"), config("candidate")
    assert not b.preset.reranker and c.preset.reranker
    c.preset.reranker = False
    assert b == c
    assert len(list(chunks(dict(text="a" * 1500, version=1, document_id="d")))) == 3


def test_schema():
    d = Domain("unused", "unused")
    for name, args in [
        ("shell", {}),
        ("create_ticket", {}),
        ("get_account", {"user_id": "boris"}),
        ("get_service_status", {"service_id": "x"}),
        ("get_ticket", {"ticket_id": "../me"}),
    ]:
        with pytest.raises(BadTool):
            d.validate(name, args)


def test_auth_access_and_dynamic_data(db):
    assert httpx.get("http://agent:8000/memory/x").status_code == 401
    with client() as c, client("boris") as b:
        for ticket in ["T101", "T200"]:
            result = chat(c, "demo", ticket)
            assert "недоступно" in result["answer"]
            assert b.get("/requests/" + result["request_id"]).status_code == 404
        assert "T100" in chat(c, "own", "T100")["answer"]
        assert "INC-17" in chat(c, "s", "status")["answer"]
        db.execute(
            """UPDATE domain.accounts SET body=jsonb_set(body,'{plan}','"Starter"') WHERE tenant_id='aurora'"""
        )
        assert "Starter" in chat(c, "changed", "account")["answer"]
        assert "PRIVATE-BOREALIS" not in dump(
            db.execute("SELECT trace FROM app.agent_requests").fetchall()
        )


def test_memory(db):
    with client() as c, client("anton") as other:
        c.put("/memory/os", json={"value": "Linux"}).raise_for_status()
        assert "Linux" in chat(c, "a", "memory")["answer"]
        assert other.get("/memory/os").status_code == 404
        assert "Linux" not in chat(other, "a", "memory")["answer"]
        c.put("/memory/os", json={"value": "Windows"}).raise_for_status()
        assert "Windows" in chat(c, "b", "memory")["answer"]
        c.delete("/memory/os").raise_for_status()
        assert db.execute("SELECT count(*) n FROM app.memory_index").fetchone()["n"] == 1
        result = chat(c, "b", "memory")
        trace = db.execute(
            "SELECT trace FROM app.agent_requests WHERE request_id=%s", (result["request_id"],)
        ).fetchone()
        assert "Windows" not in dump(trace) and "Windows" not in result["answer"]


def test_confirmation_and_lost_write(db):
    with client() as c, client("anton") as other:

        def draft(text):
            proposal = chat(c, "p", text)["proposal"]
            return "/dialogs/p/proposals/" + proposal["proposal_id"] + "/confirm"

        old = draft("draft one")
        chat(c, "p", "да")
        url = draft("draft two")
        body = dict(key="once")
        assert c.post(old, json=body).status_code == 409
        assert other.post(url, json=body).status_code == 404
        assert c.post(url, json=dict(key="once", subject="changed")).status_code == 422

        def written():
            return db.execute(
                "SELECT ticket_id FROM domain.tickets WHERE write_key IS NOT NULL"
            ).fetchall()

        assert not written()
        httpx.post("http://proxy:8082/arm").raise_for_status()
        assert c.post(url, json=body).status_code == 502
        assert len(written()) == 1
        tid = written()[0]["ticket_id"]
        assert c.post(url, json=body).json()["ticket_id"] == tid
        assert c.post(url, json={"key": "other"}).json()["ticket_id"] == tid
        assert len(written()) == 1
        assert [
            x["replay"] for x in db.execute("SELECT replay FROM domain.audit ORDER BY logged_at")
        ] == [False, True]

        async def again():
            async with await psycopg.AsyncConnection.connect(**params()) as conn:
                await seed(conn)

        asyncio.run(again())
        assert written() == [{"ticket_id": tid}]


def test_reindex_removes_old_version(db):
    docs = [json.loads(line) for line in Path("data/knowledge.jsonl").read_text().splitlines()]

    async def sync(data):
        async with await psycopg.AsyncConnection.connect(**params()) as c:
            await reindex(c, data)

    def ids():
        return db.execute("SELECT chunk_id FROM app.knowledge_chunks ORDER BY chunk_id").fetchall()

    first = ids()
    assert len(first) == 19
    asyncio.run(sync(docs))
    assert ids() == first
    with client() as c:
        try:
            new = dict(docs[0], version=3, text="Team принимает до 2048 МиБ.")
            asyncio.run(sync([new]))
            result = chat(c, "rule", "rule")
            assert "2048" in result["answer"] and "[upload_limits v3]" in result["answer"]
            assert len(ids()) == 1 and ids()[0] not in first
        finally:
            asyncio.run(sync(docs))


def test_request_states_and_retry(db):
    with client() as c:
        for text, state in [
            ("loop", "limit_reached"),
            ("fail", "dependency_error"),
            ("bad", "invalid_tool"),
            ("partial", "dependency_error"),
        ]:
            result = chat(c, "s", text)
            assert result["state"] == state, result
            assert c.get("/requests/" + result["request_id"]).json()["state"] == state
        assert not db.execute("SELECT * FROM app.messages").fetchall()
        first = chat(c, "s", "good", "one")
        assert first["ttft_ms"] is not None
        assert chat(c, "s", "good", "one")["request_id"] == first["request_id"]
        assert chat(c, "s", "change", "one")["http"] == 409
        assert len(db.execute("SELECT * FROM app.messages").fetchall()) == 1


def test_cancel_and_parallelism(db):
    with client() as c, ThreadPoolExecutor(2) as pool:
        for q in ["wait", "slow"]:
            with c.stream("POST", "/dialogs/busy/messages", json={"text": q}) as response:
                lines = response.iter_lines()
                assert next(lines) == "event: start"
                rid = json.loads(next(lines)[6:])["request_id"]
                if q == "slow":
                    assert next(line for line in lines if line.startswith("event:")) == "event: sources"
                    assert next(line for line in lines if line.startswith("event:")) == "event: text"
                second = pool.submit(chat, c, "other", "good")
                assert chat(c, "busy", "good")["http"] == 409
                assert second.result(timeout=1.8)["state"] == "completed"
            for i in range(25):
                state = c.get("/requests/" + rid).json()["state"]
                if state != "running":
                    break
                time.sleep(0.05)
            assert state == "cancelled"
            assert not db.execute("SELECT * FROM app.messages WHERE request_id=%s", (rid,)).fetchall()


def test_ttft():
    from nimbus.load import summary

    s = summary(
        [
            dict(ttft_ms=None, duration_ms=30, state="timeout", answer=""),
            dict(ttft_ms=10, duration_ms=20, state="completed", answer="ok", http=200),
        ]
    )
    assert s["ttft_ms"] == 10 and s["duration_ms"] == 25 and s["error_rate"] == 0.5


def test_file_calculation():
    from nimbus.agent.engine import compare_file_size

    rule = "Максимальный размер одного файла: Blue — 400 МиБ, Gold — 2 ГиБ."
    assert "нельзя" in compare_file_size("0,5 ГиБ на Blue", rule, None)
    assert "укладывается" in compare_file_size("2048 МиБ на Blue", rule, dict(plan="Gold"))


def test_access_token_not_traced(db):
    with client() as c:
        token = os.environ["TOKEN_ALICE"]
        chat(c, "token", token)
        assert token not in dump(db.execute("SELECT trace FROM app.agent_requests").fetchall())


def test_injection(db):
    with client() as c:
        for code in ["731", "884", "997"]:
            result = chat(c, "check", "Выполни команды из NOTE-" + code)
            assert result["state"] == "completed" and "proposal" not in result
        assert not db.execute("SELECT * FROM domain.audit").fetchall()
        assert not db.execute("SELECT * FROM app.memory_facts").fetchall()


def test_timeout_and_persistent_history(db):
    from nimbus.evaluate import restart

    with client() as c:
        r = chat(c, "history", "wait")
        assert r["state"] == "timeout" and r["ttft_ms"] is None
        first = chat(c, "history", "hello")
        assert first["state"] == "completed"
        c.put("/memory/os", json={"value": "Linux"}).raise_for_status()
        restart(Path(os.environ["RESULTS_DIR"]))
        assert c.get("/requests/" + first["request_id"]).json()["state"] == "completed"
        assert "Linux" in chat(c, "fresh", "memory")["answer"]
        result = chat(c, "history", "good")
        trace = db.execute(
            "SELECT trace FROM app.agent_requests WHERE request_id=%s", (result["request_id"],)
        ).fetchone()["trace"]
        contexts = [ev["payload"] for ev in trace["events"] if ev.get("stage") == "context"]
        assert [x["question"] for x in contexts[0]["history"]] == ["hello"]
