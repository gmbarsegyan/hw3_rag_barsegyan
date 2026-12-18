"""Orchestrate independent Docker projects. The app never gets the Docker socket."""

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import time


def main(mode, preset, level):
    if (
        mode not in ("dev", "eval", "test", "load")
        or preset not in ("baseline", "candidate")
        or level not in ("1", "4", "8")
    ):
        raise ValueError("bad arguments")
    offline = mode == "test"
    name = "nimbusdesk-contract" if offline else "nimbusdesk-experiment"
    directory = Path("results") / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"-{mode}-{preset}-{level}"
    )
    directory.mkdir()
    env = dict(
        os.environ,
        CONFIG=preset,
        ISOLATED="1",
        DB_NAME="nimbus_experiment",
        DOMAIN_URL="http://proxy:8082",
        AGENT_PORT="18083" if offline else "18084",
    )
    if offline:
        env.update(
            LLM_BASE_URL="http://fake:8080/v1",
            EMBEDDING_BASE_URL="http://fake:8080/v1",
            LLM_MODEL="fake",
            EMBEDDING_MODEL="fake",
            LLM_API_KEY="",
            EMBEDDING_API_KEY="",
        )
    dc = ["docker", "compose", "-p", name, "-f", "compose.yaml", "-f", "compose.experiment.yaml"]
    if offline:
        dc += ["--profile", "offline"]

    def run(*args):
        subprocess.run(dc + list(args), env=env, check=True)

    job = ["exec", "-T", "job"]
    print(directory, flush=True)
    run("build", "init")
    try:
        run("up", "--wait", "-d", "--wait-timeout", "120")
        run(*job, "python", "-m", "nimbus.seed")
        cmd = (
            ["env", f"RESULTS_DIR={directory}", "pytest", "-v", "-p", "no:cacheprovider"]
            if offline
            else ["python", "-m", "nimbus.evaluate", mode, str(directory), level]
        )
        with subprocess.Popen(dc + job + cmd, env=env) as proc:
            signal = directory / "restart"
            while proc.poll() is None:
                if signal.exists():
                    run("restart", "agent")
                    run("up", "--wait", "--no-deps", "-d", "agent")
                    signal.unlink()
                time.sleep(0.2)
            if proc.returncode:
                raise SystemExit(proc.returncode)
    finally:
        run("down", "--remove-orphans")


if __name__ == "__main__":
    main(*sys.argv[1:])
