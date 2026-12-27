"""Original synthetic diagnostic fixtures. Never accepted production music or speech."""
from __future__ import annotations
import math
from pathlib import Path
import numpy as np
import soundfile as sf
from scipy.signal import chirp


def generate(directory: Path) -> list[dict]:
    directory.mkdir(parents=True, exist_ok=True)
    rate = 44100
    seconds = 8
    t = np.arange(rate * seconds) / rate
    fade = np.minimum(1, t / 0.03) * np.minimum(1, (seconds - t) / 0.08)
    tone = (0.18 * np.sin(2*np.pi*220*t) + 0.06*np.sin(2*np.pi*440*t)) * fade
    laser = np.zeros_like(t)
    for begin in np.arange(0.3, 7.6, 0.8):
        n = int(0.42 * rate)
        u = np.arange(n) / rate
        signal = 0.52 * chirp(u, f0=3500, t1=0.42, f1=350, method="linear")
        signal *= np.minimum(1, u / 0.01) * np.exp(-2*u)
        i = int(begin * rate)
        laser[i:i+n] += signal[:len(laser[i:i+n])]
    speech_timing = tone.copy()
    speech_timing[:int(1.2*rate)] = 0
    speech_timing[int(6.3*rate):] = 0
    seam = 0.2*np.sin(2*np.pi*137.4*t) + 0.02*np.sin(2*np.pi*600*t)
    definitions = [
        ("01-harmonic-control.wav", np.column_stack((tone, tone * .95)), "music.naturalistic.stem.v1", "Synthetic harmonic control; not an approved instrument."),
        ("02-repeated-laser-chirps.wav", np.column_stack((laser, laser*.94)), "music.trap.mix.v1", "Repeated synthetic downward chirps; diagnostic positive control."),
        ("03-speech-timing-NOT-A-VOICE.wav", speech_timing, "speech.narration.v1", "Sine-based timing fixture, NOT human or synthesized speech."),
        ("04-loop-seam.wav", seam, "ambience.loop.v1", "Synthetic whole-file loop-boundary fixture."),
        ("05-float-overrange.wav", 1.2*np.sin(2*np.pi*440*t)*fade, "unknown.v1", "Float WAV with samples above full scale."),
        ("06-antiphase-stereo.wav", np.column_stack((tone, -tone)), "music.synthetic.v1", "Exact opposite channels to test mono cancellation."),
    ]
    records = []
    for name, data, profile, description in definitions:
        path = directory / name
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite fixture: {name}")
        sf.write(path, data, rate, subtype="FLOAT" if "float-overrange" in name else "PCM_16")
        records.append({"path": path, "name": name, "profile_id": profile, "description": description})
    return records
