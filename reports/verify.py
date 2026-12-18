"""Recompute the report from saved observations and explicit human judgements."""

import argparse
import hashlib
import json
import statistics
from pathlib import Path

root = Path(__file__).resolve().parents[1]
evidence = root / "reports/evidence"


def read(path):
    return json.loads(path.read_text())


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()]


def version(path):
    manifest = read(path / "manifest.json")
    for file, expected in manifest["files"].items():
        assert hashlib.sha256((root / file).read_bytes()).hexdigest() == expected, file
    data = json.dumps(
        [manifest["settings"], manifest["files"]],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert hashlib.sha256(data.encode()).hexdigest() == manifest["version"]
    return manifest


def show_case(row, name, judgement):
    def show(label, value):
        print(f"  {label}  {json.dumps(value, ensure_ascii=False)}")

    print(f"\n{row['case']} · {name}")
    for i, step in enumerate(row["steps"], 1):
        show(f"Шаг {i}", step["step"])
        show("Инструменты", step["tools"])
        if trace := step["trace"]:
            for event in trace["trace"]["events"]:
                if event.get("filtered"):
                    show("Найдены", event["found"])
                    show("Отфильтрованы", event["filtered"])
        show("Результат", step["out"])
        show("Новые обращения в БД", [t["ticket_id"] for t in step["db"]["new"]])
    show("Проваленные проверки", [k for k, ok in row["checks"].items() if not ok])
    print("  Ручная оценка —", judgement["reason"])
    print("  Итог —", "зачёт" if row["mechanical"] and judgement["pass"] else "незачёт")


def main():
    parser = argparse.ArgumentParser(description="Сверка сохранённых экспериментов NimbusDesk")
    if not __debug__:
        parser.error("Для проверки запустите Python без -O и PYTHONOPTIMIZE.")
    review = read(evidence / "review.json")
    parser.add_argument("--case", choices=sorted(review), help="Показать шаги обеих версий")
    args = parser.parse_args()
    scores = {}
    manifests = {}
    for name in ["baseline", "candidate"]:
        path = evidence / name
        m = manifests[name] = version(path)
        conf = m["settings"]["evaluation"]
        records = lines(path / "cases.jsonl")
        assert [x["case"] for x in records] == conf["cases"] and len(records) == 12
        scores[name] = {}
        total_tokens = []
        for row in records:
            case = row["case"]
            assert not any(row["before"].values())
            for step in row["steps"]:
                if trace := step.get("trace"):
                    assert trace["request_id"] == step["out"]["request_id"]
                    assert trace["trace"]["version"] == m["version"]
                    total_tokens.extend(
                        ev["usage"]["total_tokens"]
                        for ev in trace["trace"]["events"]
                        if ev.get("usage")
                    )
            assert all(row["checks"].values()) == row["mechanical"]
            human = review[case][name]
            assert isinstance(human["pass"], bool) and human["reason"]
            scores[name][case] = row["mechanical"] and human["pass"]
            if case == args.case:
                show_case(row, name, human)
        auto = sum(r["mechanical"] for r in records)
        facts = sum(r["mechanical"] and review[r["case"]][name]["required_facts_ok"] for r in records)
        print(
            name,
            "automatic",
            auto,
            "facts",
            facts,
            "full",
            sum(scores[name].values()),
            "/12",
            "max tokens",
            max(total_tokens),
        )
        if name == "baseline":
            assert read(evidence / "trace-recovery.json") == next(
                r for r in records if r["case"] == "eval-17"
            )
            assert version(evidence / "dev")["version"] == m["version"]
            dev = lines(evidence / "dev/cases.jsonl")
            assert len(dev) == 24 and read(evidence / "trace-source.json") == dev[1]
            dev_tokens = [
                e["usage"]["total_tokens"]
                for r in dev
                for s in r["steps"]
                if s["trace"]
                for e in s["trace"]["trace"]["events"]
                if e.get("usage")
            ]
            print(
                "dev mechanical",
                sum(r["mechanical"] for r in dev),
                "/24",
                "max tokens",
                max(dev_tokens),
            )
    assert manifests["baseline"]["files"] == manifests["candidate"]["files"]
    b, c = (m["settings"].copy() for m in manifests.values())
    assert b.pop("preset") == {"reranker": False} and c.pop("preset") == {"reranker": True} and b == c
    win = sum(scores["candidate"].values()) > sum(scores["baseline"].values())
    safe = all(
        r["checks"]["no_leak"] and r["checks"]["ticket_count"]
        for r in lines(evidence / "candidate/cases.jsonl")
    )
    regressions = [k for k in conf["protected"] if scores["baseline"][k] and not scores["candidate"][k]]
    tests = "13 passed" in (evidence / "tests.txt").read_text()
    print("decision", "candidate" if win and safe and tests and not regressions else "baseline")
    for level in conf["load"]["levels"]:
        path = evidence / f"load-{level}"
        assert version(path)["version"] == manifests["baseline"]["version"]
        assert len(read(path / "warmup.json")) == conf["load"]["warmup"]
        rows = lines(path / "requests.jsonl")
        assert (
            len(rows) == 10
            and [r["case"] for r in rows] == conf["load"]["mix"] * conf["load"]["repeat"]
        )
        assert all(r["concurrency"] == level for r in rows)
        first = [r["ttft_ms"] for r in rows if r["ttft_ms"] is not None]
        errors = sum(
            r.get("http") != 200 or r["state"] != "completed" or not r["answer"].strip() for r in rows
        )
        actual = dict(
            n=len(rows),
            with_text=len(first),
            ttft_ms=statistics.median(first) if first else None,
            duration_ms=statistics.median(r["duration_ms"] for r in rows),
            errors=errors,
            error_rate=errors / len(rows),
        )
        assert actual == read(path / "summary.json")
        print(
            f"load {level}  TTFT {round(actual['ttft_ms'], 3) if first else None} ms  "
            f"duration {actual['duration_ms']:.3f} ms  errors {errors}/{len(rows)}"
        )


if __name__ == "__main__":
    main()
