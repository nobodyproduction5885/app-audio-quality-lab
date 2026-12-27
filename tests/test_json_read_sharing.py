"""Snapshot reads tolerate only bounded, transient Windows sharing refusals."""
import contextlib
import ctypes
import errno
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from audio_quality_lab import store as store_module, util


def windows_error(code):
    error = PermissionError('synthetic Windows sharing/access refusal')
    error.winerror = code
    return error


class FaultPath:
    """Exercise failure at each I/O boundary while retaining real file handles."""
    def __init__(self, path, operation, error, failures=1):
        self.path, self.operation, self.error = path, operation, error
        self.failures, self.attempts, self.handles = failures, 0, []

    def probe(self, operation):
        if operation == self.operation:
            self.attempts += 1
            if self.attempts <= self.failures:
                raise self.error

    def stat(self):
        self.probe('stat')
        return self.path.stat()

    @contextlib.contextmanager
    def open(self, mode):
        self.probe('open')
        with self.path.open(mode) as handle:
            self.handles.append(handle)
            def read(size):
                self.probe('read')
                return handle.read(size)
            yield SimpleNamespace(read=read)


def simulated_waits(monkeypatch, path, platform='nt'):
    monkeypatch.setattr(util, 'os', SimpleNamespace(name=platform))
    delays = []
    def wait(delay):
        assert all(handle.closed for handle in path.handles)
        delays.append(delay)
    monkeypatch.setattr(util, 'time', SimpleNamespace(sleep=wait))
    return delays


@pytest.mark.parametrize('operation', ['stat', 'open', 'read'])
@pytest.mark.parametrize('code', [5, 32])
def test_transient_sharing_refusal_returns_complete_json(tmp_path, monkeypatch, operation, code):
    source = tmp_path / 'progress.json'
    source.write_bytes(b'{"percent":35,"stage":"complete snapshot"}')
    path = FaultPath(source, operation, windows_error(code))
    delays = simulated_waits(monkeypatch, path)
    assert util.read_json(path) == {'percent': 35, 'stage': 'complete snapshot'}
    assert path.attempts == 2 and 0 < sum(delays) <= 0.5
    assert all(handle.closed for handle in path.handles)


@pytest.mark.parametrize('operation', ['stat', 'open', 'read'])
def test_persistent_read_denial_preserves_actual_error_and_file(tmp_path, monkeypatch, operation):
    source = tmp_path / 'progress.json'
    original = b'{"percent":35}'
    source.write_bytes(original)
    refusal = windows_error(32)
    path = FaultPath(source, operation, refusal, failures=100)
    delays = simulated_waits(monkeypatch, path)
    with pytest.raises(PermissionError) as caught:
        util.read_json(path)
    assert caught.value is refusal and path.attempts == len(delays) + 1
    assert path.attempts == 7 and sum(delays) == pytest.approx(0.4)
    assert all(handle.closed for handle in path.handles)
    assert source.read_bytes() == original


@pytest.mark.parametrize('operation', ['stat', 'open', 'read'])
def test_windows_crt_eacces_without_native_code_is_retried(tmp_path, monkeypatch, operation):
    source = tmp_path / 'progress.json'
    source.write_bytes(b'{"percent":35}')
    refusal = PermissionError(errno.EACCES, 'Permission denied')
    assert getattr(refusal, 'winerror', None) is None
    path = FaultPath(source, operation, refusal)
    delays = simulated_waits(monkeypatch, path)
    assert util.read_json(path) == {'percent': 35}
    assert path.attempts == 2 and 0 < sum(delays) <= 0.5


def test_persistent_windows_crt_denial_has_exact_wait_budget(tmp_path, monkeypatch):
    source = tmp_path / 'progress.json'
    source.write_bytes(b'{}')
    refusal = PermissionError(errno.EACCES, 'Permission denied')
    path = FaultPath(source, 'open', refusal, failures=100)
    delays = simulated_waits(monkeypatch, path)
    with pytest.raises(PermissionError) as caught:
        util.read_json(path)
    assert caught.value is refusal and path.attempts == 7
    assert sum(delays) == pytest.approx(0.4)


@pytest.mark.parametrize(('platform', 'code', 'native'), [('posix', errno.EACCES, None),
                                                        ('nt', errno.EPERM, None),
                                                        ('nt', errno.EACCES, 87)])
def test_crt_fallback_never_masks_other_errors(tmp_path, monkeypatch, platform, code, native):
    source = tmp_path / 'progress.json'
    source.write_bytes(b'{}')
    refusal = PermissionError(code, 'refused')
    if native is not None:
        refusal.winerror = native
    path = FaultPath(source, 'open', refusal)
    delays = simulated_waits(monkeypatch, path, platform)
    with pytest.raises(PermissionError) as caught:
        util.read_json(path)
    assert caught.value is refusal and path.attempts == 1 and delays == []


@pytest.mark.parametrize(('platform', 'code'), [('posix', 5), ('nt', 2), ('nt', None)])
@pytest.mark.parametrize('operation', ['stat', 'open', 'read'])
def test_other_read_failures_are_not_retried(tmp_path, monkeypatch, operation, platform, code):
    source = tmp_path / 'progress.json'
    source.write_bytes(b'{}')
    refusal = windows_error(code)
    path = FaultPath(source, operation, refusal)
    delays = simulated_waits(monkeypatch, path, platform)
    with pytest.raises(PermissionError) as caught:
        util.read_json(path)
    assert caught.value is refusal and path.attempts == 1 and delays == []
    assert all(handle.closed for handle in path.handles)


