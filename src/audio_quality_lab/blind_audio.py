"""Metadata-free blind audition copies; sample payload bytes are never re-encoded."""
from __future__ import annotations
import os
import struct
from pathlib import Path
from .util import LabError, atomic_json, read_json, sha256
from .wav import inspect_wav


def _copy_chunks(source: Path, target: Path) -> None:
    """Write only the original fmt/data chunks, dropping LIST, bext and other labels."""
    inspect_wav(source)
    chunks = {}
    with source.open('rb') as src:
        src.seek(12)
        while header := src.read(8):
            name, length = struct.unpack('<4sI', header)
            if name in (b'fmt ', b'data'):
                chunks[name] = (src.tell(), length)
            src.seek(length + length % 2, 1)
        size = 4 + sum(8 + n + n % 2 for _, n in chunks.values())
        with target.open('xb') as dst:
            dst.write(b'RIFF' + struct.pack('<I', size) + b'WAVE')
            for name in (b'fmt ', b'data'):
                offset, length = chunks[name]
                src.seek(offset)
                dst.write(name + struct.pack('<I', length))
                remaining = length
                while remaining:
                    block = src.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise LabError('Audio changed while preparing blind playback.')
                    dst.write(block)
                    remaining -= len(block)
                if length % 2:
                    dst.write(b'\0')
            dst.flush()
            os.fsync(dst.fileno())


def prepare_blind_audio(store, run_id: str) -> Path:
    """Cache a private derived WAV and refuse any changed or partial retained copy."""
    result = store.result(run_id)
    source_id = result['asset']['sha256']
    source = store.asset_path(source_id)
    with store.blind_audio_lock:
        if sha256(source) != source_id:
            raise LabError('Audio integrity failure; blind playback refused.')
        target = store.run_dir(run_id) / 'blind-audio.wav'
        receipt_path = store.run_dir(run_id) / 'blind-audio.json'
        if target.exists() or receipt_path.exists():
            if not target.is_file() or not receipt_path.is_file():
                raise LabError('Incomplete blind playback copy retained; no overwrite performed.')
            receipt = read_json(receipt_path)
            if (receipt.get('schema') != 'nw.audio-lab.blind-audio/v1' or
                    receipt.get('source_sha256') != source_id or
                    receipt.get('audio_sha256') != sha256(target)):
                raise LabError('Blind playback copy integrity failure.')
            return target
        _copy_chunks(source, target)
        facts = inspect_wav(target)
        if sha256(source) != source_id:
            raise LabError('Audio changed while preparing blind playback; partial evidence retained.')
        for key in ('frames', 'channels', 'sample_rate', 'encoding', 'bits'):
            if facts[key] != result['asset'][key]:
                raise LabError('Blind playback format mismatch; partial evidence retained.')
        atomic_json(receipt_path, {'schema': 'nw.audio-lab.blind-audio/v1',
                                  'source_sha256': source_id, 'audio_sha256': sha256(target),
                                  'treatment': 'fmt-and-data-only; sample bytes unchanged'})
        target.chmod(0o444)
        return target
