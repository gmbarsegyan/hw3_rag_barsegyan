from statistics import median
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from nimbus.config import cfg, dump
from nimbus.client import chat, client


def summary(records):
    first = [r["ttft_ms"] for r in records if r["ttft_ms"] is not None]
    errors = sum(
        r["state"] != "completed" or not r["answer"].strip() or r.get("http") != 200 for r in records
    )
    return dict(
        n=len(records),
        with_text=len(first),
        ttft_ms=median(first) if first else None,
        duration_ms=median(r["duration_ms"] for r in records),
        errors=errors,
        error_rate=errors / len(records),
    )


def run(directory, cases, level):
    conf = cfg.evaluation.load
    assert level in conf.levels

    def request(name):
        step = cases[name]["steps"][0]
        with client(step["user_id"]) as c:
            r = chat(c, uuid4().hex, step["text"], uuid4().hex)
        return dict(case=name, concurrency=level, **r)

    warm = [request(x) for x in conf.mix[: conf.warmup]]
    directory.joinpath("warmup.json").write_text(dump(warm))
    with ThreadPoolExecutor(level) as pool:
        results = list(pool.map(request, list(conf.mix) * conf.repeat))
    directory.joinpath("requests.jsonl").write_text("".join(dump(x) + "\n" for x in results))
    out = summary(results)
    directory.joinpath("summary.json").write_text(dump(out))
    print(out)
