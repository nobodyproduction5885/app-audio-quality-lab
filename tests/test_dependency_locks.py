"""Dependency-lock and consent regressions; synthetic hashes are not artifact evidence."""
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
HASH = 'a' * 64


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checker():
    return load_module('source_lock_check', ROOT / 'scripts' / 'verify_source.py')


def locked(name, version='1.0'):
    return f'{name}=={version} --hash=sha256:{HASH}\n'


def test_multiline_hashes_windows_marker_and_declared_include(checker, tmp_path):
    runtime = tmp_path / 'requirements.lock'
    runtime.write_text(
        '# Windows artifacts\nFoo_Bar==1.2 \\\n'
        f'    --hash=sha256:{HASH} \\\n'
        f'    --hash=sha256:{"b" * 64}\n'
        f'colorama==0.4.6 ; platform_system == "Windows" --hash=sha256:{HASH}\n',
        encoding='utf-8')
    developer = tmp_path / 'requirements-dev.txt'
    developer.write_text('-r requirements.lock\n' + locked('setuptools', '84.2.1'), encoding='utf-8')
    assert checker.read_hash_lock(developer, runtime_path=runtime) == {
        'foo-bar': '1.2', 'colorama': '0.4.6', 'setuptools': '84.2.1'}


@pytest.mark.parametrize('content', [
    'foo==1.0\n',
    'foo==1.0 --hash=sha256:1234\n',
    f'foo>=1.0 --hash=sha256:{HASH}\n',
    f'foo @ https://example.invalid/package.whl --hash=sha256:{HASH}\n',
    '-r ../unreviewed.lock\n',
    '--extra-index-url https://example.invalid/simple\n',
    f'foo==1.0 ; platform_system == "Linux" --hash=sha256:{HASH}\n',
    f'foo==1.0 --hash=sha256:{HASH} \\\n',
    locked('Foo_Bar') + locked('foo-bar'),
    '# no requirements\n',
])
def test_lock_refuses_unhashed_ambiguous_or_unsupported_inputs(checker, tmp_path, content):
    path = tmp_path / 'requirements.lock'
    path.write_text(content, encoding='utf-8')
    with pytest.raises(ValueError):
        checker.read_hash_lock(path)


def test_developer_include_cannot_hide_duplicate_runtime_pin(checker, tmp_path):
    runtime = tmp_path / 'requirements.lock'
    runtime.write_text(locked('example'), encoding='utf-8')
    developer = tmp_path / 'requirements-dev.txt'
    developer.write_text('-r requirements.lock\n' + locked('example'), encoding='utf-8')
    with pytest.raises(ValueError, match='Duplicate'):
        checker.read_hash_lock(developer, runtime_path=runtime)


@pytest.fixture
def dependency_tree(tmp_path):
    (tmp_path / 'requirements.lock').write_text(locked('fastapi', '0.135.0') + locked('colorama', '0.4.6'), encoding='utf-8')
    (tmp_path / 'requirements-dev.txt').write_text('-r requirements.lock\n' + locked('setuptools', '84.2.1'), encoding='utf-8')
    (tmp_path / 'requirements-build.txt').write_text(locked('setuptools', '84.2.1'), encoding='utf-8')
    (tmp_path / 'runtime-versions.json').write_text(json.dumps({
        'python_minor': '3.13', 'versions': {'fastapi': '0.135.0'},
        'windows_only': {'colorama': '0.4.6'}}), encoding='utf-8')
    (tmp_path / 'pyproject.toml').write_text(
        '[build-system]\nrequires = ["setuptools==84.2.1"]\n'
        '[project]\nrequires-python = ">=3.13,<3.14"\n'
        'dependencies = ["fastapi==0.135.0"]\n', encoding='utf-8')
    return tmp_path


def test_runtime_project_and_build_locks_agree(checker, dependency_tree):
    result = checker.verify_dependency_contract(dependency_tree)
    assert result['dependency_pins'] == 2
    assert result['developer_dependency_pins'] == 3
    assert result['build_dependency_pins'] == 1
    assert result['artifact_hashes_required'] is True


@pytest.mark.parametrize(('filename', 'before', 'after'), [
    ('pyproject.toml', 'fastapi==0.135.0', 'fastapi==0.128.2'),
    ('pyproject.toml', 'setuptools==84.2.1', 'setuptools==82.0.1'),
    ('pyproject.toml', '>=3.13,<3.14', '>=3.12'),
    ('runtime-versions.json', '0.135.0', '0.128.2'),
    ('requirements-dev.txt', '-r requirements.lock\n', ''),
    ('requirements-build.txt', 'setuptools==84.2.1', 'setuptools==82.0.1'),
    ('requirements-build.txt', f'--hash=sha256:{HASH}', ''),
])
def test_dependency_contract_refuses_drift(checker, dependency_tree, filename, before, after):
    path = dependency_tree / filename
    path.write_text(path.read_text('utf-8').replace(before, after), encoding='utf-8')
    with pytest.raises(ValueError):
        checker.verify_dependency_contract(dependency_tree)


