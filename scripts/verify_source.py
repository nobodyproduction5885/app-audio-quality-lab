"""Read-only source consistency check; does not certify a Git ref or installed app."""
from __future__ import annotations
import ast
import json
from pathlib import Path
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def normalized_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_hash_lock(path: Path, *, runtime_path: Path | None = None) -> dict[str, str]:
    """Read the bounded, exact-pin/hash subset emitted for this Windows lock.

    Only the developer lock may include the explicit runtime lock. Other pip
    options, editable/URL requirements, unchecked includes and duplicate names
    are refused rather than silently ignored by this consistency check.
    """
    pins = {}
    pending = ""
    included = False
    for raw in path.read_text('utf-8').splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        pending += (" " if pending else "") + line.removesuffix('\\').rstrip()
        if line.endswith('\\'):
            continue
        line, pending = pending, ""
        if line == '-r requirements.lock' and runtime_path is not None and not included:
            incoming = read_hash_lock(runtime_path)
            included = True
        else:
            match = re.fullmatch(
                r'([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)'
                r'(?:\s*;\s*platform_system\s*==\s*(?:"Windows"|\'Windows\'))?'
                r'(?:\s+--hash=sha256:[0-9a-fA-F]{64})+', line)
            if match is None:
                raise ValueError(f'Unsupported or unhashed requirement in {path.name}: {line}')
            incoming = {normalized_name(match[1]): match[2]}
        if pins.keys() & incoming.keys():
            raise ValueError(f'Duplicate dependency in {path.name}.')
        pins.update(incoming)
    if pending:
        raise ValueError(f'Unfinished requirement continuation in {path.name}.')
    if not pins or (runtime_path is not None and not included):
        raise ValueError(f'Incomplete dependency lock: {path.name}.')
    return pins


def verify_dependency_contract(root: Path) -> dict:
    metadata = tomllib.loads((root / 'pyproject.toml').read_text('utf-8'))
    project = metadata['project']
    spec = json.loads((root / 'runtime-versions.json').read_text('utf-8'))
    if spec['python_minor'] != '3.13' or project['requires-python'] != '>=3.13,<3.14':
        raise ValueError('Launcher/project Python requirements differ.')
    expected = {normalized_name(name): version for name, version in
                (spec['versions'] | spec['windows_only']).items()}
    runtime_path = root / 'requirements.lock'
    pins = read_hash_lock(runtime_path)
    developer = read_hash_lock(root / 'requirements-dev.txt', runtime_path=runtime_path)
    builder = read_hash_lock(root / 'requirements-build.txt')
    if pins != expected:
        raise ValueError('Launcher/runtime lock identities differ.')
    for requirements, available, description in (
            (project['dependencies'], pins, 'Project/runtime'),
            (metadata['build-system']['requires'], developer, 'Build/developer'),
            (metadata['build-system']['requires'], builder, 'Build/standalone')):
        for dependency in requirements:
            match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)', dependency)
            if match is None or available.get(normalized_name(match[1])) != match[2]:
                raise ValueError(f'{description} dependency versions differ.')
    if len(builder) != len(metadata['build-system']['requires']):
        raise ValueError('Build/standalone dependency count differs from declared backend.')
    return {'dependency_pins': len(pins), 'developer_dependency_pins': len(developer),
            'build_dependency_pins': len(builder),
            'artifact_hashes_required': True, 'lock_target': 'Windows CPython 3.13 AMD64'}


def verify(root: Path = ROOT) -> dict:
    sys.path.insert(0, str(root / 'src'))
    from audio_quality_lab import __version__
    from audio_quality_lab.profiles import profiles, resolve
    from audio_quality_lab.util import source_fingerprint
    project = tomllib.loads((root / 'pyproject.toml').read_text('utf-8'))['project']
    if f'v{__version__} · engineering preview' not in (root/'src/audio_quality_lab/static/index.html').read_text('utf-8'):
        raise ValueError('UI and source versions differ.')
    if project['version'] != __version__:
        raise ValueError('Package and source versions differ.')
    dependencies = verify_dependency_contract(root)
    catalog = json.loads((root / 'profiles/catalog.json').read_text('utf-8'))
    if catalog != [resolve(item['id']) for item in profiles()]:
        raise ValueError('Exported profile catalog differs from the source.')
    files = sorted((root/'src').rglob('*.py')) + sorted((root/'tests').rglob('*.py')) + sorted((root/'scripts').glob('*.py')) + [root/'launch.py']
    for path in files:
        ast.parse(path.read_text('utf-8'), filename=path.relative_to(root).as_posix())
    return {'status': 'PASS', 'version': __version__, 'python_files_parsed': len(files),
            'source_sha256': source_fingerprint(), **dependencies,
            'scope': 'source syntax/catalog/lock consistency; not delivery or Windows acceptance'}


if __name__ == '__main__':
    try:
        print(json.dumps(verify(), indent=2))
    except (ValueError, OSError, KeyError, TypeError, SyntaxError) as exc:
        print(f'FAIL | {exc}', file=sys.stderr)
        raise SystemExit(1)
