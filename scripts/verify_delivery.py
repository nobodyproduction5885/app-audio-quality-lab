"""Pure-standard-library delivery verifier. Hash consistency is not a signature."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys

ROOT = Path(__file__).resolve().parents[1]

def verify(root: Path = ROOT) -> dict:
    manifest = root / "DELIVERY-MANIFEST.json"
    if not manifest.is_file():
        raise ValueError("DELIVERY-MANIFEST.json is missing. Use an intact downloaded delivery.")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if data.get("schema") != "nw.audio-lab.delivery/v1" or not isinstance(data.get("files"), dict):
        raise ValueError("Unsupported delivery inventory.")
    checked = 0
    for name, expected in data["files"].items():
        part = PurePosixPath(name)
        if part.is_absolute() or ".." in part.parts or "\\" in name or ":" in name:
            raise ValueError("Unsafe inventory path.")
        path = root.joinpath(*part.parts)
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing or linked delivery member: {name}")
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Delivery member escaped its root.")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if path.stat().st_size != expected["bytes"] or digest.hexdigest() != expected["sha256"]:
            raise ValueError(f"Delivery member changed: {name}")
        checked += 1
    return {"status": "PASS", "members_verified": checked,
            "scope": "listed distribution files only; local venv/workspaces are not removed or certified",
            "authentication": "consistency-check-not-a-signature"}

if __name__ == "__main__":
    try:
        print(json.dumps(verify(), indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"FAIL | {exc}", file=sys.stderr)
        raise SystemExit(1)