def test_build_lock_missing_or_extra_dependency_is_rejected(checker, dependency_tree):
    path = dependency_tree / 'requirements-build.txt'
    path.unlink()
    with pytest.raises(FileNotFoundError):
        checker.verify_dependency_contract(dependency_tree)
    path.write_text(locked('setuptools', '84.2.1') + locked('unexpected'), encoding='utf-8')
    with pytest.raises(ValueError, match='Build/standalone dependency count'):
        checker.verify_dependency_contract(dependency_tree)


@pytest.fixture
def launcher(monkeypatch, tmp_path):
    module = load_module('source_setup_launcher', ROOT / 'launch.py')
    source = tmp_path / 'src' / 'audio_quality_lab' / 'cli.py'
    source.parent.mkdir(parents=True)
    source.write_text('# synthetic source presence\n', encoding='utf-8')
    (tmp_path / 'runtime-versions.json').write_text(
        json.dumps({'versions': {}, 'windows_only': {}}), encoding='utf-8')
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module, 'VENV', tmp_path / '.venv')
    monkeypatch.setattr(module, 'MARKER', tmp_path / '.venv' / '.audio-lab-environment.json')
    monkeypatch.setattr(module, 'os', SimpleNamespace(name='nt', environ=os.environ))
    monkeypatch.setattr(module.platform, 'machine', lambda: 'AMD64')
    monkeypatch.setattr(module.sysconfig, 'get_config_var', lambda key: None)
    monkeypatch.setattr(module.sys, 'version_info', (3, 13, 17))
    monkeypatch.setattr(module.sys, 'argv', ['launch.py', '--source', '--setup', '--yes', '--', 'doctor'])
    calls = []
    def run(command, *, capture=False):
        calls.append(command)
        return SimpleNamespace(stdout='{}')
    monkeypatch.setattr(module, 'run', run)
    monkeypatch.setattr(module.subprocess, 'call', lambda command, **kwargs: calls.append(command) or 0)
    class Builder:
        def __init__(self, **kwargs):
            assert kwargs == {'with_pip': True, 'clear': False, 'symlinks': False}
        def create(self, path):
            executable = path / 'Scripts' / 'python.exe'
            executable.parent.mkdir()
            executable.write_bytes(b'synthetic executable presence only')
    monkeypatch.setattr(module.venv, 'EnvBuilder', Builder)
    return module, calls


def test_source_setup_requires_hashes_and_never_installs_retained_wheel(launcher):
    module, calls = launcher
    assert module.main() == 0
    install = next(command for command in calls if 'install' in command)
    assert '--require-hashes' in install and '--only-binary=:all:' in install
    assert '--no-cache-dir' in install
    assert install[-1] == str(module.ROOT / 'requirements.lock')
    assert not any(str(module.WHEEL) in command for command in calls)
    assert not any('--force-reinstall' in command for command in calls)


@pytest.mark.parametrize('unsupported', ['linux', 'arm64', 'free-threaded'])
def test_source_setup_refuses_other_lock_targets_before_writes(launcher, monkeypatch, unsupported):
    module, calls = launcher
    if unsupported == 'linux':
        monkeypatch.setattr(module, 'os', SimpleNamespace(name='posix', environ=os.environ))
    elif unsupported == 'arm64':
        monkeypatch.setattr(module.platform, 'machine', lambda: 'ARM64')
    else:
        monkeypatch.setattr(module.sysconfig, 'get_config_var', lambda key: 1)
    with pytest.raises(RuntimeError, match='artifact lock does not cover'):
        module.main()
    assert calls == [] and not module.VENV.exists()


def test_setup_without_consent_creates_nothing(launcher, monkeypatch):
    module, calls = launcher
    monkeypatch.setattr(module.sys, 'argv', ['launch.py', '--source', '--setup'])
    monkeypatch.setattr(module.sys, 'stdin', SimpleNamespace(isatty=lambda: False))
    assert module.main() == 1
    assert calls == [] and not module.VENV.exists()


def test_setup_closed_console_input_declines_without_writes(launcher, monkeypatch, capsys):
    module, calls = launcher
    monkeypatch.setattr(module.sys, 'argv', ['launch.py', '--source', '--setup'])
    monkeypatch.setattr(module.sys, 'stdin', SimpleNamespace(isatty=lambda: True))
    def closed_input(prompt):
        raise EOFError
    monkeypatch.setattr('builtins.input', closed_input)
    assert module.main() == 1
    assert 'Setup cancelled.' in capsys.readouterr().out
    assert calls == [] and not module.VENV.exists()


def test_sealed_mode_still_requires_original_delivery_verification(launcher, monkeypatch):
    module, calls = launcher
    monkeypatch.setattr(module.sys, 'argv', ['launch.py', '--setup', '--yes'])
    def refuse(*args, **kwargs):
        raise ValueError('Delivery member changed: launch.py')
    monkeypatch.setattr(module.runpy, 'run_path', lambda path: {'verify': refuse})
    with pytest.raises(ValueError, match='Delivery member changed'):
        module.main()
    assert calls == [] and not module.VENV.exists()
