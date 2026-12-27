"""Atomic JSON retains complete snapshots across bounded Windows sharing waits."""
import json
import os
import threading
from types import SimpleNamespace

import pytest

from audio_quality_lab import util


def windows_error(code):
    error = PermissionError('synthetic Windows sharing/access refusal')
    error.winerror = code
    return error


def fake_platform(monkeypatch, replace, *, name='nt'):
    # Change only util's platform surface, never the interpreter-wide os.name.
    proxy = SimpleNamespace(name=name, replace=replace, fdopen=os.fdopen,
                            fsync=os.fsync, path=os.path, unlink=os.unlink)
    monkeypatch.setattr(util, 'os', proxy)
    delays = []
    monkeypatch.setattr(util, 'time', SimpleNamespace(sleep=delays.append))
    return delays


def test_atomic_json_replaces_one_complete_snapshot(tmp_path):
    path = tmp_path / 'progress.json'
    util.atomic_json(path, {'percent': 5, 'stage': 'first'})
    util.atomic_json(path, {'percent': 35, 'stage': 'next'})
    assert util.read_json(path) == {'percent': 35, 'stage': 'next'}
    assert list(tmp_path.glob('.write-*')) == []


@pytest.mark.parametrize('code', [5, 32])
def test_transient_windows_sharing_denial_then_atomic_success(tmp_path, monkeypatch, code):
    path = tmp_path / 'progress.json'
    before = b'{"percent":5}'
    path.write_bytes(before)
    attempts = []
    real_replace = os.replace
    def replace(source, destination):
        attempts.append((source, destination))
        if len(attempts) == 1:
            assert path.read_bytes() == before
            raise windows_error(code)
        real_replace(source, destination)
    delays = fake_platform(monkeypatch, replace)
    util.atomic_json(path, {'percent': 35})
    assert len(attempts) == 2 and 0 < sum(delays) <= 0.5
    assert util.read_json(path) == {'percent': 35}
    assert list(tmp_path.glob('.write-*')) == []


def test_persistent_windows_denial_preserves_previous_json_and_actual_error(tmp_path, monkeypatch):
    path = tmp_path / 'result.json'
    before = b'{"retained":"previous complete result"}'
    path.write_bytes(before)
    refusal = windows_error(5)
    attempts = []
    def replace(source, destination):
        attempts.append(source)
        raise refusal
    delays = fake_platform(monkeypatch, replace)
    with pytest.raises(PermissionError) as caught:
        util.atomic_json(path, {'replacement': 'must not be published'})
    assert caught.value is refusal
    assert len(attempts) > 1 and len(attempts) == len(delays) + 1
    assert 0 < sum(delays) <= 0.5
    assert path.read_bytes() == before
    assert list(tmp_path.glob('.write-*')) == []


@pytest.mark.parametrize(('platform', 'code'), [('posix', 5), ('nt', 2), ('nt', None)])
def test_unrelated_or_nonwindows_failure_is_not_retried(tmp_path, monkeypatch, platform, code):
    path = tmp_path / 'result.json'
    before = b'{"retained":true}'
    path.write_bytes(before)
    refusal = windows_error(code)
    attempts = []
    def replace(source, destination):
        attempts.append(source)
        raise refusal
    delays = fake_platform(monkeypatch, replace, name=platform)
    with pytest.raises(PermissionError) as caught:
        util.atomic_json(path, {'replacement': False})
    assert caught.value is refusal and len(attempts) == 1 and delays == []
    assert path.read_bytes() == before
    assert list(tmp_path.glob('.write-*')) == []


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows file-sharing semantics')
def test_native_windows_reader_release_allows_atomic_replacement(tmp_path, monkeypatch):
    path = tmp_path / 'progress.json'
    util.atomic_json(path, {'percent': 5})
    sharing_denied = threading.Event()
    failures = []
    real_replace = os.replace
    def observed_replace(source, destination):
        try:
            return real_replace(source, destination)
        except OSError as exc:
            if getattr(exc, 'winerror', None) in {5, 32}:
                sharing_denied.set()
            raise
    monkeypatch.setattr(util.os, 'replace', observed_replace)
    def publish():
        try:
            util.atomic_json(path, {'percent': 35})
        except BaseException as exc:
            failures.append(exc)
    reader = path.open('rb')
    writer = threading.Thread(target=publish)
    try:
        assert json.loads(reader.read()) == {'percent': 5}
        writer.start()
        assert sharing_denied.wait(timeout=2), 'Did not observe the Windows reader-sharing refusal'
    finally:
        reader.close()
        if writer.ident is not None:
            writer.join(timeout=2)
    assert not writer.is_alive() and failures == []
    assert util.read_json(path) == {'percent': 35}
    assert list(tmp_path.glob('.write-*')) == []
