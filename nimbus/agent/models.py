"""The HTTP transport is identical for a local model and an external provider."""

import os
import json
import httpx
import math
import asyncio
from nimbus.config import cfg, dump

chat = os.environ.get("LLM_BASE_URL", "").rstrip("/")
embedding = (os.getenv("EMBEDDING_BASE_URL") or chat).rstrip("/")


def headers(kind):
    key = os.getenv(kind + "_API_KEY") or (os.getenv("LLM_API_KEY") if embedding == chat else None)
    return {"Authorization": "Bearer " + key} if key else {}


async def embed(texts):
    if not texts:
        return []
    async with httpx.AsyncClient(timeout=cfg.runtime.model_timeout) as client:
        for attempt in range(2):
            try:
                resp = await client.post(
                    embedding + "/embeddings",
                    headers=headers("EMBEDDING"),
                    json=dict(model=cfg.model.embedding, input=texts, encoding_format="float"),
                )
                resp.raise_for_status()
                break
            except httpx.TransportError:
                if attempt:
                    raise
                await asyncio.sleep(0.1)
    data = sorted(resp.json()["data"], key=lambda item: item["index"])
    vecs = [r["embedding"] for r in data]
    if (
        len(vecs) != len(texts)
        or not vecs[0]
        or any(len(v) != len(vecs[0]) or not all(map(math.isfinite, v)) or not any(v) for v in vecs)
    ):
        raise ValueError("bad embeddings")
    return [dump(v) for v in vecs]


async def generate(system, payload, events, schema=None):
    planner = schema is not None
    content = dump(payload)
    messages = [dict(role="system", content=system), dict(role="user", content=content)]
    body = dict(
        model=cfg.model.chat,
        messages=messages,
        temperature=cfg.model.temperature,
        max_tokens=cfg.model.output,
        stream=not planner,
    )
    if planner:
        body["response_format"] = dict(type="json_schema", json_schema=dict(name="plan", schema=schema))
    else:
        body["stream_options"] = {"include_usage": True}
    if cfg.model.chat.startswith("qwen3"):
        body["chat_template_kwargs"] = {"enable_thinking": False}
    ev = dict(stage="plan" if planner else "answer", input_chars=len(content) + len(system))
    events.append(ev)
    async with httpx.AsyncClient(timeout=cfg.runtime.model_timeout) as client:
        url = chat + "/chat/completions"
        if planner:
            res = await client.post(url, headers=headers("LLM"), json=body)
            res.raise_for_status()
            raw = res.json()
            ev["usage"] = raw.get("usage")
            yield raw["choices"][0]["message"]["content"]
            return
        async with client.stream("POST", url, headers=headers("LLM"), json=body) as res:
            res.raise_for_status()
            stopped = False
            async for line in res.aiter_lines():
                if not line.startswith("data:"):
                    continue
                value = line[5:].strip()
                if value == "[DONE]":
                    if not stopped:
                        raise ValueError("unfinished generation")
                    return
                part = json.loads(value)
                if part.get("usage"):
                    ev["usage"] = part["usage"]
                for choice in part["choices"]:
                    if choice.get("finish_reason") == "stop":
                        stopped = True
                    if text := choice["delta"].get("content"):
                        yield text
            raise ValueError("stream closed")
