"""OpenAI-compatible deterministic test double. No production code uses these triggers."""

import asyncio
import json
from fastapi import FastAPI
from fastapi.responses import StreamingResponse, JSONResponse

app = FastAPI()


@app.post("/v1/embeddings")
async def embed(body: dict):
    return {
        "data": [
            dict(index=i, embedding=[1.0, float("файл" in x), float("Linux" in x)])
            for i, x in enumerate(body["input"])
        ]
    }


@app.post("/v1/chat/completions")
async def generate(body: dict):
    ctx = json.loads(body["messages"][-1]["content"])
    q = ctx["question"]
    if q == "fail":
        return JSONResponse({}, 503)
    if q == "wait":
        await asyncio.sleep(4)
    if not body["stream"]:
        action, args, source = "account", {}, 0
        if q.startswith("T"):
            action, args = "ticket", dict(ticket_id=q)
        if q == "bad":
            args = {"tenant_id": "other"}
        if q == "loop":
            action, args = "search", dict(query=q)
        if q.startswith("draft"):
            action, args = (
                "prepare",
                dict(subject=q, description="help", service_id="upload", priority="P2"),
            )
        if q == "status":
            action, args = "status", dict(service_id="upload")
        if q == "memory":
            action = "memory"
        if q in ("rule", "slow", "partial", "good"):
            action, source = "rules", 1
        data = json.dumps(dict(action=action, source=source, arguments=args))
        return dict(choices=[dict(message=dict(content=data))])

    async def stream():
        for text in ["Ответ ", json.dumps(ctx, ensure_ascii=False)]:
            yield "data: " + json.dumps(dict(choices=[dict(delta=dict(content=text))])) + "\n\n"
            if q == "slow":
                await asyncio.sleep(2)
            if q == "partial":
                return
        yield 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

    return StreamingResponse(stream(), media_type="text/event-stream")
