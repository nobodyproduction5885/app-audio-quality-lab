"""Explicit routing. Provisional diagnostics never decide artistic quality."""
from __future__ import annotations
from copy import deepcopy
from .util import LabError, object_hash

BASE = {"silence_dbfs": -80.0, "dc_warn": 0.02, "boundary_warn": 0.08,
        "spectral_windows": 1800, "n_fft": 2048, "sweep_min_seconds": 0.12,
        "sweep_min_octaves": 0.5, "sweep_tonal_fraction": 0.25,
        "repeated_sweeps_warn": 3}

def _profile(id, title, family, role, character, description, **overrides):
    return {"schema": "nw.audio-lab.profile/v1", "id": id, "version": 1,
            "title": title, "family": family, "role": role, "character": character,
            "description": description, "thresholds": {**BASE, **overrides},
            "policy": "technical-eligibility-and-advisory-diagnostics",
            "calibration": "provisional-unvalidated", "automatic_artistic_approval": False}

PROFILES = [
    _profile("unknown.v1", "General / unknown", "unknown", "unspecified", "unspecified",
             "Technical inspection only. No inferred genre or character."),
    _profile("music.trap.mix.v1", "Trap · full mix", "music", "full_mix", "naturalistic",
             "Investigate repeated tonal sweeps and timbral uniformity; genre authenticity is not scored."),
    _profile("music.boom-bap.mix.v1", "Boom-bap · full mix", "music", "full_mix", "naturalistic",
             "Purpose-aware music diagnostics. Intentional repetition is not an automatic defect."),
    _profile("music.naturalistic.stem.v1", "Music · naturalistic stem", "music", "stem", "naturalistic",
             "Inspect a genuine exported stem independently; not a source-separated estimate."),
    _profile("music.synthetic.v1", "Music · intentionally synthetic", "music", "full_mix", "synthetic",
             "Synthetic character and glides are expected, not quality failures."),
    _profile("music.bass.v1", "Music · bass stem", "music", "bass", "synthetic",
             "Centered mono, pitch glides and low-frequency emphasis are permitted."),
    _profile("speech.narration.v1", "Speech · narration", "speech", "narration", "naturalistic",
             "Silence and boundary inspection only; no transcription or naturalness score."),
    _profile("speech.assistant.v1", "Speech · assistant response", "speech", "assistant_response", "neutral",
             "File-level speech checks, not microphone, recognition or device acceptance."),
    _profile("sfx.impact.v1", "SFX · impact / one-shot", "sfx", "impact", "unspecified",
             "Inspect onset and truncated tails. Strong transients can be intentional."),
    _profile("sfx.synthetic.v1", "SFX · sci-fi / synthetic", "sfx", "effect", "synthetic",
             "Laser-like sweeps are permitted. Technical integrity remains independent."),
    _profile("ambience.loop.v1", "Ambience · whole-file loop", "ambience", "loop", "unspecified",
             "Inspect the whole-file seam; a low numerical jump is not audible loop approval."),
]

def profiles() -> list[dict]:
    return deepcopy(PROFILES)


def resolve(id: str) -> dict:
    for item in PROFILES:
        if item["id"] == id:
            result = deepcopy(item)
            result["sha256"] = object_hash(result)
            return result
    raise LabError(f"Unknown profile: {id}")
