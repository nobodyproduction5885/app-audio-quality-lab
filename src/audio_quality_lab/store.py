"""Workspace-local authority. Originals, completed results and reviews are append-only."""
from __future__ import annotations
import contextlib
import json
import os
import re
import secrets
import sqlite3
import threading
import uuid
from pathlib import Path
from .contracts import validate_result
from .profiles import resolve
from .util import LabError, atomic_json, canonical, read_json, safe_name, sha256, utcnow
from .wav import inspect_wav

ID = re.compile(r"^[0-9a-f]{32}$")
ASSET_ID = re.compile(r"^[0-9a-f]{64}$")

class WorkspaceLease:
    """One OS-held writer lease; stale files do not mean active locks."""
    def __init__(self, root: Path):
        self.root, self.handle = root, None

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.handle = (self.root / "writer.lock").open("a+b")
        if self.handle.tell() == 0:
            self.handle.write(b"\0")
            self.handle.flush()
        self.handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise LabError("WORKSPACE_IN_USE: close the other lab process before opening this workspace.") from exc
        return self

    def __exit__(self, *args):
        if self.handle:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()

class Store:
    """Caller owns the workspace lease for mutations; child workers never write SQLite."""
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._import_lock = threading.Lock()
        self.blind_audio_lock = threading.Lock()
        self.db = self.root / "workspace.sqlite3"
        if self.db.exists():
            # Inspect an existing schema read-only before creating folders or tables.
            with contextlib.closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as probe:
                try:
                    row = probe.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
                except sqlite3.DatabaseError as exc:
                    raise LabError("Unrecognized workspace database; no migration performed.") from exc
                if not row or row[0] != "1":
                    raise LabError("Unsupported workspace schema; no migration performed.")
        for folder in ("assets", "runs", "incoming", "exports"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        self.db = self.root / "workspace.sqlite3"
        with self.connect() as c:
            c.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS assets (id TEXT PRIMARY KEY, name TEXT NOT NULL,
                created TEXT NOT NULL, facts TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, asset_id TEXT NOT NULL,
                profile_id TEXT NOT NULL, created TEXT NOT NULL, status TEXT NOT NULL,
                finished TEXT, error TEXT, result_hash TEXT);
            CREATE TABLE IF NOT EXISTS reviews (id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                created TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS drafts (run_id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS comparisons (id TEXT PRIMARY KEY, created TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS blind_sessions (id TEXT PRIMARY KEY, key_hash TEXT NOT NULL,
                created TEXT NOT NULL, a TEXT NOT NULL, b TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS blind_reviews (id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                created TEXT NOT NULL, body TEXT NOT NULL);
            """)
            row = c.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
            if row and row[0] != "1":
                raise LabError("Unsupported workspace schema; no migration performed.")
            c.execute("INSERT OR IGNORE INTO meta VALUES ('schema','1')")

    @contextlib.contextmanager
    def connect(self):
        conn = sqlite3.connect(self.db, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def asset_path(self, asset_id: str) -> Path:
        if not ASSET_ID.fullmatch(asset_id):
            raise LabError("Invalid asset identity.")
        return self.root / "assets" / f"{asset_id}.wav"

    def import_file(self, source: Path, name: str | None = None) -> dict:
        # The OS workspace lease fences processes; this lock also fences API threads.
        with self._import_lock:
            return self._import_file(source, name)

    def _import_file(self, source: Path, name: str | None = None) -> dict:
        if not source.is_file():
            raise LabError("The selected file does not exist.")
        # Inspect before copying; re-inspect and hash the owned snapshot after copying.
        original_facts = inspect_wav(source)
        byte_limit = original_facts["bytes"]
        before = sha256(source, max_bytes=byte_limit)
        staging = self.root / "incoming" / f"snapshot-{uuid.uuid4().hex}.wav"
        try:
            with source.open("rb") as src, staging.open("xb") as dest:
                remaining = byte_limit
                while remaining:
                    block = src.read(min(1024 * 1024, remaining))
                    if not block:
                        raise LabError("SOURCE_CHANGED: selected WAV was truncated while copying.")
                    dest.write(block)
                    remaining -= len(block)
                if src.read(1):
                    raise LabError("SOURCE_CHANGED: selected WAV grew while copying.")
                dest.flush()
                os.fsync(dest.fileno())
            digest = sha256(staging, max_bytes=byte_limit)
            facts = inspect_wav(staging)
            if before != digest or sha256(source, max_bytes=byte_limit) != before:
                raise LabError("SOURCE_CHANGED: file changed while importing; snapshot not adopted.")
            target = self.asset_path(digest)
            if target.exists():
                if sha256(target, max_bytes=byte_limit) != digest:
                    raise LabError("Stored asset integrity failure; refusing to replace retained bytes.")
            else:
                # The exclusive workspace lease prevents competing import publication.
                os.replace(staging, target)
                target.chmod(0o444)
            with self.connect() as c:
                c.execute("INSERT OR IGNORE INTO assets VALUES (?,?,?,?)",
                          (digest, safe_name(name or source.name), utcnow(), canonical(facts).decode()))
            return self.asset(digest)
        finally:
            if staging.exists():
                staging.unlink()

    def asset(self, asset_id: str) -> dict:
        self.asset_path(asset_id)
        with self.connect() as c:
            row = c.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        if not row:
            raise LabError("Asset not found.")
        return {"id": row["id"], "name": row["name"], "created_utc": row["created"], **json.loads(row["facts"])}

    def assets(self):
        with self.connect() as c:
            rows = c.execute("SELECT id FROM assets ORDER BY created DESC LIMIT 1000").fetchall()
        return [self.asset(r[0]) for r in rows]

    def new_job(self, asset_id: str, profile_id: str):
        self.asset(asset_id)
        resolve(profile_id)
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            count = c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running','cancelling')").fetchone()[0]
            if count >= 16:
                raise LabError("QUEUE_FULL: at most sixteen pending analyses are supported.")
            id = uuid.uuid4().hex
            self.run_dir(id).mkdir(exist_ok=False)
            c.execute("INSERT INTO jobs (id,asset_id,profile_id,created,status) VALUES (?,?,?,?,?)",
                      (id, asset_id, profile_id, utcnow(), "queued"))
        return self.job(id)

    def run_dir(self, id):
        if not ID.fullmatch(id):
            raise LabError("Invalid run identity.")
        return self.root / "runs" / id

    def job(self, id):
        self.run_dir(id)
        with self.connect() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (id,)).fetchone()
        if not row:
            raise LabError("Analysis not found.")
        result = dict(row)
        p = self.run_dir(id) / "progress.json"
        try:
            result["progress"] = read_json(p)
        except FileNotFoundError:
            result["progress"] = {"percent": 0, "stage": row["status"]}
        result["asset"] = self.asset(row["asset_id"])
        return result

    def jobs(self):
        with self.connect() as c:
            rows = c.execute("SELECT id FROM jobs ORDER BY created DESC LIMIT 200").fetchall()
        return [self.job(r[0]) for r in rows]

    def set_job(self, id, status, *, error=None, result_hash=None):
        self.run_dir(id)
        finished = utcnow() if status in {"completed", "failed", "cancelled", "interrupted"} else None
        with self.connect() as c:
            c.execute("UPDATE jobs SET status=?,error=?,finished=?,result_hash=? WHERE id=?",
                      (status, error, finished, result_hash, id))

    def recover_jobs(self):
        with self.connect() as c:
            c.execute("UPDATE jobs SET status='interrupted',finished=?,error=? WHERE status IN ('running','cancelling')",
                      (utcnow(), "Previous process ended before a committed completion; not automatically replayed."))

    def next_queued(self):
        with self.connect() as c:
            row = c.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
        return self.job(row[0]) if row else None

    def result(self, id):
        job = self.job(id)
        if job["status"] != "completed":
            raise LabError("This analysis has no committed completed result.")
        path = self.run_dir(id) / "result.json"
        if not path.is_file() or sha256(path) != job["result_hash"]:
            raise LabError("RESULT_INTEGRITY: completed result bytes no longer match the receipt.")
        value = read_json(path)
        validate_result(value)
        if (value["asset"]["sha256"] != job["asset_id"] or
                value.get("run_id") != id or value["profile"].get("id") != job["profile_id"]):
            raise LabError("Result identity does not match its job.")
        return value

    def reviews(self, run_id):
        self.job(run_id)
        with self.connect() as c:
            rows = c.execute("SELECT body FROM reviews WHERE run_id=? ORDER BY created,rowid", (run_id,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def add_review(self, run_id, body):
        result = self.result(run_id)
        duration = result["asset"]["duration_seconds"]
        start, end = body.get("start_seconds"), body.get("end_seconds")
        if (start is None) != (end is None) or (start is not None and not 0 <= start < end <= duration):
            raise LabError("Review interval must satisfy 0 ≤ start < end ≤ duration, or be omitted.")
        supersedes = body.get("supersedes")
        if supersedes and not any(r["id"] == supersedes for r in self.reviews(run_id)):
            raise LabError("The superseded review must belong to this exact analysis.")
        record = {"schema": "nw.audio-lab.review/v1", "id": uuid.uuid4().hex,
                  "run_id": run_id, "asset_sha256": result["asset"]["sha256"],
                  "profile_sha256": result["profile"]["sha256"], "created_utc": utcnow(), **body}
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            prior = c.execute("SELECT body FROM drafts WHERE run_id=?", (run_id,)).fetchone()
            revision = json.loads(prior[0]).get("revision", 0) if prior else 0
            expected = body.get("draft_revision")
            if expected is not None and (type(expected) is not int or expected != revision):
                raise LabError("DRAFT_REVISION_CONFLICT: a newer draft exists. No review was appended and no draft was cleared.")
            c.execute("INSERT INTO reviews VALUES (?,?,?,?)", (record["id"], run_id, record["created_utc"], canonical(record).decode()))
            # Older callers may append a review but cannot erase an unobserved draft.
            if expected is not None:
                empty = canonical({"notes": "", "verdict": "", "revision": revision + 1}).decode()
                c.execute("INSERT INTO drafts VALUES (?,?) ON CONFLICT(run_id) DO UPDATE SET body=excluded.body", (run_id, empty))
        return record

    def draft(self, run_id, body=None):
        self.job(run_id)
        with self.connect() as c:
            if body is not None:
                c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT body FROM drafts WHERE run_id=?", (run_id,)).fetchone()
            current = json.loads(row[0]) if row else {"notes": "", "verdict": "", "revision": 0}
            if body is not None:
                if body.get("base_revision", 0) != current["revision"]:
                    raise LabError("DRAFT_REVISION_CONFLICT: another edit or review advanced this draft. Your text was not overwritten; retain it before reloading.")
                current = {"notes": body["notes"], "verdict": body["verdict"], "revision": current["revision"] + 1}
                c.execute("INSERT INTO drafts VALUES (?,?) ON CONFLICT(run_id) DO UPDATE SET body=excluded.body", (run_id, canonical(current).decode()))
        return current

    def create_blind(self, left, right):
        if left == right:
            raise LabError("Choose two distinct completed analyses.")
        l, r = self.result(left), self.result(right)
        if l["asset"]["sha256"] == r["asset"]["sha256"]:
            raise LabError("Blind review requires two different audio byte identities.")
        from hashlib import sha256 as digest
        id, key = uuid.uuid4().hex, secrets.token_urlsafe(32)
        a, b = (left, right) if secrets.randbits(1) else (right, left)
        with self.connect() as c:
            c.execute("INSERT INTO blind_sessions VALUES (?,?,?,?,?)", (id, digest(key.encode()).hexdigest(), utcnow(), a, b))
        return {"id": id, "key": key}

    def blind(self, id, key):
        from hashlib import sha256 as digest
        if not ID.fullmatch(id):
            raise LabError("Blind session not found.")
        with self.connect() as c:
            row = c.execute("SELECT * FROM blind_sessions WHERE id=?", (id,)).fetchone()
        if not row or not secrets.compare_digest(row["key_hash"], digest(key.encode()).hexdigest()):
            raise LabError("Blind session access denied.")
        return dict(row)

    def blind_review(self, id, key, body):
        session = self.blind(id, key)
        # Private binding stays in SQLite; the public response never includes run IDs or asset hashes.
        record = {"schema": "nw.audio-lab.blind-review/v1", "id": uuid.uuid4().hex,
                  "session_id": id, "created_utc": utcnow(), "analysis_exposed": False,
                  "assignment_hidden": True, **body}
        with self.connect() as c:
            c.execute("INSERT INTO blind_reviews VALUES (?,?,?,?)", (record["id"], session["id"], record["created_utc"], canonical(record).decode()))
        return record
