"""User-facing launcher; dependencies are installed only on explicit setup consent.
No elevation, PATH modification, telemetry, producer writes, or cleanup.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import platform
import runpy
import subprocess
import sys
import sysconfig
import venv

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
MARKER = VENV / ".audio-lab-environment.json"
WHEEL = ROOT / "dist" / "nobodyworld_audio_quality_lab-0.1.0-py3-none-any.whl"


def run(argv: list[str], *, capture=False) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=ROOT, check=True, text=True,
                          capture_output=capture, env={**os.environ, "PYTHONNOUSERSITE": "1"})


def main() -> int:
    parser = argparse.ArgumentParser(description="Audio Quality Lab local launcher")
    parser.add_argument("--source", action="store_true", help="Explicitly run this source tree, not the retained delivery wheel")
    parser.add_argument("--setup", action="store_true", help="Explicitly create/repair the app-owned dependency environment")
    parser.add_argument("--yes", action="store_true", help="Consent to setup without an interactive question")
    parser.add_argument("--verify-only", action="store_true", help="Verify delivery bytes without installing or launching")
    parser.add_argument("--use-current", action="store_true", help="Developer only: use current exact-version Python environment")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Optional app command after --, such as -- doctor")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
        raise RuntimeError("Python 3.13 64-bit is required. No environment changes were made.")
    if args.source and args.verify_only:
        raise RuntimeError("--source and --verify-only are mutually exclusive; source is not a sealed delivery.")
    if args.source:
        if not (ROOT / "src" / "audio_quality_lab" / "cli.py").is_file():
            raise RuntimeError("Source package is missing; no fallback to an older wheel is permitted.")
        print("Source mode: running this tree; historical delivery/wheel qualification does not apply.", flush=True)
    else:
        verifier = runpy.run_path(str(ROOT / "scripts" / "verify_delivery.py"))
        receipt = verifier["verify"](ROOT)
        print(f"Delivery integrity: PASS ({receipt['members_verified']} listed files)", flush=True)
        if args.verify_only:
            return 0
    spec = json.loads((ROOT / "runtime-versions.json").read_text(encoding="utf-8"))
    expected = spec["versions"] | (spec["windows_only"] if os.name == "nt" else {})
    exe = Path(sys.executable) if args.use_current else VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if args.use_current and args.setup:
        raise RuntimeError("--setup and --use-current are mutually exclusive; global installation is not supported.")
    if not args.use_current:
        if VENV.is_symlink():
            raise RuntimeError("The .venv directory must not be a link.")
        if VENV.exists() and not MARKER.is_file():
            raise RuntimeError("An unrecognized .venv already exists. It was not changed. Extract to a new directory.")
        if MARKER.exists() and json.loads(MARKER.read_text()).get("owner") != "app-audio-quality-lab":
            raise RuntimeError("Environment owner mismatch; refusing to modify it.")
        needs_setup = not exe.is_file()
        if needs_setup or args.setup:
            if args.source and (os.name != "nt" or platform.machine().upper() not in {"AMD64", "X86_64"}
                                or sys.implementation.name != "cpython" or sysconfig.get_config_var("Py_GIL_DISABLED")):
                raise RuntimeError("Source setup requires standard Windows CPython 3.13 AMD64; the artifact lock does not cover this platform. No environment changes were made.")
            print("Initial setup downloads pinned Python dependencies from PyPI into this folder's .venv.\n"
                  "No audio is uploaded. No system packages or environment settings are changed.", flush=True)
            if not args.yes:
                try:
                    consent = sys.stdin.isatty() and input("Proceed with dependency setup? [y/N] ").strip().lower() in {"y", "yes"}
                except EOFError:
                    consent = False
                if not consent:
                    print("Setup cancelled. Nothing was deleted.")
                    return 1
            VENV.mkdir(exist_ok=True)
            if not MARKER.exists():
                with MARKER.open("x", encoding="utf-8") as handle:
                    json.dump({"owner": "app-audio-quality-lab", "schema": 1}, handle)
            if not exe.is_file():
                venv.EnvBuilder(with_pip=True, clear=False, symlinks=False).create(VENV)
            run([str(exe), "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
                 "--index-url", "https://pypi.org/simple", "--only-binary=:all:",
                 *(["--require-hashes", "--no-cache-dir"] if args.source else []), "-r", str(ROOT / "requirements.lock")])
            if not args.source:
                run([str(exe), "-m", "pip", "--isolated", "install", "--no-index", "--no-deps", "--force-reinstall", str(WHEEL)])
            run([str(exe), "-m", "pip", "check"])
    probe = "import importlib.metadata as m,json;print(json.dumps({p:m.version(p) for p in " + repr(list(expected)) + "}))"
    observed = json.loads(run([str(exe), "-I", "-c", probe], capture=True).stdout)
    mismatch = {p: {"expected": v, "actual": observed.get(p)} for p, v in expected.items() if observed.get(p) != v}
    if mismatch:
        raise RuntimeError("Dependency versions differ: " + json.dumps(mismatch) + ". Rerun with --setup to explicitly repair this app's environment.")
    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        command = ["serve"]
    if args.use_current or args.source:
        # Explicit source route, never changes the caller's Python installation.
        code = "import sys;sys.path.insert(0," + repr(str(ROOT / "src")) + ");from audio_quality_lab.cli import main;main()"
        process = [str(exe), "-I", "-c", code, *command]
    else:
        process = [str(exe), "-I", "-m", "audio_quality_lab", *command]
    try:
        return subprocess.call(process, cwd=ROOT, env={**os.environ, "PYTHONNOUSERSITE": "1"})
    except KeyboardInterrupt:
        return 130

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"STARTUP STOPPED: {exc}\nThe source and workspace were preserved. See START-HERE.md.", file=sys.stderr)
        raise SystemExit(1)
