"""Portable, non-executable evidence bundles; no audio or notes without opt-in."""
from __future__ import annotations
import csv
import hashlib
import html
import io
import json
import stat
import struct
import zlib
import zipfile
from pathlib import Path, PurePosixPath
from .util import LabError, canonical, sha256


def color(value):
    stops = [(0, (13, 20, 30)), (.30, (37, 45, 89)), (.6, (85, 91, 168)), (.82, (91, 203, 185)), (1, (244, 221, 141))]
    x = max(0, min(1, value))
    for (a, c), (b, d) in zip(stops[:-1], stops[1:]):
        if x <= b:
            f = (x-a)/(b-a)
            return tuple(round(u+(v-u)*f) for u,v in zip(c,d))
    return stops[-1][1]


def spectrogram_png(result):
    data = result["plots"]["spectrum"]["db"]
    width, height = len(data), len(data[0])
    raw = b"".join(b"\x00" + bytes(v for column in data for v in color((column[y]+100)/106)) for y in reversed(range(height)))
    def chunk(name, contents):
        return struct.pack(">I", len(contents)) + name + contents + struct.pack(">I", zlib.crc32(name+contents) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB",width,height,8,2,0,0,0)) + chunk(b"IDAT",zlib.compress(raw,9)) + chunk(b"IEND",b"")


def waveform_svg(result):
    wave = result["plots"]["waveform"]
    n = len(wave["times"])
    points = []
    for i, (low, high) in enumerate(zip(wave["minimum"],wave["maximum"])):
        x = 1000*i/max(1,n-1)
        a, b = 100-80*max(high),100-80*min(low)
        points.append(f'<path d="M{x:.2f} {a:.2f}V{b:.2f}"/>')
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 200">'
            '<rect width="1000" height="200" fill="#101824"/>'
            '<path d="M0 100H1000" stroke="#364254"/>'
            '<g stroke="#63c9b6" stroke-width="1">'+''.join(points)+'</g></svg>').encode()


def report_html(result, reviews, include_audio):
    e = html.escape
    metrics = result["metrics"]
    metric_rows = ''.join(f'<tr><td>{e(k)}</td><td>{e(json.dumps(v))}</td></tr>' for k,v in metrics.items())
    findings = ''.join(f'<article><h3>{e(f["title"])}</h3><p>{f["start_seconds"]:.3f}–{f["end_seconds"]:.3f} s · {e(f["severity"])} · {e(f["evidence_class"])}</p><p>{e(f["detail"])}</p><p><b>Alternative:</b> {e(f["alternative"])}</p><pre>{e(json.dumps(f["evidence"], indent=2))}</pre></article>' for f in result["findings"])
    check_rows = ''.join(f'<tr><td>{e(c["id"])}</td><td>{e(c["status"])}</td><td>{e(c.get("reason") or c.get("coverage") or "")}</td></tr>' for c in result["checks"])
    review_rows = ''.join(f'<article><b>{e(r["verdict"])}</b> · {e(r["created_utc"])}<p>{e(r.get("notes", "Notes excluded from this export."))}</p></article>' for r in reviews)
    player = '<audio controls preload="metadata" src="audio.wav"></audio>' if include_audio else '<p>Original audio is excluded. This report cannot establish an audible listening result.</p>'
    return f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Audio Quality Lab — evidence report</title>
