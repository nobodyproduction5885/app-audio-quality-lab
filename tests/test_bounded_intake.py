"""Deterministic source-writer races; no owner audio, network or timing sleeps."""
import hashlib
import io
import struct
import wave
from pathlib import Path

import pytest

from audio_quality_lab import store as storage
from audio_quality_lab.store import Store
from audio_quality_lab.util import LabError, sha256


def make_wave(path):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(struct.pack("<h", 1000) * 80)
    return path


@pytest.fixture
def intake(tmp_path):
    store = Store(tmp_path / "workspace")
    sentinel = store.root / "incoming" / "unrelated.txt"
    sentinel.write_bytes(b"preserve unrelated evidence")
    return store, make_wave(tmp_path / "source.wav"), sentinel


def assert_refused_without_adoption(store, sentinel):
    assert store.assets() == []
    assert list((store.root / "assets").iterdir()) == []
    assert list((store.root / "incoming").iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"preserve unrelated evidence"


@pytest.mark.parametrize(
    "content,limit",
    [(b"", 0), (b"abc", 3), (b"abc", 10), (b"x" * (1024 * 1024 + 2), 1024 * 1024 + 2)],
    ids=["empty", "exact-bound", "below-bound", "multi-block"],
)
def test_bounded_hash_matches_independent_digest(tmp_path, content, limit):
    path = tmp_path / "bytes.bin"
    path.write_bytes(content)
    expected = hashlib.sha256(content).hexdigest()
    assert sha256(path, max_bytes=limit) == expected
    assert sha256(path) == expected


@pytest.mark.parametrize("limit", [-1, True, 1.5, "3"])
def test_invalid_hash_bound_is_refused_before_open(tmp_path, limit):
    with pytest.raises(LabError, match="FILE_SIZE_LIMIT"):
        sha256(tmp_path / "not-created", max_bytes=limit)


def test_over_limit_hash_reads_only_one_probe_byte(tmp_path, monkeypatch):
    path = tmp_path / "growing.bin"
    reads = []
    class Counted(io.BytesIO):
        def read(self, count=-1):
            reads.append(count)
            return super().read(count)
    stream = Counted(b"x" * 100)
    original = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: stream if self == path else original(self, *a, **k))
    with pytest.raises(LabError, match="FILE_SIZE_LIMIT"):
        sha256(path, max_bytes=3)
    assert reads == [4]
    assert stream.closed


def test_stable_import_deduplicates_without_changing_original(intake):
    store, source, sentinel = intake
    original = source.read_bytes()
    first, second = store.import_file(source), store.import_file(source)
    assert first["id"] == second["id"] == hashlib.sha256(original).hexdigest()
    assert len(store.assets()) == 1
    assert source.read_bytes() == original
    assert store.asset_path(first["id"]).read_bytes() == original
    assert list((store.root / "incoming").iterdir()) == [sentinel]


def test_growth_after_inspection_is_bounded_before_staging(intake, monkeypatch):
    store, source, sentinel = intake
    original = storage.inspect_wav
    def inspect(path):
        facts = original(path)
        if path == source:
            with source.open("ab") as stream:
                stream.write(b"growth")
        return facts
    monkeypatch.setattr(storage, "inspect_wav", inspect)
    with pytest.raises(LabError, match="FILE_SIZE_LIMIT"):
        store.import_file(source)
    assert_refused_without_adoption(store, sentinel)


@pytest.mark.parametrize("mutation,message", [("grow", "grew"), ("truncate", "truncated"), ("same-size", "file changed")])
def test_change_after_initial_hash_is_not_adopted(intake, monkeypatch, mutation, message):
    store, source, sentinel = intake
    original = source.read_bytes()
    real_hash = storage.sha256
    changed = False
    def digest(path, **kwargs):
        nonlocal changed
        value = real_hash(path, **kwargs)
        if path == source and not changed:
            changed = True
            data = original + b"growth" if mutation == "grow" else original[:-2] if mutation == "truncate" else original[:-2] + b"\x00\x00"
            source.write_bytes(data)
        return value
    monkeypatch.setattr(storage, "sha256", digest)
    with pytest.raises(LabError, match=message):
        store.import_file(source)
    assert_refused_without_adoption(store, sentinel)
    assert source.read_bytes() != original  # Lab did not reset the producer's change.


def test_growth_during_copy_is_bounded_and_partial_removed(intake, monkeypatch):
    store, source, sentinel = intake
    original_open = Path.open
    source_opens = 0
    read_counts = []
    class GrowOnRead:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.stream.close()
        def read(self, count):
            read_counts.append(count)
            value = self.stream.read(count)
            if len(read_counts) == 1:
                with original_open(source, "ab") as writer:
                    writer.write(b"growth")
            return value
    def open_file(path, *args, **kwargs):
        nonlocal source_opens
        stream = original_open(path, *args, **kwargs)
        if path == source and args and args[0] == "rb":
            source_opens += 1  # RIFF inspection, initial hash, snapshot copy.
            if source_opens == 3:
                return GrowOnRead(stream)
        return stream
    limit = source.stat().st_size
    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(LabError) as refusal:
        store.import_file(source)
    assert read_counts == [limit, 1]
    assert "grew" in str(refusal.value)
    assert_refused_without_adoption(store, sentinel)


def test_growth_before_final_hash_is_bounded(intake, monkeypatch):
    store, source, sentinel = intake
    real_hash = storage.sha256
    calls = 0
    def digest(path, **kwargs):
        nonlocal calls
        if path == source:
            calls += 1
            if calls == 2:
                with source.open("ab") as stream:
                    stream.write(b"growth")
        return real_hash(path, **kwargs)
    monkeypatch.setattr(storage, "sha256", digest)
    with pytest.raises(LabError, match="FILE_SIZE_LIMIT"):
        store.import_file(source)
    assert calls == 2
    assert_refused_without_adoption(store, sentinel)


def test_copy_failure_preserves_prior_assets_and_other_staging(intake, monkeypatch):
    store, source, sentinel = intake
    prior = store.import_file(source)
    target = store.asset_path(prior["id"])
    saved = target.read_bytes()
    def disk_error(*args):
        raise OSError("simulated disk failure")
    monkeypatch.setattr(storage.os, "fsync", disk_error)
    with pytest.raises(OSError, match="simulated disk failure"):
        store.import_file(source)
    assert target.read_bytes() == saved
    assert len(store.assets()) == 1
    assert list((store.root / "incoming").iterdir()) == [sentinel]


def test_oversized_retained_asset_is_never_overwritten(intake):
    store, source, sentinel = intake
    asset = store.import_file(source)
    target = store.asset_path(asset["id"])
    target.chmod(0o600)
    tampered = target.read_bytes() + b"changed externally"
    target.write_bytes(tampered)
    with pytest.raises(LabError, match="FILE_SIZE_LIMIT"):
        store.import_file(source)
    assert target.read_bytes() == tampered
    assert len(store.assets()) == 1
    assert list((store.root / "incoming").iterdir()) == [sentinel]
