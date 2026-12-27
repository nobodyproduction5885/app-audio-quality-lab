"""Loopback-only authenticated local application. Never serves arbitrary file paths."""
from __future__ import annotations
import contextlib
import json
import math
import re
import secrets
import tempfile
import uuid
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from . import __version__
from .comparison import compare
from .contracts import AnalyzeRequest, BlindReview, CompareRequest, DraftRequest, ReviewRequest
from .fixtures import generate
from .jobs import JobRunner
from .profiles import profiles
from .reports import export_bundle
from .store import Store, WorkspaceLease
from .util import LabError, sha256
from .wav import MAX_BYTES

STATIC = Path(__file__).parent / "static"

def create_app(workspace: Path, token: str, host_port: str):
    if not token or len(token) < 24:
        raise ValueError("A high-entropy session credential is required.")
    @contextlib.asynccontextmanager
    async def lifespan(app):
        lease = WorkspaceLease(workspace)
        lease.__enter__()
        runner = None
        try:
            app.state.store = Store(workspace)
            runner = JobRunner(app.state.store)
            app.state.runner = runner
            runner.start()
            yield
        finally:
            if runner:
                runner.close()
            lease.__exit__(None, None, None)

    app = FastAPI(title="Audio Quality Lab", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.headers.get("host") != host_port:
            return JSONResponse({"detail": "Host not allowed."}, status_code=403)
        origin = request.headers.get("origin")
        if origin and origin != f"http://{host_port}":
            return JSONResponse({"detail": "Cross-origin requests are not accepted."}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Cross-site requests are not accepted."}, status_code=403)
        route = request.scope["path"]
        blind = route.startswith("/api/blind/")
        if route.startswith("/api/") and not blind:
            supplied = request.headers.get("x-lab-session", "")
            if route.startswith("/api/audio/"):
                supplied = request.query_params.get("access", supplied)
            if not secrets.compare_digest(supplied, token):
                return JSONResponse({"detail": "Session locked. Open the launcher's session link."}, status_code=403)
        json_route = route in {"/api/jobs", "/api/comparisons", "/api/blind"} or bool(
            re.fullmatch(r"/api/(?:runs/[0-9a-f]{32}/(?:draft|reviews)|blind/[0-9a-f]{32}/reviews)", route))
        if request.method in ("POST", "PUT") and json_route:
            if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                return JSONResponse({"detail": "This endpoint requires application/json."}, status_code=415)
            length = request.headers.get("content-length", "")
            if not length.isdecimal() or not 0 < int(length) <= 65536:
                return JSONResponse({"detail": "JSON requests require a known length of at most 64 KiB."}, status_code=413)
            def unique_pairs(items):
                value = {}
                for name, item in items:
                    if name in value:
                        raise ValueError("Duplicate JSON key")
                    value[name] = item
                return value
            try:
                body = bytearray()
                async for block in request.stream():
                    if len(body) + len(block) > 65536:
                        return JSONResponse({"detail": "JSON exceeds 64 KiB."}, status_code=413)
                    body.extend(block)
                if len(body) != int(length):
                    raise ValueError("JSON length mismatch")
                def finite_float(text):
                    value = float(text)
                    if not math.isfinite(value):
                        raise ValueError("Nonfinite JSON")
                    return value
                json.loads(body, object_pairs_hook=unique_pairs, parse_float=finite_float,
                           parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
                # Starlette's cached request forwards this already bounded body downstream.
                request._body = bytes(body)
            except (ValueError, UnicodeError, RecursionError):
                return JSONResponse({"detail": "Malformed, duplicate-key or non-finite JSON request."}, status_code=400)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "microphone=(), camera=(), geolocation=()"
        response.headers["Content-Security-Policy"] = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; font-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        return response

    @app.exception_handler(LabError)
    async def domain_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(OSError)
    async def io_error(request, exc):
        return JSONResponse({"detail": "Local storage operation failed. Check free space and permissions; retained evidence was not deleted."}, status_code=500)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/blind/{session_id}")
    def blind_page(session_id: str):
        return FileResponse(STATIC / "blind.html")

    @app.get("/health")
    def health():
        return {"status": "ready", "version": __version__}

    @app.get("/api/about")
    def about(request: Request):
        return {"version": __version__, "workspace": str(request.app.state.store.root),
                "limits": {"max_bytes": MAX_BYTES, "max_seconds": 600, "pending_analyses": 16},
                "release_status": "engineering-preview; Windows-native acceptance not established",
                "network": "no runtime uploads, telemetry, model downloads or external calls"}

    @app.get("/api/profiles")
    def profile_list():
        return profiles()

    @app.get("/api/assets")
    def asset_list(request: Request):
        return request.app.state.store.assets()

    @app.post("/api/assets", status_code=201)
    async def import_asset(request: Request, name: str = "audio.wav"):
        length = request.headers.get("content-length")
        if length and (not length.isdecimal() or int(length) > MAX_BYTES):
            raise LabError("Upload exceeds 512 MiB or has an invalid length.")
        store = request.app.state.store
        path = store.root / "incoming" / f"upload-{uuid.uuid4().hex}.wav"
        total = 0
        try:
            with path.open("xb") as out:
                async for block in request.stream():
                    total += len(block)
                    if total > MAX_BYTES:
                        raise LabError("Upload exceeds 512 MiB.")
                    out.write(block)
            from starlette.concurrency import run_in_threadpool
            return await run_in_threadpool(store.import_file, path, name)
        finally:
            if path.exists():
                path.unlink()

    @app.post("/api/fixtures", status_code=201)
    def fixtures(request: Request):
        store = request.app.state.store
        records = []
        with tempfile.TemporaryDirectory(prefix="fixture-", dir=store.root / "incoming") as temp:
            for item in generate(Path(temp)):
                asset = store.import_file(item["path"], item["name"])
                records.append({"asset": asset, "profile_id": item["profile_id"], "description": item["description"]})
        return {"synthetic_only": True, "records": records}

    @app.get("/api/jobs")
    def list_jobs(request: Request):
        return request.app.state.store.jobs()

    @app.post("/api/jobs", status_code=201)
    def new_job(body: AnalyzeRequest, request: Request):
        return request.app.state.store.new_job(body.asset_id, body.profile_id)

    @app.get("/api/jobs/{id}")
    def job(id: str, request: Request):
        return request.app.state.store.job(id)

    @app.post("/api/jobs/{id}/cancel")
    def cancel(id: str, request: Request):
        return request.app.state.runner.cancel(id)

    @app.get("/api/runs/{id}")
    def result(id: str, request: Request):
        return request.app.state.store.result(id)

    @app.get("/api/audio/{asset_id}")
    def audio(asset_id: str, request: Request):
        store = request.app.state.store
        store.asset(asset_id)
        path = store.asset_path(asset_id)
        if sha256(path) != asset_id:
            raise LabError("AUDIO_INTEGRITY: stored audio has changed; playback refused.")
        return FileResponse(path, media_type="audio/wav")

    @app.get("/api/runs/{id}/reviews")
    def reviews(id: str, request: Request):
        return request.app.state.store.reviews(id)

    @app.post("/api/runs/{id}/reviews", status_code=201)
    def save_review(id: str, body: ReviewRequest, request: Request):
        return request.app.state.store.add_review(id, body.model_dump())

    @app.get("/api/runs/{id}/draft")
    def read_draft(id: str, request: Request):
        return request.app.state.store.draft(id)

    @app.put("/api/runs/{id}/draft")
    def save_draft(id: str, body: DraftRequest, request: Request):
        return request.app.state.store.draft(id, body.model_dump())

    @app.post("/api/runs/{id}/export")
    def export(id: str, request: Request, audio: bool = False, notes: bool = False):
        store = request.app.state.store
        path = store.root / "exports" / f"audio-lab-{id[:8]}-{uuid.uuid4().hex[:10]}.zip"
        export_bundle(store, id, path, include_audio=audio, include_notes=notes)
        return FileResponse(path, media_type="application/zip", filename=path.name)

    @app.post("/api/comparisons", status_code=201)
    def comparison(body: CompareRequest, request: Request):
        return compare(request.app.state.store, body.left, body.right, body.relationship)

    @app.post("/api/blind", status_code=201)
    def new_blind(body: CompareRequest, request: Request):
        return request.app.state.store.create_blind(body.left, body.right)

    @app.get("/api/blind/{id}")
    def blind_info(id: str, request: Request):
        store = request.app.state.store
        session = store.blind(id, request.headers.get("x-blind-key", ""))
        rms = [store.result(session[k])["metrics"]["rms"] for k in ("a", "b")]
        target = min(rms)
        gains = [target/x if x > 0 and target > 0 else 1 for x in rms]
        return {"id": id, "arms": ["A", "B"], "gains": gains,
                "mapping_exposed": False, "audio_treatment": "metadata-stripped; original sample bytes preserved", "matching": "RMS attenuation only, not perceptual loudness matching"}

    @app.get("/api/blind/{id}/audio/{arm}")
    def blind_audio(id: str, arm: str, request: Request, access: str = ""):
        if arm not in ("A", "B"):
            raise LabError("Unknown listening arm.")
        store = request.app.state.store
        session = store.blind(id, access)
        from .blind_audio import prepare_blind_audio
        path = prepare_blind_audio(store, session[arm.lower()])
        return FileResponse(path, media_type="audio/wav", headers={"Content-Disposition": "inline"})

    @app.get("/api/blind/{id}/reviews")
    def blind_reviews(id: str, request: Request):
        store = request.app.state.store
        store.blind(id, request.headers.get("x-blind-key", ""))
        with store.connect() as c:
            rows = c.execute("SELECT body FROM blind_reviews WHERE session_id=? ORDER BY created,rowid", (id,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    @app.post("/api/blind/{id}/reviews", status_code=201)
    def blind_review(id: str, body: BlindReview, request: Request):
        return request.app.state.store.blind_review(id, request.headers.get("x-blind-key", ""), body.model_dump())

    @app.api_route("/static/{name}", methods=["GET", "HEAD"])
    def static_asset(name: str):
        # Do not resolve attacker-supplied filesystem paths (including Windows UNC).
        assets = {key: STATIC / key for key in ("app.js", "charts.js", "blind.js", "style.css", "icon.svg")}
        if name not in assets:
            return JSONResponse({"detail": "Static asset not found."}, status_code=404)
        return FileResponse(assets[name])
    return app