<style>body{{margin:0;background:#0c121b;color:#e4eaf1;font:15px/1.6 system-ui,sans-serif}}main{{max-width:1050px;margin:auto;padding:42px 24px}}h1{{font-size:34px}}h2{{margin-top:40px}}p{{color:#b6c3d2}}code,pre{{overflow-wrap:anywhere;white-space:pre-wrap}}article{{border-left:3px solid #63c9b6;padding:6px 20px;margin:20px 0}}table{{width:100%;border-collapse:collapse}}td,th{{padding:10px;text-align:left;border-bottom:1px solid #293342;overflow-wrap:anywhere}}img{{width:100%;background:#101824}}a{{color:#63c9b6}}audio{{width:100%}}</style>
<main><h1>Audio Quality Lab</h1><p>Read-only evidence report · engine {e(result['engine']['version'])}</p>
<h2>{e(result['profile']['title'])}</h2><p><b>Execution:</b> {e(result['execution'])} · <b>Technical:</b> {e(result['technical_eligibility'])} · <b>Diagnostics:</b> {e(result['diagnostic_disposition'])}</p>
<p>No artistic approval or calibrated quality score is inferred. Delivery compliance: not assessed.</p><p><b>Audio SHA-256:</b> <code>{result['asset']['sha256']}</code></p>
<p>{result['asset']['duration_seconds']:.3f} s · {result['asset']['sample_rate']} Hz · {result['asset']['channels']} channels · {e(result['asset']['encoding'])}</p>{player}
<h2>Waveform envelope</h2><img src="waveform.svg" alt="Channel envelope across the complete file; x-axis spans zero to file duration, y-axis is normalized amplitude minus one to plus one."><p>Time: 0–{result['asset']['duration_seconds']:.3f} seconds; normalized amplitude −1 to +1.</p>
<h2>Native-rate spectral windows</h2><img style="height:280px;image-rendering:auto" src="spectrogram.png" alt="Log-frequency spectrogram"><p>Frequency: {result['plots']['spectrum']['frequencies'][0]:.0f} Hz (bottom) to {result['asset']['sample_rate']/2:.0f} Hz (top). Color: −100 to +6 dBFS peak-bin FFT amplitude. Time: first to last reported window center. Window coverage: {e(result['analysis_conditions']['spectral_coverage'])}.</p>
<h2>Findings</h2>{findings or '<p>No advisory findings. This is not a quality approval.</p>'}
<h2>Human review history</h2>{review_rows or '<p>Not reviewed.</p>'}
<h2>Measurements</h2><table>{metric_rows}</table><h2>Check applicability</h2><table>{check_rows}</table>
<h2>Reproduce and verify</h2><p><a href="result.json">Structured result</a> · <a href="profile.json">Resolved profile</a> · <a href="feature-matrix.csv">Feature matrix</a> · <a href="manifest.json">SHA-256 manifest</a></p>
<p>Exact numeric evidence and analysis conditions are retained in result.json. Hashes detect inconsistency; they are not authenticated signatures.</p></main></html>'''


def export_bundle(store, run_id, destination: Path, *, include_audio=False, include_notes=False):
    if destination.exists():
        raise LabError("EXPORT_EXISTS: choose a new destination; existing evidence is never replaced.")
    result = store.result(run_id)
    reviews = store.reviews(run_id)
    if not include_notes:
        reviews = [{k:v for k,v in r.items() if k != "notes"} for r in reviews]
    matrix = result["plots"]["features"]
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(["time_seconds"]+[f'{c["key"]} [{c["unit"]}]' for c in matrix["columns"]])
    for t, row in zip(matrix["times"], matrix["values"]):
        writer.writerow([t]+row)
    members = {"result.json": canonical(result), "profile.json": canonical(result["profile"]),
               "reviews.json": canonical(reviews), "feature-matrix.csv": text.getvalue().encode(),
               "waveform.svg": waveform_svg(result), "spectrogram.png": spectrogram_png(result),
               "report.html": report_html(result, reviews, include_audio).encode(),
               "README.txt": b"Open report.html. No file outside this bundle is required. Verify with nw-audio-lab verify PATH.zip. This is consistency evidence, not a signature.\n"}
    manifest = {"schema": "nw.audio-lab.bundle/v1", "audio_included": include_audio,
                "review_notes_included": include_notes,
                "files": {name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()} for name,data in members.items()}}
    source = store.asset_path(result["asset"]["sha256"])
    if include_audio:
        if sha256(source) != result["asset"]["sha256"]:
            raise LabError("AUDIO_INTEGRITY: original asset changed; export refused.")
        manifest["files"]["audio.wav"] = {"bytes": source.stat().st_size, "sha256": result["asset"]["sha256"]}
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Mode x protects both races and retained evidence. Failed exports are retained as incomplete.
    with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name,data in members.items():
            archive.writestr(name, data)
        if include_audio:
            archive.write(source, "audio.wav")
        archive.writestr("manifest.json", canonical(manifest))
    verify_bundle(destination)
    return destination


def verify_bundle(path: Path) -> dict:
    if not path.is_file() or path.stat().st_size > 600 * 1024 * 1024:
        raise LabError("Bundle is missing or exceeds 600 MiB.")
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > 64:
                raise LabError("Duplicate or excessive archive entries.")
            if sum(i.file_size for i in infos) > 700 * 1024 * 1024:
                raise LabError("Expanded archive exceeds its size limit.")
            for info in infos:
                # ZipInfo normalizes Windows separators and truncates at NUL.
                # Validate the original archive name before trusting that result.
                name = info.orig_filename
                p = PurePosixPath(name)
                if (name != info.filename or p.is_absolute() or ".." in p.parts or
                        "\\" in name or ":" in name or name.endswith("/")):
                    raise LabError("Unsafe archive member path.")
                kind = stat.S_IFMT(info.external_attr >> 16)
                if info.flag_bits & 1 or kind not in (0, stat.S_IFREG):
                    raise LabError("Encrypted or special archive members are not supported.")
            names = [i.filename for i in infos]
            if len(names) != len(set(names)):
                raise LabError("Duplicate or excessive archive entries.")
            if "manifest.json" not in names or archive.getinfo("manifest.json").file_size > 1024*1024:
                raise LabError("Missing or oversized manifest.")
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise LabError("Duplicate manifest key.")
                    result[key] = value
                return result
            manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=unique)
            if not isinstance(manifest, dict) or manifest.get("schema") != "nw.audio-lab.bundle/v1" or not isinstance(manifest.get("files"), dict):
                raise LabError("Unsupported bundle manifest.")
            required = {"result.json", "profile.json", "reviews.json", "feature-matrix.csv",
                        "waveform.svg", "spectrogram.png", "report.html", "README.txt"}
            if not required <= set(names):
                raise LabError("Missing required evidence members.")
            if any(type(manifest.get(key)) is not bool for key in ("audio_included", "review_notes_included")):
                raise LabError("Invalid inclusion declarations.")
            if ("audio.wav" in names) != manifest["audio_included"]:
                raise LabError("Audio inclusion contradicts inventory.")
            if set(names) != set(manifest["files"]) | {"manifest.json"}:
                raise LabError("Archive inventory does not match its manifest.")
            for name,expected in manifest["files"].items():
                if (not isinstance(expected, dict) or type(expected.get("bytes")) is not int or
                        expected["bytes"] < 0 or not isinstance(expected.get("sha256"), str) or
                        len(expected["sha256"]) != 64):
                    raise LabError("Invalid member identity record.")
                info = archive.getinfo(name)
                if info.file_size != expected["bytes"]:
                    raise LabError("Bundle member size mismatch.")
                digest = hashlib.sha256()
                with archive.open(name) as stream:
                    for chunk in iter(lambda: stream.read(1024*1024),b""):
                        digest.update(chunk)
                if digest.hexdigest() != expected["sha256"]:
                    raise LabError("Bundle member hash mismatch.")
            from .contracts import validate_result
            for name in ("result.json", "profile.json", "reviews.json"):
                if archive.getinfo(name).file_size > 32 * 1024 * 1024:
                    raise LabError("Structured evidence exceeds its size bound.")
            result = json.loads(archive.read("result.json"), object_pairs_hook=unique)
            validate_result(result)
            if json.loads(archive.read("profile.json"), object_pairs_hook=unique) != result["profile"]:
                raise LabError("Resolved profile does not match the assessment.")
            reviews = json.loads(archive.read("reviews.json"), object_pairs_hook=unique)
            if not isinstance(reviews, list) or not all(isinstance(r, dict) for r in reviews):
                raise LabError("Malformed review history.")
            if not manifest["review_notes_included"] and any("notes" in r for r in reviews):
                raise LabError("Private notes contradict the export declaration.")
            if manifest["audio_included"] and manifest["files"]["audio.wav"]["sha256"] != result["asset"]["sha256"]:
                raise LabError("Included audio is not the assessed asset.")
    except (zipfile.BadZipFile, KeyError, TypeError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise LabError("Malformed evidence bundle.") from exc
    return {"status": "PASS", "members_verified": len(manifest["files"]), "bundle_sha256": sha256(path),
            "authentication": "not-a-signature"}
