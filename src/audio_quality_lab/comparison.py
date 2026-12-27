"""Descriptive comparison only: no quality rank, reference fidelity or hidden alignment."""
from __future__ import annotations
import uuid
from .util import LabError, canonical, utcnow

COMPARABLE = [("sample_peak_dbfs", "Sample peak", "dBFS"), ("rms_dbfs", "Whole-file RMS", "dBFS"),
              ("crest_factor_db", "Crest factor", "dB"), ("leading_silence_seconds", "Leading quiet", "s"),
              ("trailing_silence_seconds", "Trailing quiet", "s"),
              ("tonal_sweep_count", "Detected tonal sweeps", "events"),
              ("mono_fold_rms_ratio", "Mono-fold RMS ratio", "ratio")]

def compare(store, left, right, relationship="alternate-render"):
    if left == right:
        raise LabError("Choose two different analyses.")
    a, b = store.result(left), store.result(right)
    same = a["profile"]["sha256"] == b["profile"]["sha256"]
    rows = []
    for key, title, unit in COMPARABLE:
        x, y = a["metrics"].get(key), b["metrics"].get(key)
        rows.append({"key": key, "title": title, "unit": unit, "left": x, "right": y,
                     "delta": y-x if x is not None and y is not None else None})
    rms = [a["metrics"]["rms"], b["metrics"]["rms"]]
    target = min(rms)
    gains = [target/v if v > 0 and target > 0 else 1.0 for v in rms]
    record = {"schema": "nw.audio-lab.comparison/v1", "id": uuid.uuid4().hex, "created_utc": utcnow(),
              "left_run": left, "right_run": right, "left_sha256": a["asset"]["sha256"],
              "right_sha256": b["asset"]["sha256"], "relationship": relationship,
              "same_profile": same, "same_audio_bytes": a["asset"]["sha256"] == b["asset"]["sha256"],
              "rows": rows, "audition_gains": gains, "matching": "RMS attenuation only; not perceptual loudness matching",
              "alignment": "none", "quality_ranking": None,
              "limitations": ["Metric deltas do not establish improvement.", "Different durations/content are not aligned or cropped.",
                              "Different profiles or sample rates may make diagnostic counts incomparable."]}
    with store.connect() as c:
        c.execute("INSERT INTO comparisons VALUES (?,?,?)", (record["id"], record["created_utc"], canonical(record).decode()))
    return record
