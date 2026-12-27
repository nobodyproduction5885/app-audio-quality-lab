"""Stable local command surfaces. No producer source or originals are modified."""
from __future__ import annotations
import json
import multiprocessing
import os
import secrets
import socket
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
import click
from . import __version__
from .analysis import analyze
from .contracts import validate_result
from .fixtures import generate
from .profiles import profiles as all_profiles
from .reports import export_bundle, verify_bundle
from .store import Store, WorkspaceLease
from .util import LabError, atomic_json, default_workspace, read_json, sha256

@click.group()
@click.version_option(__version__)
def main():
    """Audio Quality Lab: local evidence, not an artistic approval engine."""

@main.command()
def profiles():
    """List explicit available analysis profiles."""
    click.echo(json.dumps(all_profiles(), indent=2))

@main.command()
@click.argument("audio", type=click.Path(path_type=Path, exists=True, dir_okay=False))
@click.option("--profile", default="unknown.v1", show_default=True)
@click.option("--out", type=click.Path(path_type=Path), required=True, help="New evidence directory; never replaced.")
def inspect(audio, profile, out):
    """Analyze one WAV and produce a self-verifying, no-audio report."""
    if out.exists():
        raise click.ClickException("Output already exists. Choose a new directory.")
    try:
        out.mkdir(parents=True, exist_ok=False)
        with WorkspaceLease(out / "workspace"):
            store = Store(out / "workspace")
            asset = store.import_file(audio)
            job = store.new_job(asset["id"], profile)
            store.set_job(job["id"], "running")
            try:
                result = analyze(store.asset_path(asset["id"]), profile)
                result["run_id"] = job["id"]
                target = store.run_dir(job["id"]) / "result.json"
                atomic_json(target, result)
                store.set_job(job["id"], "completed", result_hash=sha256(target))
                atomic_json(out / "result.json", result)
                export_bundle(store, job["id"], out / "report.zip")
            except Exception:
                store.set_job(job["id"], "failed", error="Inspection failed; partial evidence retained.")
                raise
        click.echo(json.dumps({"execution": "completed", "technical": result["technical_eligibility"],
                               "diagnostics": result["diagnostic_disposition"], "findings": len(result["findings"]),
                               "output": str(out.resolve())}))
    except (LabError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc

@main.command()
@click.argument("manifest", type=click.Path(path_type=Path, exists=True, dir_okay=False))
@click.option("--out", required=True, type=click.Path(path_type=Path))
@click.pass_context
def batch(ctx, manifest, out):
    """Analyze explicit file/profile pairs from a bounded JSON manifest."""
    data = read_json(manifest, 1024*1024)
    if not isinstance(data, dict) or set(data) != {"schema", "items"} or data["schema"] != "nw.audio-lab.batch/v1":
        raise click.ClickException("Unsupported batch manifest.")
    if not isinstance(data["items"], list) or not 1 <= len(data["items"]) <= 50:
        raise click.ClickException("A batch must contain 1–50 explicit items.")
    if out.exists():
        raise click.ClickException("Output exists; refusing to replace evidence.")
    from .profiles import resolve
    inputs = []
    for item in data["items"]:
        if not isinstance(item, dict) or set(item) != {"path", "profile_id"}:
            raise click.ClickException("Each item requires only path and profile_id.")
        path = Path(item["path"])
        if not path.is_absolute():
            path = manifest.resolve().parent / path
        if not path.is_file():
            raise click.ClickException("A declared batch input is missing; nothing was analyzed.")
        resolve(item["profile_id"])
        inputs.append((path, item["profile_id"]))
    out.mkdir(parents=True)
    receipts = []
    for i, (path, profile_id) in enumerate(inputs, 1):
        try:
            ctx.invoke(inspect, audio=path, profile=profile_id, out=out/f"item-{i:03d}")
            receipts.append({"index": i, "execution": "completed"})
        except click.ClickException as exc:
            receipts.append({"index": i, "execution": "failed", "error": exc.message})
    atomic_json(out/"batch-receipt.json", {"schema": "nw.audio-lab.batch-receipt/v1", "items": receipts})
    if any(x["execution"] != "completed" for x in receipts):
        raise click.ClickException("Some analyses failed; inspect the retained batch receipt.")

@main.command()
@click.argument("bundle", type=click.Path(path_type=Path, exists=True, dir_okay=False))
def verify(bundle):
    """Verify evidence ZIP inventory, paths, sizes and SHA-256 without extraction."""
    try:
        click.echo(json.dumps(verify_bundle(bundle), indent=2))
    except LabError as exc:
        raise click.ClickException(str(exc)) from exc

@main.command()
@click.argument("result", type=click.Path(path_type=Path, exists=True, dir_okay=False))
def check(result):
    """Exit 0=no advisories, 2=ineligible, 3=review, 4=incomplete. Never artistic GO."""
    try:
        data = read_json(result)
        validate_result(data)
    except (LabError, OSError):
        click.echo("INCOMPLETE")
        raise click.exceptions.Exit(4)
    if any(item["status"] == "insufficient-input" for item in data["checks"]):
        click.echo("INCOMPLETE: an applicable diagnostic lacks sufficient input; no artistic approval")
        raise click.exceptions.Exit(4)
    disposition = data.get("diagnostic_disposition")
    code = {"no-advisory-findings": 0, "ineligible": 2, "review-required": 3}.get(disposition, 4)
    click.echo(f"{disposition}; artistic acceptance is independent; delivery compliance not assessed")
    raise click.exceptions.Exit(code)

@main.command("make-fixtures")
@click.option("--out", required=True, type=click.Path(path_type=Path))
def make_fixtures(out):
    """Generate original synthetic test controls, never real acceptance audio."""
    if out.exists():
        raise click.ClickException("Output exists; choose a new directory.")
    records = generate(out)
    manifest = {"schema": "nw.audio-lab.batch/v1", "items": [{"path": x["name"], "profile_id": x["profile_id"]} for x in records]}
    atomic_json(out / "batch.json", manifest)
    click.echo(f"Created {len(records)} synthetic fixtures. Speech timing fixture is NOT a voice.")

@main.command()
def doctor():
    """Report local prerequisites without recording, downloading or mutating."""
    import importlib.metadata
    import platform
    names = ["numpy", "scipy", "soundfile", "fastapi", "uvicorn", "pydantic", "click"]
    click.echo(json.dumps({"version": __version__, "python": platform.python_version(),
                           "platform": platform.system(), "dependencies": {p: importlib.metadata.version(p) for p in names},
                           "native_acceptance": "not-established-by-doctor", "network_required_at_runtime": False}, indent=2))

@main.command()
@click.option("--workspace", type=click.Path(path_type=Path), default=None)
@click.option("--port", type=click.IntRange(0, 65535), default=0, help="0 allocates an available loopback port.")
@click.option("--no-browser", is_flag=True)
def serve(workspace, port, no_browser):
    """Run the private local UI; Ctrl+C stops only this server and its analysis child."""
    import uvicorn
    from .server import create_app
    workspace = workspace or default_workspace()
    token = secrets.token_urlsafe(32)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
        host_port = f"127.0.0.1:{sock.getsockname()[1]}"
        url = f"http://{host_port}/#session={token}"
        app = create_app(workspace, token, host_port)
        config = uvicorn.Config(app, host="127.0.0.1", port=sock.getsockname()[1],
                                access_log=False, log_level="warning", timeout_graceful_shutdown=10)
        server = uvicorn.Server(config)
        click.echo(f"Audio Quality Lab {__version__}\nLocal workspace: {workspace}\nSession link (keep private):\n{url}\nCtrl+C stops this application. No audio leaves this machine.")
        if not no_browser:
            def open_when_ready():
                for _ in range(100):
                    if server.started:
                        webbrowser.open(url)
                        return
                    time.sleep(0.1)
            threading.Thread(target=open_when_ready, daemon=True).start()
        server.run(sockets=[sock])
        if not server.started:
            raise click.ClickException("Application startup failed; no server was started. See the startup error above.")
    finally:
        sock.close()

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
