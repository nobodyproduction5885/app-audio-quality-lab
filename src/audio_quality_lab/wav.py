"""Bounded strict RIFF/WAVE intake followed by independent libsndfile decoding."""
from __future__ import annotations
import struct
from pathlib import Path
import soundfile as sf
from .util import LabError

MAX_BYTES = 512 * 1024 * 1024
MAX_SECONDS = 600

def inspect_wav(path: Path) -> dict:
    size = path.stat().st_size
    if size < 44 or size > MAX_BYTES:
        raise LabError("WAV must be at least 44 bytes and at most 512 MiB.")
    with path.open("rb") as f:
        header = f.read(12)
        if header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise LabError("Only little-endian RIFF/WAVE is supported (not RF64 or compressed audio).")
        if struct.unpack("<I", header[4:8])[0] + 8 != size:
            raise LabError("RIFF length does not match the actual file.")
        fmt = None
        data_length = None
        chunks = 0
        while f.tell() < size:
            chunks += 1
            if chunks > 2048:
                raise LabError("Too many RIFF chunks.")
            ch = f.read(8)
            if len(ch) != 8:
                raise LabError("Truncated chunk header.")
            name, n = struct.unpack("<4sI", ch)
            if f.tell() + n + (n % 2) > size:
                raise LabError("Chunk extends beyond the RIFF file.")
            if name == b"fmt ":
                if fmt is not None or not 16 <= n <= 64:
                    raise LabError("Duplicate or unsupported WAV format chunk.")
                fmt = f.read(n)
            elif name == b"data":
                if data_length is not None:
                    raise LabError("Multiple data chunks are not supported.")
                data_length = n
                f.seek(n, 1)
            else:
                f.seek(n, 1)
            if n % 2:
                f.seek(1, 1)
        if fmt is None or data_length is None or data_length == 0:
            raise LabError("WAV needs one nonempty data chunk and one format chunk.")
    code, channels, rate, byterate, align, bits = struct.unpack("<HHIIHH", fmt[:16])
    if code == 65534:
        if len(fmt) != 40 or struct.unpack("<H", fmt[16:18])[0] != 22:
            raise LabError("Unsupported extensible WAV header.")
        valid_bits, mask = struct.unpack("<HI", fmt[18:24])
        guid = fmt[24:40]
        if guid[4:] != bytes.fromhex("00001000800000aa00389b71"):
            raise LabError("Unsupported extensible WAV subtype.")
        code = struct.unpack("<I", guid[:4])[0]
        if valid_bits != bits or mask not in ({0, 4} if channels == 1 else {0, 3}):
            raise LabError("Ambiguous valid bits or channel mask.")
    if channels not in (1, 2) or not 8000 <= rate <= 96000:
        raise LabError("Supported WAVs have 1–2 channels and sample rates from 8–96 kHz.")
    if not ((code == 1 and bits in (16, 24, 32)) or (code == 3 and bits == 32)):
        raise LabError("Supported WAV encodings: PCM16/24/32 or float32.")
    if align != channels * (bits // 8) or byterate != rate * align or data_length % align:
        raise LabError("Inconsistent PCM frame layout.")
    frames = data_length // align
    if frames / rate > MAX_SECONDS:
        raise LabError("Audio exceeds the ten-minute limit.")
    try:
        info = sf.info(str(path))
    except (RuntimeError, sf.LibsndfileError) as exc:
        raise LabError("The WAV decoder could not inspect this file.") from exc
    if (info.frames, info.samplerate, info.channels) != (frames, rate, channels):
        raise LabError("RIFF and decoder disagree about audio layout.")
    return {"bytes": size, "sample_rate": rate, "channels": channels,
            "frames": frames, "duration_seconds": frames / rate,
            "encoding": "FLOAT32" if code == 3 else f"PCM{bits}", "bits": bits}
