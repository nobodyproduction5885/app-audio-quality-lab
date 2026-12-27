"""Native-rate deterministic measurements and explicitly provisional diagnostics.

All samples contribute to technical metrics. Bounded display windows may have
gaps; temporal diagnostics use a separate continuous native-rate window pass.
"""
from __future__ import annotations
import importlib.metadata
import math
import platform
import time
from pathlib import Path
from typing import Callable
import numpy as np
import soundfile as sf
from . import __version__
from .profiles import resolve
from .temporal import extract_temporal
from .util import LabError, object_hash, sha256, source_fingerprint, utcnow
from .wav import inspect_wav


def db(value: float) -> float | None:
    return round(20 * math.log10(value), 4) if value > 0 else None


def rounded(values, digits=6):
    return np.round(values, digits).tolist()


def _runs(mask):
    """Return [start, stop) indices for true runs, including boundary runs."""
    padded = np.r_[False, np.asarray(mask, dtype=bool), False].astype(np.int8)
    change = np.diff(padded)
    return list(zip(np.flatnonzero(change == 1), np.flatnonzero(change == -1)))


def analyze(path: Path, profile_id: str, *, progress: Callable | None = None) -> dict:
    start_clock = time.monotonic()
    profile = resolve(profile_id)
    thresholds = profile["thresholds"]
    identity_before = sha256(path)
    facts = inspect_wav(path)
    rate, frames, channels = facts["sample_rate"], facts["frames"], facts["channels"]
    duration = facts["duration_seconds"]
    findings = []
    checks = []

    def stage(value, label):
        if progress:
            progress(value, label)

    def finding(code, title, detail, *, start=0.0, end=None, severity="warn", evidence=None,
                alternative="This may be intentional; inspect the interval in context.", experiment=None,
                evidence_class="context-sensitive-warning"):
        end = duration if end is None else end
        lo, hi = max(0, min(duration, float(start))), max(0, min(duration, float(end)))
        findings.append({"id": f"finding-{len(findings)+1}", "code": code, "title": title,
                         "detail": detail, "severity": severity, "evidence_class": evidence_class,
                         "start_seconds": round(lo, 6), "end_seconds": round(max(lo, hi), 6),
                         "start_frame": int(round(lo * rate)), "end_frame": int(round(max(lo, hi) * rate)),
                         "timebase_hz": rate, "channel": "all", "evidence": evidence or {},
                         "alternative": alternative, "producer_experiment": experiment,
                         "calibration": "not-calibrated"})

    stage(5, "Inspecting every decoded sample")
    sums = np.zeros(channels, dtype=np.float64)
    squares = np.zeros(channels, dtype=np.float64)
    peak = np.zeros(channels, dtype=np.float64)
    minv, maxv, wave_rms, times = [], [], [], []
    over = rail = 0
    cross = left2 = right2 = 0.0
    max_step = 0.0
    previous = None
    first = last = None
    bucket = max(1, math.ceil(frames / 1200))
    rail_level = 1.0 - 2.0 ** (1 - facts["bits"])
    with sf.SoundFile(path) as stream:
        offset = 0
        while offset < frames:
            block = stream.read(min(bucket, frames - offset), dtype="float64", always_2d=True)
            if not np.isfinite(block).all():
                raise LabError("NONFINITE_AUDIO: WAV contains NaN or infinite samples; no eligibility verdict produced.")
            if not len(block):
                raise LabError("The decoder ended before the declared frame count.")
            if first is None:
                first = block[0].copy()
            last = block[-1].copy()
            sums += block.sum(axis=0)
            squares += np.square(block).sum(axis=0)
            peak = np.maximum(peak, np.max(np.abs(block), axis=0))
            over += int(np.count_nonzero(np.abs(block) > 1.0))
            rail += int(np.count_nonzero(np.abs(block) >= rail_level))
            if len(block) > 1:
                max_step = max(max_step, float(np.max(np.abs(np.diff(block, axis=0)))))
            if previous is not None:
                max_step = max(max_step, float(np.max(np.abs(block[0] - previous))))
            previous = block[-1].copy()
            if channels == 2:
                cross += float(np.sum(block[:, 0] * block[:, 1]))
                left2 += float(np.sum(block[:, 0] ** 2))
                right2 += float(np.sum(block[:, 1] ** 2))
            minv.append(rounded(block.min(axis=0)))
            maxv.append(rounded(block.max(axis=0)))
            wave_rms.append(float(np.sqrt(np.mean(np.square(block)))))
            times.append(offset / rate)
            offset += len(block)
    rms_channels = np.sqrt(squares / frames)
    rms = float(np.sqrt(np.sum(squares) / (frames * channels)))
    sample_peak = float(np.max(peak))
    dc = sums / frames
    mid_energy = (left2 + right2 + 2 * cross) / 4
    side_energy = (left2 + right2 - 2 * cross) / 4
    variance_l = left2 - sums[0] ** 2 / frames if channels == 2 else 0
    variance_r = right2 - sums[1] ** 2 / frames if channels == 2 else 0
    correlation = None
    if channels == 2 and variance_l > 1e-15 and variance_r > 1e-15:
        correlation = float(np.clip((cross - sums[0] * sums[1] / frames) /
                                    np.sqrt(variance_l * variance_r), -1, 1))
    silence_mask = np.array(wave_rms) < 10 ** (thresholds["silence_dbfs"] / 20)
    silence_intervals = [{"start": round(int(a) * bucket / rate, 6),
                          "end": round(min(frames, int(b) * bucket) / rate, 6)}
                         for a, b in _runs(silence_mask)]
    lead = silence_intervals[0]["end"] if silence_intervals and silence_intervals[0]["start"] == 0 else 0
    trail = duration - silence_intervals[-1]["start"] if silence_intervals and abs(silence_intervals[-1]["end"] - duration) < 1e-5 else 0
    metrics = {"sample_peak": sample_peak, "sample_peak_dbfs": db(sample_peak),
               "rms": rms, "rms_dbfs": db(rms), "channel_rms": rounded(rms_channels),
               "crest_factor_db": db(sample_peak / rms) if rms else None,
               "dc_offset": rounded(dc), "over_full_scale_samples": over,
               "near_full_scale_samples": rail, "near_full_scale_ratio": rail / (frames * channels),
               "maximum_sample_step": max_step, "left_right_correlation": correlation,
               "side_mid_energy_ratio": max(0.0, side_energy) / mid_energy if channels == 2 and mid_energy > 1e-15 else None,
               "mono_fold_rms_ratio": math.sqrt(max(0.0, mid_energy) / frames) / rms if channels == 2 and rms else None,
               "loop_seam_sample_jump": float(np.max(np.abs(first - last))),
               "start_sample_peak": float(np.max(np.abs(first))),
               "end_sample_peak": float(np.max(np.abs(last))),
               "leading_silence_seconds": round(lead, 6), "trailing_silence_seconds": round(trail, 6),
               "silence_resolution_seconds": bucket / rate,
               "loudness_lufs": None, "true_peak_dbtp": None}
    checks.append({"id": "native-technical", "status": "completed", "coverage": "all decoded samples"})
    checks.append({"id": "standard-loudness-true-peak", "status": "unavailable",
                   "reason": "No qualified BS.1770/true-peak meter is bundled. Sample peak is not true peak."})
    if over:
        finding("audio_over_full_scale", "Decoded samples exceed full scale",
                "These samples cannot fit an unchanged full-scale integer PCM delivery.", severity="fail",
                evidence={"sample_count": over, "peak": sample_peak},
                alternative="Float production intermediates may deliberately exceed full scale.",
                evidence_class="deterministic-violation")
    if rms < 10 ** (thresholds["silence_dbfs"] / 20):
        finding("effectively_silent", "Audio is effectively silent",
                "The complete-file RMS is below this inspection profile's silence floor.",
                evidence={"rms_dbfs": db(rms), "threshold_dbfs": thresholds["silence_dbfs"]},
                alternative="Silence may be an intentional delivery; this is not a corrupt-file verdict.")
    if np.max(np.abs(dc)) > thresholds["dc_warn"]:
        finding("dc_offset", "Persistent DC offset", "A channel has a substantial nonzero mean.",
                evidence={"per_channel_mean": rounded(dc)}, experiment="Inspect DC removal at the owning producer; preserve this original.")
    if rail / (frames * channels) > 0.005:
        finding("full_scale_occupancy", "Frequent near-full-scale samples",
                "Possible saturation. Final PCM cannot prove how clipping occurred before export.",
                evidence={"ratio": rail / (frames * channels)}, alternative="Intentional saturation or square-wave synthesis can cause this.")
    if channels == 2 and metrics["mono_fold_rms_ratio"] is not None and metrics["mono_fold_rms_ratio"] < 0.25 and rms > 1e-4:
        finding("mono_cancellation", "Strong cancellation in mono fold-down",
                "The arithmetic L+R fold-down loses most of the source RMS.",
                evidence={"fold_rms_ratio": metrics["mono_fold_rms_ratio"]},
                alternative="Deliberate anti-phase design is possible; audition the intended playback context.")

    stage(35, "Measuring native-rate spectral windows")
    nfft = thresholds["n_fft"]
    hop = max(nfft // 4, math.ceil(max(1, frames - nfft) / (thresholds["spectral_windows"] - 1)))
    starts = list(range(0, max(1, frames - nfft + 1), hop))
    if frames > nfft and starts[-1] != frames - nfft:
        starts.append(frames - nfft)
    window = np.hanning(nfft)
    freq = np.fft.rfftfreq(nfft, 1 / rate)
    edges = np.geomspace(max(20.0, rate / nfft), rate / 2, 97)
    groups = [(freq >= a) & (freq < b) for a, b in zip(edges[:-1], edges[1:])]
    nearest = [int(np.argmin(np.abs(freq - math.sqrt(a*b)))) for a,b in zip(edges[:-1], edges[1:])]
    rows, spec, spectral_times = [], [], []
    previous_spectrum = None
    previous_begin = None
    with sf.SoundFile(path) as stream:
        for index, begin in enumerate(starts):
            stream.seek(begin)
            data = stream.read(nfft, dtype="float64", always_2d=True)
            if not np.isfinite(data).all():
                raise LabError("Audio changed or became non-finite during spectral analysis.")
            valid = len(data)
            if valid < nfft:
                data = np.pad(data, ((0, nfft - valid), (0, 0)))
            transform = np.fft.rfft(data * window[:, None], axis=0)
            power = np.mean(np.abs(transform) ** 2, axis=1) * (2 / window.sum()) ** 2
            power[0] *= 0.25
            total = float(power.sum())
            normalized = power / max(total, 1e-30)
            centroid = float(np.sum(freq * normalized)) if total > 1e-20 else None
            flatness = float(np.exp(np.mean(np.log(np.maximum(power, 1e-30)))) / np.mean(power)) if total > 1e-20 else None
            rolloff = float(freq[min(len(freq)-1, np.searchsorted(np.cumsum(normalized), 0.85))]) if total > 1e-20 else None
            p = int(np.argmax(power[1:]) + 1)
            dominance = float(np.sum(power[max(1, p-1):p+2]) / max(total, 1e-30))
            ridge = float(freq[p]) if total > 1e-20 else None
            adjacent = previous_begin is not None and 0 < begin - previous_begin <= nfft
            flux = float(np.maximum(np.sqrt(normalized) - previous_spectrum, 0).sum()) if adjacent else None
            previous_spectrum = np.sqrt(normalized)
            previous_begin = begin
            wrms = float(np.sqrt(np.mean(data[:valid] ** 2)))
            row = [db(wrms), centroid, flatness, rolloff,
                   float(normalized[(freq > 0) & (freq < 160)].sum()) if total > 1e-20 else None,
                   float(normalized[freq >= 6000].sum()) if total > 1e-20 and rate / 2 > 6000 else None,
                   ridge, dominance if total > 1e-20 else None, flux]
            rows.append([round(float(v), 6) if v is not None else None for v in row])
            spectral_times.append(round(min(duration, (begin + valid / 2) / rate), 6))
            band = [float(np.max(power[g])) if np.any(g) else float(power[k]) for g,k in zip(groups, nearest)]
            spec.append(np.clip(np.round(10 * np.log10(np.maximum(band, 1e-10))), -100, 6).astype(int).tolist())
            if index % 100 == 0:
                stage(35 + int(20 * index / len(starts)), "Measuring native-rate spectral display windows")
    checks.append({"id": "spectral-features", "status": "completed" if frames >= nfft else "insufficient-input",
                   "reason": "Short files are zero-padded; diagnostics require sufficient real samples." if frames < nfft else None})
    temporal = extract_temporal(path, facts, thresholds,
                                progress=lambda fraction: stage(55 + int(20 * fraction),
                                                                 "Measuring continuous temporal windows"))
    stage(75, "Applying the selected purpose profile")
    continuous_timing = temporal["status"] == "completed"
    sweeps = temporal["sweeps"] if continuous_timing else []
    metrics["tonal_sweep_count"] = len(sweeps) if continuous_timing else None
    natural_music = profile["family"] == "music" and profile["character"] == "naturalistic"
    if natural_music:
        checks.append({"id": "repeated-tonal-sweeps", "status": "completed" if continuous_timing else "insufficient-input",
                       "reason": temporal["reason"] or "Advisory naturalistic-music heuristic on continuous native-rate windows; not calibrated."})
        if len(sweeps) >= thresholds["repeated_sweeps_warn"]:
            for sweep in sweeps[:12]:
                finding("repeated_tonal_sweep", "Repeated tonal sweep",
                        "A concentrated frequency ridge moves rapidly; several similar events occur in this file. This is consistent with a chirping or laser-like texture, not proof of its cause.",
                        start=sweep["start"], end=sweep["end"],
                        evidence={**sweep, "file_sweep_count": len(sweeps)},
                        alternative="Intentional pitch bends, bass glides and resonant instruments can also produce sweeps.",
                        experiment="Audition the original lead/effect stem; compare a render with a less pronounced pitch or filter envelope.")
    else:
        checks.append({"id": "repeated-tonal-sweeps", "status": "not-applicable",
                       "reason": "This profile does not penalize synthetic sweeps or apply music timbre expectations."})
    onsets, onset_frames = [], []
    if profile["family"] == "music" and continuous_timing:
        onsets = [event["seconds"] for event in temporal["onsets"]]
        onset_frames = [event["frame"] for event in temporal["onsets"]]
        intervals = np.diff(onset_frames) / rate
        metrics["detected_onset_count"] = len(onsets)
        metrics["onset_interval_cv"] = float(np.std(intervals) / np.mean(intervals)) if len(intervals) >= 3 and np.mean(intervals) else None
        checks.append({"id": "onset-description", "status": "completed", "reason": "Descriptive only. Timing regularity does not determine quality."})
    elif profile["family"] == "music":
        metrics["detected_onset_count"] = None
        metrics["onset_interval_cv"] = None
        checks.append({"id": "onset-description", "status": "insufficient-input",
                       "reason": temporal["reason"] or "Continuous sufficient temporal windows are required; gaps cannot establish event timing."})
    else:
        checks.append({"id": "onset-description", "status": "not-applicable", "reason": "Music-only description."})
    if profile["family"] == "speech":
        checks.append({"id": "speech-boundaries", "status": "completed"})
        if lead > 0.75 and rms > 1e-4:
            finding("speech_leading_silence", "Long leading quiet interval", "The opening interval is below the declared silence floor; this is not voice-activity detection.",
                    end=lead, evidence={"seconds": lead}, alternative="The pause may be intentional for editing or dramatic pacing.")
        if trail > 1 and rms > 1e-4:
            finding("speech_trailing_silence", "Long trailing quiet interval", "The final interval may be delivery padding.", start=duration-trail,
                    evidence={"seconds": trail}, alternative="Padding may be required by the receiving workflow.")
        checks.append({"id": "speech-content-naturalness", "status": "unavailable", "reason": "No recognizer, pronunciation evaluator or calibrated naturalness model is bundled."})
    else:
        checks.append({"id": "speech-boundaries", "status": "not-applicable", "reason": "Not a speech profile."})
    if profile["family"] in ("sfx", "speech") and metrics["end_sample_peak"] > thresholds["boundary_warn"]:
        finding("abrupt_end", "Nonzero audio at the end boundary", "The last sample is relatively large; audition for a cut-off tail or click.",
                start=max(0, duration-0.2), evidence={"end_sample_peak": metrics["end_sample_peak"]})
    if profile["role"] == "loop":
        checks.append({"id": "whole-file-loop-seam", "status": "completed", "reason": "Endpoints are frame 0 and the exclusive file frame count."})
        if metrics["loop_seam_sample_jump"] > thresholds["boundary_warn"]:
            finding("loop_seam_jump", "Amplitude step at the whole-file loop seam", "The last-to-first sample transition is relatively large. Listen across the repeated seam.",
                    start=max(0, duration-0.15), evidence={"sample_jump": metrics["loop_seam_sample_jump"]},
                    alternative="A transient aligned to the loop seam may be deliberate.")
    else:
        checks.append({"id": "whole-file-loop-seam", "status": "not-applicable", "reason": "No whole-file loop declared."})
    identity_after = sha256(path)
    if identity_after != identity_before:
        raise LabError("SOURCE_CHANGED: audio bytes changed during analysis.")
    severity = {f["severity"] for f in findings}
    technical = "ineligible" if "fail" in severity else "eligible-for-listening"
    decision = "ineligible" if "fail" in severity else "review-required" if "warn" in severity else "no-advisory-findings"
    dependencies = {p: importlib.metadata.version(p) for p in ("numpy", "scipy", "soundfile")}
    column_defs = [{"key": key, "title": title, "unit": unit} for key,title,unit in [
        ("rms_dbfs", "Window RMS", "dBFS"), ("centroid_hz", "Spectral centroid", "Hz"),
        ("flatness", "Spectral flatness", "ratio"), ("rolloff_hz", "85% rolloff", "Hz"),
        ("low_energy", "Energy below 160 Hz", "fraction"), ("high_energy", "Energy above 6 kHz", "fraction"),
        ("ridge_hz", "Dominant spectral ridge", "Hz"), ("tonal_fraction", "Three-bin tonal concentration", "fraction"),
        ("flux", "Positive spectral flux", "relative")]]
    result = {"schema": "nw.audio-lab.result/v1", "created_utc": utcnow(),
              "engine": {"name": "audio-quality-lab", "version": __version__, "python": platform.python_version(),
                         "source_sha256": source_fingerprint(), "dependencies": dependencies, "decoder": f"libsndfile {sf.__libsndfile_version__}"},
              "asset": {"sha256": identity_before, **facts}, "profile": profile,
              "execution": "completed", "technical_eligibility": technical,
              "diagnostic_disposition": decision, "human_acceptance": "not-reviewed",
              "delivery_compliance": "not-assessed", "metrics": metrics, "checks": checks,
              "findings": findings, "silence_intervals": silence_intervals,
              "analysis_conditions": {"sample_rate": rate, "window": "Hann", "n_fft": nfft,
                                      "hop_frames": hop, "spectral_window_count": len(starts),
                                      "spectral_coverage": "overlapping-windows" if hop <= nfft else "sampled-windows-with-gaps",
                                      "display_flux": "adjacent overlapping display windows only; null at gaps",
                                      "temporal": temporal["conditions"],
                                      "channels": "mean channel spectral power; not mono fold-down",
                                      "transformations": [], "maximum_plot_columns": 1801,
                                      "diagnostic_status": "provisional-not-calibrated"},
              "plots": {"waveform": {"times": rounded(times), "minimum": minv, "maximum": maxv,
                                      "rms": rounded(wave_rms), "bucket_frames": bucket},
                        "spectrum": {"times": spectral_times, "frequencies": rounded(np.sqrt(edges[:-1]*edges[1:]), 3),
                                     "db": spec, "floor_db": -100, "ceiling_db": 6,
                                     "units": "peak-bin FFT amplitude dBFS, Hann-windowed"},
                        "features": {"times": spectral_times, "columns": column_defs, "values": rows},
                        "sweeps": sweeps, "onsets": onsets, "onset_frames": onset_frames},
              "limitations": ["No calibrated artistic, naturalness, or genre-quality score.",
                              "No standardized loudness, true-peak, speech recognition, or source separation in this build.",
                              "Provisional spectral warnings may miss defects or flag intentional sounds.",
                              "Final PCM does not establish pre-quantization history; technical eligibility is not delivery compliance."],
              "elapsed_seconds": round(time.monotonic() - start_clock, 4)}
    result["reproducibility_key"] = object_hash({"asset": identity_before, "profile": profile,
                                                "engine": result["engine"], "conditions": result["analysis_conditions"]})
    stage(100, "Analysis complete")
    return result