@pytest.mark.parametrize('content', [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1e999}', b'\xff', b'{'])
def test_read_sharing_repair_does_not_retry_invalid_json(tmp_path, monkeypatch, content):
    path = tmp_path / 'invalid.json'
    path.write_bytes(content)
    delays = []
    monkeypatch.setattr(util, 'time', SimpleNamespace(sleep=delays.append))
    with pytest.raises(util.LabError):
        util.read_json(path)
    assert delays == [] and path.read_bytes() == content


def test_read_size_bound_applies_before_open_and_after_growth(tmp_path, monkeypatch):
    path = tmp_path / 'oversize.json'
    path.write_bytes(b'"12345678"')
    delays = []
    monkeypatch.setattr(util, 'time', SimpleNamespace(sleep=delays.append))
    class BoundedPath:
        def stat(self):
            return SimpleNamespace(st_size=10)
        def open(self, mode):
            raise AssertionError('An oversized file must not be opened')
    with pytest.raises(util.LabError, match='size bound'):
        util.read_json(BoundedPath(), limit=4)
    class GrownPath:
        def stat(self):
            return SimpleNamespace(st_size=2)
        @contextlib.contextmanager
        def open(self, mode):
            with path.open(mode) as stream:
                def read(size):
                    assert size == 5
                    return stream.read(size)
                yield SimpleNamespace(read=read)
    with pytest.raises(util.LabError, match='size bound'):
        util.read_json(GrownPath(), limit=4)
    assert delays == []


def test_absent_json_is_not_retried(tmp_path, monkeypatch):
    delays = []
    monkeypatch.setattr(util, 'time', SimpleNamespace(sleep=delays.append))
    with pytest.raises(FileNotFoundError):
        util.read_json(tmp_path / 'absent.json')
    assert delays == []


def test_job_defaults_only_for_absent_initial_progress(store, audio, monkeypatch):
    asset = store.import_file(audio())
    job = store.new_job(asset['id'], 'unknown.v1')
    progress = store.run_dir(job['id']) / 'progress.json'
    real_exists = Path.exists
    def exists(path):
        assert path != progress, 'Progress must be read without an existence precheck'
        return real_exists(path)
    monkeypatch.setattr(Path, 'exists', exists)
    assert store.job(job['id'])['progress'] == {'percent': 0, 'stage': 'queued'}
    util.atomic_json(progress, {'percent': 35, 'stage': 'analysis'})
    assert store.job(job['id'])['progress'] == {'percent': 35, 'stage': 'analysis'}


@pytest.mark.parametrize('refusal', [windows_error(5), util.LabError('invalid progress')])
def test_job_never_hides_progress_read_failure(store, audio, monkeypatch, refusal):
    asset = store.import_file(audio())
    job = store.new_job(asset['id'], 'unknown.v1')
    def read(path):
        raise refusal
    monkeypatch.setattr(store_module, 'read_json', read)
    with pytest.raises(type(refusal)) as caught:
        store.job(job['id'])
    assert caught.value is refusal


@contextlib.contextmanager
def exclusive_windows_reader(path):
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes, close.restype = [wintypes.HANDLE], wintypes.BOOL
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not close(handle):
            raise ctypes.WinError(ctypes.get_last_error())


class ObservedPath:
    def __init__(self, path):
        self.path, self.refused, self.errors = path, threading.Event(), []
    def observe(self, operation, *args):
        try:
            return operation(*args)
        except OSError as exc:
            self.errors.append(exc)
            self.refused.set()
            raise
    def stat(self):
        return self.observe(self.path.stat)
    def open(self, mode):
        return self.observe(self.path.open, mode)


def native_sharing_refusal(error):
    native = getattr(error, 'winerror', None)
    return native in {5, 32} or (native is None and isinstance(error, PermissionError)
                                and error.errno == errno.EACCES)


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows file-sharing semantics')
def test_native_windows_read_recovers_after_sharing_handle_released(tmp_path):
    target = tmp_path / 'progress.json'
    target.write_bytes(b'{"percent":35}')
    path = ObservedPath(target)
    results, failures = [], []
    def read():
        try:
            results.append(util.read_json(path))
        except BaseException as exc:
            failures.append(exc)
    reader = threading.Thread(target=read)
    try:
        with exclusive_windows_reader(target):
            reader.start()
            assert path.refused.wait(timeout=2), 'Expected actual Windows sharing denial'
    finally:
        if reader.ident is not None:
            reader.join(timeout=2)
    assert not reader.is_alive() and failures == []
    assert results == [{'percent': 35}]
    assert path.errors and all(native_sharing_refusal(error) for error in path.errors)


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows file-sharing semantics')
def test_native_windows_persistent_read_sharing_refusal_propagates(tmp_path):
    target = tmp_path / 'progress.json'
    original = b'{"percent":35}'
    target.write_bytes(original)
    path = ObservedPath(target)
    with exclusive_windows_reader(target):
        with pytest.raises(PermissionError) as caught:
            util.read_json(path)
    assert len(path.errors) > 1 and caught.value is path.errors[-1]
    assert all(native_sharing_refusal(error) for error in path.errors)
    assert target.read_bytes() == original
