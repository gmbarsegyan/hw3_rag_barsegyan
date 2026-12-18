import os
import json
import argparse
import time
import httpx
from nimbus.config import dump


def client(user="alice"):
    token = os.environ["TOKEN_" + user.upper()]
    return httpx.Client(
        base_url=os.getenv("AGENT_URL", "http://agent:8000"),
        headers={"Authorization": "Bearer " + token},
        timeout=110,
    )


def chat(c, dialog, text, key=None, show=False):
    result = dict(answer="", sources=[], ttft_ms=None, state="incomplete", request_id=None)
    start = time.monotonic()
    try:
        with c.stream("POST", f"/dialogs/{dialog}/messages", json=dict(text=text, key=key)) as res:
            result["http"] = res.status_code
            res.raise_for_status()
            for line in res.iter_lines():
                if line.startswith("event: "):
                    kind = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                    if kind == "text":
                        if result["ttft_ms"] is None and data["text"].strip():
                            result["ttft_ms"] = round((time.monotonic() - start) * 1000, 2)
                        result["answer"] += data["text"]
                        if show:
                            print(data["text"], end="", flush=True)
                    elif kind in ("start", "finish"):
                        result.update(data)
                    else:
                        result[kind] = data
                        if show:
                            print(dump(data))
    except (httpx.HTTPError, ValueError) as e:
        result["state"] = type(e).__name__
    result["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
    if show:
        print("\n", result["request_id"], result["state"], result.get("reason", ""))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", default="alice")
    parser.add_argument("--key")
    parser.add_argument("action", choices=["chat", "confirm", "remember", "forget", "recall", "status"])
    parser.add_argument("name")
    parser.add_argument("value", nargs="?")
    a = parser.parse_args()
    with client(a.user) as c:
        if a.action == "chat":
            return chat(c, a.name, a.value, a.key, True)
        if a.action == "confirm":
            if not a.key or not a.value:
                parser.error("confirm DIALOG PROPOSAL_ID --key KEY")
            res = c.post(f"/dialogs/{a.name}/proposals/{a.value}/confirm", json=dict(key=a.key))
        elif a.action == "status":
            res = c.get("/requests/" + a.name)
        else:
            res = c.request(
                {"remember": "PUT", "forget": "DELETE", "recall": "GET"}[a.action],
                "/memory/" + a.name,
                json={"value": a.value} if a.action == "remember" else None,
            )
        print(res.status_code, res.text)


if __name__ == "__main__":
    main()
