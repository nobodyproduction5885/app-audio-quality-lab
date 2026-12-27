"""Bounded continuous native-rate timing, separate from sampled display views."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import find_peaks

from .util import LabError

MAX_WINDOWS = 120_000
BATCH_WINDOWS = 64
REFERENCE_RATE = 44_100
MIN_REAL_WINDOWS = 6


def temporal_geometry(frames: int, sample_rate: int, reference_n_fft: int = 2048) -> dict:
    """Calculate and bound every window before allocating arrays or reading audio."""
    if type(frames) is not int or frames < 1:
        raise LabError("TEMPORAL_GEOMETRY: expected a positive integer frame count.")
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise LabError("TEMPORAL_GEOMETRY: supported native rates are 8–96 kHz.")
    if type(reference_n_fft) is not int or not 128 <= reference_n_fft <= 8192:
        raise LabError("TEMPORAL_GEOMETRY: unsupported reference FFT size.")
    exponent = math.floor(math.log2(reference_n_fft * sample_rate / REFERENCE_RATE) + 0.5)
    n_fft = 2 ** exponent
    if not 512 <= n_fft <= 4096:
        raise LabError("TEMPORAL_GEOMETRY: native FFT must contain 512–4096 frames.")
    hop = n_fft // 4
    regular = 0 if frames < n_fft else (frames - n_fft) // hop + 1
    tail = frames - n_fft if regular and (frames - n_fft) % hop else None
    count = regular + (tail is not None)
    if count > MAX_WINDOWS:
        raise LabError(f"TEMPORAL_WINDOW_LIMIT: {count} windows exceed the {MAX_WINDOWS} bound.")
    return {"sample_rate": sample_rate, "frame_count": frames, "n_fft": n_fft,
            "hop_frames": hop, "window_count": count, "regular_window_count": regular,
            "tail_window_start": tail, "max_windows": MAX_WINDOWS,
            "batch_windows": BATCH_WINDOWS,
            "max_read_frames": n_fft + (BATCH_WINDOWS - 1) * hop,
            "first_window_start_frame": 0 if count else None,
            "last_window_end_frame": frames if count else None,
            "coverage": "continuous-overlapping-windows" if count else "no-complete-window",
            "window": "Hann", "reference_sample_rate": REFERENCE_RATE,
            "reference_n_fft": reference_n_fft, "native_rate": True,
            "fft_size_rule": "nearest-power-of-two-to-reference-duration",
            "channels": "mean channel spectral power; not mono fold-down",
            "ridge_interpolation": "log-power-parabolic", "transformations": [],
            "minimum_duration_seconds": 0.5, "minimum_real_windows": MIN_REAL_WINDOWS}


def detect_sweeps(starts, ridge_hz, tonal_fraction, level_dbfs, *, sample_rate: int,
                  n_fft: int, hop_frames: int, total_frames: int, thresholds: dict) -> list:
    """Detect qualified runs without bridging missing or invalid timing windows."""
    if (any(type(value) is not int for value in (sample_rate, n_fft, hop_frames, total_frames))
            or sample_rate <= 0 or n_fft <= 0 or not 0 < hop_frames <= n_fft or total_frames < 0):
        raise LabError("TEMPORAL_GEOMETRY: invalid native frame geometry for sweep detection.")
    count = len(starts)
    if count > MAX_WINDOWS:
        raise LabError("TEMPORAL_WINDOW_LIMIT: too many scalar sweep windows.")
    if any(len(values) != count for values in (ridge_hz, tonal_fraction, level_dbfs)):
        raise LabError("TEMPORAL_GEOMETRY: inconsistent scalar window counts.")
    if count < 2:
        return []
    begin = np.asarray(starts)
    if begin.ndim != 1 or not np.issubdtype(begin.dtype, np.integer):
        raise LabError("TEMPORAL_GEOMETRY: window starts must be integer frames.")
    if np.any(begin < 0) or np.any(begin > total_frames - n_fft):
        raise LabError("TEMPORAL_GEOMETRY: a window extends outside the source.")
    ridge, strength, level = (np.asarray(values, dtype=np.float64)
                              for values in (ridge_hz, tonal_fraction, level_dbfs))
    if any(values.ndim != 1 for values in (ridge, strength, level)):
        raise LabError("TEMPORAL_GEOMETRY: scalar features must be one-dimensional.")
    valid = (np.isfinite(ridge) & np.isfinite(strength) & np.isfinite(level)
             & (ridge >= 120) & (strength >= thresholds["sweep_tonal_fraction"])
             & (level > -60))
    logs = np.log2(np.where(np.isfinite(ridge) & (ridge > 0), ridge, 1))
    delta = np.diff(begin)
    adjacent = (delta > 0) & (delta <= hop_frames)
    slopes = np.diff(logs) * sample_rate / np.maximum(delta, 1)
    good = valid[:-1] & valid[1:] & adjacent
    events = []
    for direction in (1, -1):
        mask = good & (slopes * direction > 0.4) & (slopes * direction < 45)
        beginnings = np.flatnonzero(mask & ~np.r_[False, mask[:-1]])
        endings = np.flatnonzero(mask & ~np.r_[mask[1:], False]) + 1
        for a, b in zip(beginnings, endings):
            seconds = (int(begin[b]) - int(begin[a])) / sample_rate
            octaves = abs(float(logs[b] - logs[a]))
            if thresholds["sweep_min_seconds"] <= seconds <= 2 and octaves >= thresholds["sweep_min_octaves"]:
                first, last = int(begin[a]), int(begin[b]) + n_fft
                events.append({"start": round(first / sample_rate, 6),
                               "end": round(last / sample_rate, 6),
                               "start_frame": first, "end_frame": last,
                               "octaves": round(octaves, 4),
                               "direction": "up" if direction == 1 else "down"})
    events.sort(key=lambda event: event["start_frame"])
    if len(events) > count:
        raise LabError("TEMPORAL_WINDOW_LIMIT: event count exceeded its scalar bound.")
    return events


def _file_identity(stat) -> tuple:
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def extract_temporal(path: Path, facts: dict, thresholds: dict, *, progress=None) -> dict:
    """Read all overlapping windows in bounded batches; retain only scalar features.

    The owning analysis hashes the source before and after all measurement passes.
    This pass independently checks layout, exact reads, finiteness and file stat
    identity; it never pads missing samples or resamples the source.
    """
    geometry = temporal_geometry(facts["frames"], facts["sample_rate"], thresholds["n_fft"])
    count, n_fft, hop = (geometry[key] for key in ("window_count", "n_fft", "hop_frames"))
    frames, rate, channels = facts["frames"], facts["sample_rate"], facts["channels"]
    if type(channels) is not int or channels not in (1, 2):
        raise LabError("TEMPORAL_GEOMETRY: expected one or two native channels.")
    sufficient = frames / rate >= 0.5 and count >= MIN_REAL_WINDOWS
    reason = None if sufficient else "Continuous temporal checks require at least 0.5 seconds and six complete real windows."
    geometry["status"] = "completed" if sufficient else "insufficient-input"
    geometry["onset_floor_dbfs"] = thresholds["silence_dbfs"]
    onset_floor = 10 ** (thresholds["silence_dbfs"] / 20)
    starts = np.empty(count, dtype=np.int64)
    regular = geometry["regular_window_count"]
    starts[:regular] = np.arange(regular, dtype=np.int64) * hop
    if geometry["tail_window_start"] is not None:
        starts[-1] = geometry["tail_window_start"]
    ridges, strengths, levels, fluxes = (np.empty(count, dtype=np.float64) for _ in range(4))
    window = np.hanning(n_fft)
    scale = (2 / window.sum()) ** 2
    previous_spectrum = None
    last_progress = -1.0

    def notify(fraction):
        nonlocal last_progress
        if progress and fraction != last_progress and (fraction == 1 or fraction - last_progress >= 0.01):
            progress(float(fraction))
            last_progress = fraction

    try:
        before = path.stat()
        if "bytes" in facts and before.st_size != facts["bytes"]:
            raise LabError("SOURCE_CHANGED: WAV size changed before temporal analysis.")
        notify(0)
        with sf.SoundFile(path) as stream:
            if (len(stream), stream.samplerate, stream.channels) != (frames, rate, channels):
                raise LabError("SOURCE_CHANGED: decoder layout changed before temporal analysis.")
            if not count:
                data = stream.read(frames, dtype="float64", always_2d=True)
                if len(data) != frames:
                    raise LabError("SOURCE_CHANGED: decoder truncated the temporal input.")
                if not np.isfinite(data).all():
                    raise LabError("NONFINITE_AUDIO: temporal input contains NaN or infinite samples.")
            for first in range(0, count, BATCH_WINDOWS):
                last = min(count, first + BATCH_WINDOWS)
                batch_starts = starts[first:last]
                begin, end = int(batch_starts[0]), int(batch_starts[-1]) + n_fft
                stream.seek(begin)
                data = stream.read(end - begin, dtype="float64", always_2d=True)
                if len(data) != end - begin:
                    raise LabError("SOURCE_CHANGED: decoder truncated a temporal window batch.")
                if not np.isfinite(data).all():
                    raise LabError("NONFINITE_AUDIO: temporal input contains NaN or infinite samples.")
                offsets = batch_starts - begin
                windows = np.stack([data[offset:offset + n_fft] for offset in offsets])
                transform = np.fft.rfft(windows * window[None, :, None], axis=1)
                power = np.mean(np.abs(transform) ** 2, axis=2) * scale
                power[:, 0] *= 0.25
                total = power.sum(axis=1)
                normalized = power / np.maximum(total[:, None], 1e-30)
                rms = np.sqrt(np.mean(np.square(windows), axis=(1, 2)))
                roots = np.sqrt(normalized)
                # Normalization otherwise promotes arbitrarily quiet spectral
                # changes to audible-scale flux. Use the declared silence floor
                # on native-window RMS only for this onset description.
                roots[rms < onset_floor] = 0
                fluxes[first] = float(np.maximum(roots[0] - previous_spectrum, 0).sum()) if previous_spectrum is not None else 0
                if last - first > 1:
                    fluxes[first + 1:last] = np.maximum(np.diff(roots, axis=0), 0).sum(axis=1)
                previous_spectrum = roots[-1].copy()
                peaks = np.argmax(power[:, 1:], axis=1) + 1
                rows = np.arange(last - first)
                below = np.maximum(peaks - 1, 1)
                above = np.minimum(peaks + 1, power.shape[1] - 1)
                concentrated = power[rows, peaks] + np.where(below != peaks, power[rows, below], 0)
                concentrated += np.where(above != peaks, power[rows, above], 0)
                strength = concentrated / np.maximum(total, 1e-30)
                offset = np.zeros(last - first)
                interior = (peaks > 1) & (peaks < power.shape[1] - 1)
                qualified = interior & (total > 1e-20) & (strength >= thresholds["sweep_tonal_fraction"])
                selected = np.flatnonzero(qualified)
                if len(selected):
                    local_peaks = peaks[selected]
                    left = np.log(np.maximum(power[selected, local_peaks - 1], 1e-30))
                    middle = np.log(np.maximum(power[selected, local_peaks], 1e-30))
                    right = np.log(np.maximum(power[selected, local_peaks + 1], 1e-30))
                    curvature = left - 2 * middle + right
                    concave = curvature < -1e-12
                    offset[selected[concave]] = np.clip(0.5 * (left[concave] - right[concave]) / curvature[concave], -0.5, 0.5)
                ridges[first:last] = np.where(total > 1e-20, (peaks + offset) * rate / n_fft, 0)
                strengths[first:last] = np.where(total > 1e-20, strength, 0)
                levels[first:last] = 20 * np.log10(np.maximum(rms, 1e-8))
                notify(last / count)
        if _file_identity(path.stat()) != _file_identity(before):
            raise LabError("SOURCE_CHANGED: WAV changed during temporal analysis.")
    except (OSError, RuntimeError) as exc:
        raise LabError("Temporal audio could not be read consistently; no timing verdict produced.") from exc
    notify(1)
    result = {"status": geometry["status"], "reason": reason, "sweeps": [],
              "onsets": [], "conditions": geometry}
    if not sufficient:
        return result
    result["sweeps"] = detect_sweeps(starts, ridges, strengths, levels, sample_rate=rate,
                                     n_fft=n_fft, hop_frames=hop, total_frames=frames,
                                     thresholds=thresholds)
    separation = math.ceil(0.1 * rate)
    peaks, _ = find_peaks(fluxes, prominence=max(0.12, float(np.std(fluxes))),
                         distance=max(1, math.ceil(separation / hop)))
    # The final tail window may be closer than the normal hop. Keep the actual
    # native frame spacing at least 0.1 seconds, including that final pair.
    retained = []
    for peak in peaks:
        if retained and int(starts[peak] - starts[retained[-1]]) < separation:
            if fluxes[peak] > fluxes[retained[-1]]:
                retained[-1] = int(peak)
        else:
            retained.append(int(peak))
    result["onsets"] = [{"frame": int(starts[peak]) + n_fft // 2,
                         "seconds": round((int(starts[peak]) + n_fft // 2) / rate, 6)}
                        for peak in retained]
    return result
