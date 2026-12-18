import os
import hashlib
import json
from pathlib import Path
from hydra import compose, initialize_config_dir
from functools import lru_cache
from omegaconf import OmegaConf


def dump(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else dump(value).encode()).hexdigest()


def config(name):
    if name not in ("baseline", "candidate"):
        raise ValueError("Invalid preset")
    with initialize_config_dir(config_dir=str(Path("conf").resolve()), version_base="1.3"):
        cfg = compose(config_name="config", overrides=[f"preset={name}"])
    cfg.model.chat = os.getenv("LLM_MODEL") or cfg.model.chat
    cfg.model.embedding = os.getenv("EMBEDDING_MODEL") or cfg.model.embedding
    if os.getenv("ISOLATED") == "1" and cfg.model.chat == "fake":
        cfg.runtime.deadline = 3
    return cfg


preset = os.getenv("CONFIG", "baseline")
cfg = config(preset)
isolated = os.getenv("ISOLATED") == "1"


@lru_cache
def manifest():
    files = {}
    for pattern in (
        "nimbus/**/*.py",
        "nimbus/**/*.sql",
        "prompts/*",
        "conf/**/*.yaml",
        "data/*",
        "uv.lock",
        "pyproject.toml",
        "Dockerfile",
        "compose*.yaml",
        "tools/*.sh",
        "tools/*.py",
        "tests/*.py",
        "Makefile",
    ):
        for p in sorted(Path(".").glob(pattern)):
            if p.is_file():
                files[str(p)] = digest(p.read_bytes())
    settings = OmegaConf.to_container(cfg, resolve=True)
    return dict(
        preset=preset,
        settings=settings,
        files=files,
        version=digest([settings, files]),
        base_commit=os.getenv("GIT_SHA", "unknown"),
    )


def scrub(value, *extra):
    secrets = [
        v
        for k, v in os.environ.items()
        if k.startswith("TOKEN_") or k.endswith(("_PASSWORD", "_API_KEY"))
    ]
    for secret in (*secrets, *extra):
        if secret and len(secret) > 5:
            value = value.replace(secret, "[REDACTED]")
    return value
