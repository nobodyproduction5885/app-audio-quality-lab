"""Small application-owned persistence and identity utilities."""
from __future__ import annotations
import errno
import hashlib
import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

class LabError(ValueError):
    """An expected, safe-to-display domain refusal."""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sha256(path: Path, *, max_bytes: int | None = None) -> str:
    """Hash a file; an explicit bound reads at most that many bytes plus one probe."""
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 0):
        raise LabError("FILE_SIZE_LIMIT: expected a nonnegative integer byte bound.")
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while True:
            count = 1024 * 1024 if max_bytes is None else min(1024 * 1024, max_bytes - total + 1)
            block = stream.read(count)
            if not block:
                break
            total += len(block)
            if max_bytes is not None and total > max_bytes:
                raise LabError("FILE_SIZE_LIMIT: file exceeded its inspection bound while reading.")
            digest.update(block)
    return digest.hexdigest()


def canonical(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def object_hash(data: Any) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()


def atomic_json(path: Path, data: Any) -> None:
    """Replace one application-owned JSON atomically; never use for original WAVs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(canonical(data))
            stream.flush()
            os.fsync(stream.fileno())
        # Ordinary Windows readers can briefly deny deletion/replacement of the
        # previous snapshot. Keep replacement atomic and bound waiting to 0.4s;
        # permanent denial and all unrelated failures still propagate.
        delays = iter((0.01, 0.02, 0.04, 0.08, 0.10, 0.15))
        while True:
            try:
                os.replace(name, path)
                break
            except OSError as exc:
                if os.name != "nt" or getattr(exc, "winerror", None) not in {5, 32}:
                    raise
                delay = next(delays, None)
                if delay is None:
                    raise
                time.sleep(delay)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path: Path, limit: int = 32 * 1024 * 1024) -> Any:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise LabError("Duplicate JSON key.")
            result[key] = value
        return result
    def invalid(value):
        raise LabError("Non-finite JSON number is not supported.")
    def finite_float(text):
        value = float(text)
        if not math.isfinite(value):
            raise LabError("Non-finite JSON number is not supported.")
        return value
    try:
        # A Windows snapshot replacement can briefly deny stat/open/read. Retry
        # only that I/O, with every handle closed and at most 0.4s of waiting.
        # Missing files, persistent denial and invalid JSON remain failures.
        delays = iter((0.01, 0.02, 0.04, 0.08, 0.10, 0.15))
        while True:
            try:
                if path.stat().st_size > limit:
                    raise LabError("JSON exceeds the supported size bound.")
                with path.open("rb") as stream:
                    content = stream.read(limit + 1)
                break
            except OSError as exc:
                winerror = getattr(exc, "winerror", None)
                # CPython's CRT-backed open can lose the native sharing code
                # and expose only PermissionError(EACCES, winerror=None).
                crt_denial = (winerror is None and isinstance(exc, PermissionError)
                              and exc.errno == errno.EACCES)
                if os.name != "nt" or not (winerror in {5, 32} or crt_denial):
                    raise
                delay = next(delays, None)
                if delay is None:
                    raise
                time.sleep(delay)
        if len(content) > limit:
            raise LabError("JSON exceeds the supported size bound.")
        return json.loads(content.decode("utf-8"), object_pairs_hook=pairs,
                          parse_constant=invalid, parse_float=finite_float)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise LabError("Malformed or excessively nested JSON.") from exc


def default_workspace() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
    return root / "Nobodyworld" / "AudioQualityLab" / "workspace"


def safe_name(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = "".join(c for c in name if c >= " " and c != "\x7f")[:180]
    return name or "audio.wav"


def source_fingerprint() -> str:
    """Identify every shipped Python/JS/CSS/HTML/SVG byte, excluding caches."""
    root = Path(__file__).resolve().parent
    files = sorted(x for x in root.rglob("*") if x.is_file() and
                   x.suffix in {".py", ".js", ".css", ".html", ".svg"})
    return object_hash({x.relative_to(root).as_posix(): sha256(x) for x in files})
