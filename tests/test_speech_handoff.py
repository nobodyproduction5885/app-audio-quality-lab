"""Dependency-free, synthetic Speech handoff contract tests.

Run from checkout with Python 3.13:
    python -m unittest discover -s tests -p test_speech_handoff.py -v

pytest can also discover this unittest.TestCase in the full developer suite.
No real producer media, scripts, licenses, or private application state are used.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from verify_speech_handoff import HandoffRefused, verify_handoff  # noqa: E402

TAKE = "11111111-1111-4111-8111-111111111111"
NAME = f"audio/0001-{TAKE}.wav"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_manifest(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, sort_keys=True), encoding="utf-8")


class SpeechHandoffTests(unittest.TestCase):
    """Self-contained equivalent of the original 17 focused pytest cases."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="aql-speech-handoff-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "export"
        audio = root / "audio"
        audio.mkdir(parents=True)
        self.wav = audio / Path(NAME).name
        samples = [0, 1000, -1000, 2000, -2000] * 480
        with wave.open(str(self.wav), "wb") as out:
            out.setnchannels(1)
            out.setframerate(48_000)
            out.setsampwidth(2)
            out.writeframes(struct.pack("<" + "h" * len(samples), *samples))
        self.data = {
            "schema_version": "speech-export/0.1", "mode": "review", "profile": "pcm16-48k/v1",
            "id": "22222222-2222-4222-8222-222222222222",
            "project_id": "33333333-3333-4333-8333-333333333333",
            "project_revision": 4, "created_at": "2026-11-02T18:00:00Z",
            "disclosure": "INTERNAL REVIEW — not approved for production delivery.",
            "items": [{
                "take_id": TAKE, "origin": "generated", "filename": NAME,
                "line_id": "44444444-4444-4444-8444-444444444444",
                "line_revision_id": "55555555-5555-4555-8555-555555555555",
                "speaker": "Synthetic Narrator",
                "input_fingerprint": "a" * 64, "source_text_sha256": "b" * 64,
                "effective_text_sha256": "c" * 64, "source_sha256": "d" * 64,
                "voice_binding": "sapi_exact_token_at_execution",
                "processing": "synthetic test fixture",
                "listening_reviewed": False, "rights_declared": False,
                "audio": {
                    "relative_path": NAME, "sha256": digest(self.wav),
                    "bytes": self.wav.stat().st_size,
                    "frames": len(samples), "sample_rate": 48_000, "channels": 1,
                    "bits_per_sample": 16, "sample_format": "pcm_signed",
                    "duration_seconds": len(samples) / 48_000,
                    "peak": 0.1, "rms": 0.05, "silent": False,
                },
            }],
        }
        self.manifest = root / "speech-export.json"
        write_manifest(self.manifest, self.data)
        self.pinned_wav_sha256 = digest(self.wav)

    def check(self, **overrides):
        pins = {
            "expected_manifest_sha256": digest(self.manifest),
            "expected_audio_sha256": self.pinned_wav_sha256,
            "expected_take_id": TAKE,
            "purpose": "narration",
            "lab_profile": "speech.narration.v1",
        }
        pins.update(overrides)
        return verify_handoff(self.manifest, **pins)

    def missing(self, *path):
        obj = self.data
        for key in path[:-1]:
            obj = obj[key]
        del obj[path[-1]]
        write_manifest(self.manifest, self.data)
        with self.assertRaisesRegex(HandoffRefused, "MISSING_|MANIFEST_SHAPE_INVALID"):
            self.check()

    def test_exact_synthetic_export_preserves_bytes(self):
        before = (digest(self.manifest), digest(self.wav), self.wav.stat().st_mtime_ns)
        result = self.check()
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["lab_profile"], "speech.narration.v1")
        self.assertFalse(result["rights_declared"])
        self.assertFalse(result["listening_reviewed"])
        self.assertFalse(result["lab_analysis_executed"])
        self.assertFalse(result["production_or_release_approved"])
        self.assertEqual((digest(self.manifest), digest(self.wav), self.wav.stat().st_mtime_ns), before)
        self.assertNotIn(str(self.manifest.parent), json.dumps(result))
        self.assertNotIn("audio/0001", json.dumps(result))

    def test_missing_items(self):
        self.missing("items")

    def test_missing_project_id(self):
        self.missing("project_id")

    def test_missing_take_id(self):
        self.missing("items", 0, "take_id")

    def test_missing_rights_declared(self):
        self.missing("items", 0, "rights_declared")

    def test_missing_source_text_sha256(self):
        self.missing("items", 0, "source_text_sha256")

    def test_missing_audio_hash(self):
        self.missing("items", 0, "audio", "sha256")

    def test_missing_audio_frames(self):
        self.missing("items", 0, "audio", "frames")

    def test_known_wrong_speech_profile_refused(self):
        with self.assertRaisesRegex(HandoffRefused, "PURPOSE_PROFILE_MISMATCH"):
            self.check(lab_profile="speech.assistant.v1")

    def test_music_profile_refused_for_speech(self):
        with self.assertRaisesRegex(HandoffRefused, "PURPOSE_PROFILE_MISMATCH"):
            self.check(lab_profile="music.trap.mix.v1")

    def test_changed_wav_bytes_same_length_refused(self):
        raw = bytearray(self.wav.read_bytes())
        raw[-5] ^= 1
        self.wav.write_bytes(raw)
        with self.assertRaisesRegex(HandoffRefused, "AUDIO_HASH_MISMATCH"):
            self.check()

    def test_stale_manifest_hash_refused(self):
        with self.assertRaisesRegex(HandoffRefused, "MANIFEST_HASH_MISMATCH"):
            self.check(expected_manifest_sha256="0" * 64)

    def test_unsafe_audio_path_refused(self):
        self.data["items"][0]["filename"] = "audio/../foreign.wav"
        write_manifest(self.manifest, self.data)
        with self.assertRaisesRegex(HandoffRefused, "UNSAFE_OR_WRONG_AUDIO_PATH"):
            self.check()

    def test_wav_frame_header_mismatch_refused(self):
        self.data["items"][0]["audio"]["frames"] += 1
        self.data["items"][0]["audio"]["duration_seconds"] = (
            self.data["items"][0]["audio"]["frames"] / 48_000
        )
        write_manifest(self.manifest, self.data)
        with self.assertRaisesRegex(HandoffRefused, "AUDIO_HEADER_MISMATCH"):
            self.check()

    def test_rights_flag_not_boolean_refused(self):
        self.data["items"][0]["rights_declared"] = "false"
        write_manifest(self.manifest, self.data)
        with self.assertRaisesRegex(HandoffRefused, "INVALID_RIGHTS_DECLARED"):
            self.check()

    def test_duplicate_json_key_refused(self):
        raw = self.manifest.read_text(encoding="utf-8")
        self.manifest.write_text(
            raw.replace('"mode": "review"', '"mode": "review", "mode": "delivery"'),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(HandoffRefused, "DUPLICATE_MANIFEST_FIELD"):
            self.check()

    def test_symlink_refused(self):
        self.wav.unlink()
        try:
            os.symlink(self.manifest, self.wav)
        except (OSError, NotImplementedError):
            self.skipTest("Symlink creation unavailable on the test host")
        with self.assertRaisesRegex(HandoffRefused, "INPUT_LINK_REFUSED|INPUT_REPARSE_REFUSED"):
            self.check()


if __name__ == "__main__":
    unittest.main()
