# Start with a test recording

Use an isolated environment. The supplied hashes target ordinary CPython 3.13 on Windows x64. Install the locked runtime with `python -m pip install --require-hashes --only-binary=:all: -r requirements.lock`. Keep workspace and audio files outside the checkout.

Run `python launch.py --help` to inspect the launcher. On startup failure, record the first error and check architecture, package hashes and workspace permissions. Preserve the workspace and retry with a disposable copy. See [dependency notices](THIRD-PARTY-NOTICES.md) for the scope of the historical Windows checks.
