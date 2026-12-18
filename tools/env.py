"""Generate study credentials once without printing their values."""

import fcntl
import secrets
from pathlib import Path


def init(root=Path(".")):
    with (root / ".env.example").open() as template:
        fcntl.flock(template, fcntl.LOCK_EX)
        _write(root)


def _write(root):
    path = root / ".env"
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    lines = path.read_text().splitlines()
    indexes = {s.partition("=")[0]: i for i, s in enumerate(lines) if "=" in s}
    for line in (root / ".env.example").read_text().splitlines():
        if line.startswith("#") or "=" not in line:
            continue
        key, _, default = line.partition("=")
        if key.startswith("TOKEN_") or key.endswith("_PASSWORD") or key == "DOMAIN_API_KEY":
            default = secrets.token_hex(32)
        if key not in indexes:
            lines.append(f"{key}={default}")
        elif lines[indexes[key]] == key + "=" and default:
            lines[indexes[key]] += default
    if len({s.partition("=")[2] for s in lines if s.startswith("TOKEN_")}) < 4:
        raise ValueError("Each user must have a different token")
    temp = root / ".env.tmp"
    temp.touch(mode=0o600)
    temp.write_text("\n".join(lines) + "\n")
    temp.replace(path)


if __name__ == "__main__":
    init()
