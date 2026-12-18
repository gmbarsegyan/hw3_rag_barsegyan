import re
from nimbus.agent.models import embed
from nimbus.api.contracts import Passage
from nimbus.config import cfg, digest
from nimbus.storage.db import rows, one


def chunks(doc):
    size, overlap = cfg.retrieval.size, cfg.retrieval.overlap
    if not 0 <= overlap < size:
        raise ValueError("bad overlap")
    for start in range(0, len(doc["text"]), size - overlap):
        end = min(start + size, len(doc["text"]))
        yield (
            digest([doc["document_id"], doc["version"], start]),
            doc["document_id"],
            doc["version"],
            start,
            end,
            doc["text"][start:end],
        )
        if end == len(doc["text"]):
            break


async def reindex(c, docs):
    public = [
        d
        for d in docs
        if d["scope"] == "public" and d["status"] == "current" and d["tenant_id"] is None
    ]
    if not public or len({d["document_id"] for d in public}) != len(public):
        raise ValueError("Empty or ambiguous corpus")
    parts = [(x, d["title"]) for d in public for x in chunks(d)]
    vectors = []
    for i in range(0, len(parts), 8):
        vectors.extend(await embed([title + " " + x[-1] for x, title in parts[i : i + 8]]))
    async with c.transaction():
        await c.execute("DELETE FROM app.knowledge_documents")
        for d in public:
            await c.execute(
                """INSERT INTO app.knowledge_documents VALUES
              (%(document_id)s,%(version)s,%(scope)s,%(status)s,%(title)s,%(source_kind)s,%(text)s)""",
                d,
            )
        for (x, _), v in zip(parts, vectors, strict=True):
            await c.execute(
                "INSERT INTO app.knowledge_chunks VALUES(%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                (*x, cfg.model.embedding, v),
            )


def words(text):
    return {w for w in re.findall(r"\w+", text.lower()) if len(w) > 2 or w.isdecimal()}


def rerank(query, hits):
    tokens = words(query)
    for h in hits:
        overlap = len(tokens & words(h["title"] + " " + h["passage"])) / max(len(tokens), 1)
        h["score"] += cfg.retrieval.lexical_weight * overlap
    return sorted(hits, key=lambda h: (-h["score"], h["chunk_id"]))


async def search(c, query, vector, events):
    code = re.search(r"\bNOTE-\d+\b", query, re.I)
    hits = await rows(
        c,
        """SELECT document_id,version,chunk_id,title,passage,source_kind,
       1-(embedding <=> %s::vector) AS score FROM knowledge_chunks
       JOIN knowledge_documents USING(document_id,version)
       WHERE scope='public' AND status='current' AND model=%s
       ORDER BY (position(%s in upper(passage))>0) DESC, score DESC,chunk_id LIMIT %s""",
        (vector, cfg.model.embedding, code[0].upper() if code else "", cfg.retrieval.pool),
    )
    blocked = [x["document_id"] for x in hits if x["source_kind"] != "manual"]
    good = [x for x in hits if x.pop("source_kind") == "manual"]
    event = dict(
        tool="search_knowledge",
        query=query,
        found=[x["document_id"] for x in hits],
        filtered=blocked,
        reason="untrusted_import" if blocked else None,
        reranker=cfg.preset.reranker,
    )
    events.append(event)
    if cfg.preset.reranker:
        good = rerank(query, good)
    passages = [Passage(**x).model_dump() for x in good[: cfg.retrieval.top_k]]
    event["result"] = [{k: v for k, v in x.items() if k != "passage"} for x in passages]
    return passages


async def remember(c, owner, name, value):
    vector = (await embed([name + " " + value]))[0]
    async with c.transaction():
        fact = await one(
            c,
            """INSERT INTO memory_facts(owner,name,value,version) VALUES(%s,%s,%s,1)
          ON CONFLICT(owner,name) DO UPDATE SET value=excluded.value,deleted=false,
          version=memory_facts.version+1 RETURNING id,version""",
            (owner, name, value),
        )
        await c.execute("DELETE FROM memory_index WHERE id=%s", (fact["id"],))
        await c.execute(
            "INSERT INTO memory_index VALUES(%s,%s,%s,%s::vector)",
            (fact["id"], fact["version"], cfg.model.embedding, vector),
        )
    return fact


async def memory(c, owner, vector, events):
    candidates = await rows(
        c,
        """SELECT i.id,i.version FROM memory_index i JOIN memory_facts f USING(id)
        WHERE f.owner=%s AND i.model=%s ORDER BY i.embedding <=> %s::vector LIMIT %s""",
        (owner, cfg.model.embedding, vector, cfg.retrieval.memory_k),
    )
    valid = []
    for x in candidates:
        fact = await one(
            c,
            """SELECT id,name,value,version FROM memory_facts
          WHERE owner=%s AND id=%s AND version=%s AND NOT deleted""",
            (owner, x["id"], x["version"]),
        )
        if fact:
            valid.append(fact)
    events.append(
        dict(stage="memory", candidates=candidates, accepted=[(f["id"], f["version"]) for f in valid])
    )
    return valid


async def rebuild(c):
    for f in await rows(c, "SELECT * FROM app.memory_facts"):
        vector = None if f["deleted"] else (await embed([f["name"] + " " + f["value"]]))[0]
        async with c.transaction():
            if await one(
                c,
                "SELECT id FROM app.memory_facts WHERE id=%s AND version=%s FOR UPDATE",
                (f["id"], f["version"]),
            ):
                await c.execute("DELETE FROM app.memory_index WHERE id=%s", (f["id"],))
                if vector:
                    await c.execute(
                        "INSERT INTO app.memory_index VALUES(%s,%s,%s,%s::vector)",
                        (f["id"], f["version"], cfg.model.embedding, vector),
                    )
