"""Minimum v1 measurement evidence. Consistency checks are not authentication."""
from __future__ import annotations
import math
import re


def _number(value, *, minimum=None):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("A finite measurement is required")
    if minimum is not None and value < minimum:
        raise ValueError("Measurement outside its supported range")
    return value


def _validate_temporal(value: dict, checks: dict) -> None:
    """Validate the optional continuous-window record, not historical results.

    The recorded geometry describes every regular window and an optional final
    tail window. Reconstruct it without allocating a window array or consulting
    the current profile catalog. These are consistency checks, not proof that a
    particular implementation measured the audio.
    """
    temporal = value['analysis_conditions']['temporal']
    if not isinstance(temporal, dict):
        raise ValueError('Invalid temporal conditions')

    def integer(key, minimum=0, maximum=None):
        item = temporal[key]
        if type(item) is not int or item < minimum or (maximum is not None and item > maximum):
            raise ValueError('Invalid temporal integer dimension')
        return item

    frames = integer('frame_count', 1)
    rate = integer('sample_rate', 8000, 96000)
    if frames != value['asset']['frames'] or rate != value['asset']['sample_rate']:
        raise ValueError('Temporal geometry differs from the native source')
    nfft = integer('n_fft', 512, 4096)
    hop = integer('hop_frames', 1, nfft)
    reference = integer('reference_n_fft', 128, 8192)
    profile_reference = value['profile']['thresholds']['n_fft']
    if type(profile_reference) is not int or reference != profile_reference:
        raise ValueError('Temporal reference FFT differs from the declared profile')
    if integer('reference_sample_rate', 1) != 44100:
        raise ValueError('Invalid temporal reference timebase')
    expected_fft = 2 ** math.floor(math.log2(reference * rate / 44100) + 0.5)
    if nfft != expected_fft or hop != nfft // 4:
        raise ValueError('Temporal windows contradict the declared FFT method')
    count = integer('window_count', 0, 120000)
    regular = integer('regular_window_count', 0, count)
    if (integer('max_windows', 1) != 120000 or integer('batch_windows', 1) != 64 or
            integer('max_read_frames', 1) != nfft + 63 * hop or
            integer('minimum_real_windows', 1) != 6 or
            _number(temporal['minimum_duration_seconds'], minimum=0) != 0.5):
        raise ValueError('Invalid temporal resource or sufficiency bounds')
    labels = {
        'window': 'Hann',
        'fft_size_rule': 'nearest-power-of-two-to-reference-duration',
        'channels': 'mean channel spectral power; not mono fold-down',
        'ridge_interpolation': 'log-power-parabolic',
    }
    if (any(temporal[key] != expected for key, expected in labels.items()) or
            temporal['native_rate'] is not True or temporal['transformations'] != []):
        raise ValueError('Unsupported temporal measurement method')
    onset_floor = _number(temporal['onset_floor_dbfs'])
    profile_floor = _number(value['profile']['thresholds']['silence_dbfs'])
    if onset_floor >= 0 or onset_floor != profile_floor:
        raise ValueError('Temporal onset floor differs from the declared profile')
    expected_regular = 0 if frames < nfft else (frames - nfft) // hop + 1
    expected_tail = frames - nfft if expected_regular and (frames - nfft) % hop else None
    expected_count = expected_regular + (expected_tail is not None)
    if regular != expected_regular or count != expected_count:
        raise ValueError('Temporal coverage omits or invents windows')
    for key, expected in (('tail_window_start', expected_tail),
                          ('first_window_start_frame', 0 if count else None),
                          ('last_window_end_frame', frames if count else None)):
        item = temporal[key]
        if (expected is None and item is not None) or (expected is not None and
                (type(item) is not int or item != expected)):
            raise ValueError('Temporal coverage does not span the native source')
    coverage = 'continuous-overlapping-windows' if count else 'no-complete-window'
    sufficient = frames / rate >= 0.5 and count >= 6
    status = 'completed' if sufficient else 'insufficient-input'
    if temporal['coverage'] != coverage or temporal['status'] != status:
        raise ValueError('Temporal completion contradicts available windows')
    timing_checks = ('repeated-tonal-sweeps', 'onset-description')
    if any(checks.get(key) == 'completed' for key in timing_checks) and not sufficient:
        raise ValueError('Incomplete temporal input cannot complete timing checks')

    plots, metrics = value['plots'], value['metrics']
    sweeps, onsets, onset_frames = (plots[key] for key in ('sweeps', 'onsets', 'onset_frames'))
    if (not all(isinstance(items, list) for items in (sweeps, onsets, onset_frames)) or
            len(sweeps) > count or len(onsets) > count or len(onsets) != len(onset_frames)):
        raise ValueError('Invalid temporal event arrays')
    if not sufficient and (sweeps or onsets or metrics['tonal_sweep_count'] is not None):
        raise ValueError('Incomplete temporal input cannot claim events')
    if sufficient and (type(metrics['tonal_sweep_count']) is not int or
                       metrics['tonal_sweep_count'] != len(sweeps)):
        raise ValueError('Sweep count differs from temporal evidence')
    if checks.get('onset-description') == 'completed':
        if (type(metrics['detected_onset_count']) is not int or
                metrics['detected_onset_count'] != len(onsets)):
            raise ValueError('Onset count differs from temporal evidence')
    elif onsets:
        raise ValueError('Unavailable onset check cannot claim events')
    elif checks.get('onset-description') == 'insufficient-input' and (
            metrics['detected_onset_count'] is not None or metrics['onset_interval_cv'] is not None):
        raise ValueError('Incomplete temporal input cannot claim onset measurements')

    def window_start(frame):
        return (type(frame) is int and 0 <= frame <= frames - nfft and
                ((frame % hop == 0 and frame // hop < regular) or frame == expected_tail))

    def frame_time(frame, seconds):
        return math.isclose(_number(seconds, minimum=0), frame / rate,
                            rel_tol=0, abs_tol=0.00000051)

    previous = None
    for frame, seconds in zip(onset_frames, onsets):
        if (type(frame) is not int or not window_start(frame - nfft // 2) or
                not frame_time(frame, seconds) or
                (previous is not None and frame - previous < math.ceil(0.1 * rate))):
            raise ValueError('Onset frame and native time are inconsistent')
        previous = frame
    previous = -1
    for sweep in sweeps:
        first, last = sweep['start_frame'], sweep['end_frame']
        if (type(first) is not int or type(last) is not int or first >= last or
                not window_start(first) or not window_start(last - nfft) or first < previous or
                not frame_time(first, sweep['start']) or not frame_time(last, sweep['end']) or
                sweep['direction'] not in ('up', 'down')):
            raise ValueError('Sweep frames and native times are inconsistent')
        _number(sweep['octaves'], minimum=0)
        previous = first


def validate_evidence(value: dict) -> None:
    """Reject empty nested envelopes before displaying, exporting or checking them.

    Do not compare historical profiles/source hashes against the current catalog:
    old evidence remains evidence of its explicitly recorded implementation.
    """
    asset, engine, metrics = value['asset'], value['engine'], value['metrics']
    for key in ('bytes', 'sample_rate', 'channels', 'frames', 'bits'):
        if type(asset[key]) is not int or asset[key] <= 0:
            raise ValueError('Invalid asset dimensions')
    if asset['channels'] not in (1, 2) or not 8000 <= asset['sample_rate'] <= 96000:
        raise ValueError('Unsupported asset layout')
    duration = _number(asset['duration_seconds'], minimum=0)
    if not math.isclose(duration, asset['frames'] / asset['sample_rate'], abs_tol=1e-8):
        raise ValueError('Inconsistent asset timebase')
    if not isinstance(asset['encoding'], str):
        raise ValueError('Missing encoding')
    for key in ('name', 'version', 'python', 'decoder'):
        if not isinstance(engine[key], str) or not engine[key]:
            raise ValueError('Missing engine identity')
    if not re.fullmatch(r'[0-9a-f]{64}', engine['source_sha256']):
        raise ValueError('Missing source identity')
    if not isinstance(engine['dependencies'], dict) or not engine['dependencies']:
        raise ValueError('Missing dependency identities')
    if not isinstance(value['profile']['id'], str) or not value['profile']['id']:
        raise ValueError('Missing profile identity')
    for key in ('sample_peak', 'rms', 'near_full_scale_ratio', 'maximum_sample_step',
                'loop_seam_sample_jump', 'start_sample_peak', 'end_sample_peak',
                'leading_silence_seconds', 'trailing_silence_seconds', 'silence_resolution_seconds'):
        _number(metrics[key], minimum=0)
    for key in ('over_full_scale_samples', 'near_full_scale_samples'):
        if type(metrics[key]) is not int or not 0 <= metrics[key] <= asset['frames'] * asset['channels']:
            raise ValueError('Invalid sample count')
    for key in ('channel_rms', 'dc_offset'):
        items = metrics[key]
        if not isinstance(items, list) or len(items) != asset['channels']:
            raise ValueError('Missing per-channel evidence')
        for item in items:
            _number(item)
    for key in ('sample_peak_dbfs', 'rms_dbfs', 'crest_factor_db', 'left_right_correlation',
                'side_mid_energy_ratio', 'mono_fold_rms_ratio', 'loudness_lufs', 'true_peak_dbtp'):
        if metrics[key] is not None:
            _number(metrics[key])
    for linear, logarithmic in (('sample_peak', 'sample_peak_dbfs'), ('rms', 'rms_dbfs')):
        expected = round(20 * math.log10(metrics[linear]), 4) if metrics[linear] else None
        if metrics[logarithmic] != expected:
            raise ValueError('Inconsistent linear/log measurement')
    checks = value['checks']
    ids = [item['id'] for item in checks]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate check identity')
    by_id = {item['id']: item['status'] for item in checks}
    if by_id.get('native-technical') != 'completed' or by_id.get('spectral-features') not in {'completed', 'insufficient-input'}:
        raise ValueError('Required measurement evidence is incomplete')
    if any(status not in {'completed', 'unavailable', 'insufficient-input', 'not-applicable'} for status in by_id.values()):
        raise ValueError('Invalid check status')
    for item in value['findings']:
        for key in ('id', 'code', 'title', 'detail', 'alternative', 'evidence_class', 'severity'):
            if not isinstance(item[key], str) or not item[key]:
                raise ValueError('Incomplete finding')
        if not isinstance(item['evidence'], dict):
            raise ValueError('Missing finding evidence')
        start, end = _number(item['start_seconds'], minimum=0), _number(item['end_seconds'], minimum=0)
        if start > end or end > duration + 1e-6:
            raise ValueError('Finding interval outside audio')
    if metrics['over_full_scale_samples'] and not any(
            f['code'] == 'audio_over_full_scale' and f['severity'] == 'fail' for f in value['findings']):
        raise ValueError('Over-range samples cannot receive an eligible verdict')
    plots = value['plots']
    for name, row_keys in (('waveform', ('minimum', 'maximum', 'rms')),
                           ('spectrum', ('db',)), ('features', ('values',))):
        plot = plots[name]
        times = plot['times']
        if not isinstance(times, list) or not times:
            raise ValueError('Missing measured timeline')
        if any(len(plot[key]) != len(times) for key in row_keys):
            raise ValueError('Mismatched measurement arrays')
        previous = -1
        for time in times:
            _number(time, minimum=0)
            if time < previous or time > duration + 1e-6:
                raise ValueError('Invalid measurement timeline')
            previous = time
    if not plots['spectrum']['frequencies'] or not plots['features']['columns']:
        raise ValueError('Missing measurement axes')
    for row in plots['spectrum']['db']:
        if len(row) != len(plots['spectrum']['frequencies']):
            raise ValueError('Invalid spectrogram shape')
    for row in plots['features']['values']:
        if len(row) != len(plots['features']['columns']):
            raise ValueError('Invalid feature matrix shape')
    if value['analysis_conditions']['sample_rate'] != asset['sample_rate']:
        raise ValueError('Analysis timebase differs from the source')
    if 'temporal' in value['analysis_conditions']:
        _validate_temporal(value, by_id)
