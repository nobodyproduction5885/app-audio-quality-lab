"""Synthetic interval oracles for native-rate continuous temporal extraction.

The expected supports come from analytic signal construction, never from the
detector. These controls establish measurement behavior, not listening approval.
"""
from pathlib import Path

import numpy as np
import pytest

from audio_quality_lab.analysis import analyze
from audio_quality_lab.profiles import resolve
from audio_quality_lab import temporal
from audio_quality_lab.util import LabError, sha256
from audio_quality_lab.wav import inspect_wav


RATES_AND_WINDOWS = [(8000, 512), (16000, 1024), (22050, 1024),
                     (44100, 2048), (48000, 2048), (96000, 4096)]
REPEATED_SUPPORTS = [(0.5, 1.25), (1.75, 2.5), (3.0, 3.75), (4.25, 5.0)]


def chirps(rate, seconds, supports, *, start_hz=1200.0, end_hz=300.0):
    """Analytic logarithmic sweeps with independently declared sample supports."""
    signal = np.zeros(round(seconds * rate), dtype=np.float64)
    intervals = []
    for start, end in supports:
        first, stop = round(start * rate), round(end * rate)
        assert 0 <= first < stop <= len(signal)
        duration = (stop - first) / rate
        time = np.arange(stop - first, dtype=np.float64) / rate
        exponent = np.log(end_hz / start_hz) / duration
        phase = 2 * np.pi * start_hz * np.expm1(exponent * time) / exponent
        envelope = np.minimum(1.0, time / 0.01) * np.minimum(1.0, (duration - time) / 0.01)
        signal[first:stop] += 0.4 * np.sin(phase) * envelope
        intervals.append((first, stop))
    return signal, intervals


def analyze_unchanged(path, profile='music.trap.mix.v1'):
    identity = sha256(path)
    result = analyze(path, profile)
    assert result['asset']['sha256'] == identity == sha256(path)
    assert result['human_acceptance'] == 'not-reviewed'
    assert result['delivery_compliance'] == 'not-assessed'
    assert 'quality_score' not in result
    return result


def assert_continuous_geometry(result, expected_fft=None):
    conditions = result['analysis_conditions']['temporal']
    rate, frames = result['asset']['sample_rate'], result['asset']['frames']
    assert conditions['status'] == 'completed'
    assert conditions['coverage'] == 'continuous-overlapping-windows'
    assert conditions['sample_rate'] == rate
    n_fft, hop = conditions['n_fft'], conditions['hop_frames']
    assert n_fft > 0 and n_fft & (n_fft - 1) == 0
    assert hop == n_fft // 4
    if expected_fft is not None:
        assert n_fft == expected_fft
    regular = (frames - n_fft) // hop + 1
    tail = int((regular - 1) * hop != frames - n_fft)
    assert conditions['window_count'] == regular + tail
    assert conditions['max_windows'] == 120000
    assert conditions['batch_windows'] == 64
    assert conditions['window_count'] <= conditions['max_windows']
    assert result['analysis_conditions']['transformations'] == []
    return conditions


def assert_sweep_intervals(result, expected):
    conditions = assert_continuous_geometry(result)
    rate = result['asset']['sample_rate']
    # A detected ridge interval includes its supporting window extent. Permit
    # no more than one declared window plus one hop at either true boundary.
    tolerance = conditions['n_fft'] + conditions['hop_frames']
    actual = sorted(result['plots']['sweeps'], key=lambda item: item['start_frame'])
    assert len(actual) == len(expected), actual
    for event, (first, stop) in zip(actual, expected):
        assert abs(event['start_frame'] - first) <= tolerance, event
        assert abs(event['end_frame'] - stop) <= tolerance, event
        assert 0 <= event['start_frame'] < event['end_frame'] <= result['asset']['frames']
        assert event['start'] == pytest.approx(event['start_frame'] / rate, abs=1e-6)
        assert event['end'] == pytest.approx(event['end_frame'] / rate, abs=1e-6)
        assert event['direction'] == 'down'
        assert event['octaves'] >= resolve('music.trap.mix.v1')['thresholds']['sweep_min_octaves']
    assert result['metrics']['tonal_sweep_count'] == len(expected)


@pytest.mark.parametrize(('rate', 'n_fft'), RATES_AND_WINDOWS, ids=lambda value: str(value))
def test_known_chirps_have_independent_native_rate_intervals(audio, rate, n_fft):
    signal, expected = chirps(rate, 6, REPEATED_SUPPORTS)
    result = analyze_unchanged(audio(rate=rate, data=signal))
    assert_continuous_geometry(result, n_fft)
    assert_sweep_intervals(result, expected)
    assert any(item['code'] == 'repeated_tonal_sweep' for item in result['findings'])
    checks = {item['id']: item['status'] for item in result['checks']}
    assert checks['repeated-tonal-sweeps'] == checks['onset-description'] == 'completed'


def test_separated_subminimum_chirps_are_not_joined(audio):
    supports = [(0.5, 0.54), (1.0, 1.04), (1.5, 1.54), (2.0, 2.04)]
    signal, _ = chirps(44100, 3, supports, end_hz=600.0)
    result = analyze_unchanged(audio(data=signal))
    assert_continuous_geometry(result)
    assert result['plots']['sweeps'] == []
    assert result['metrics']['tonal_sweep_count'] == 0
    assert not any(item['code'] == 'repeated_tonal_sweep' for item in result['findings'])


def test_two_valid_sweeps_do_not_become_a_repeated_file_warning(audio):
    signal, expected = chirps(44100, 6, [(0.5, 1.25), (4.25, 5.0)])
    result = analyze_unchanged(audio(data=signal))
    assert_sweep_intervals(result, expected)
    assert not any(item['code'] == 'repeated_tonal_sweep' for item in result['findings'])


@pytest.mark.parametrize('kind', ['tone', 'harmonic', 'silence'])
def test_stationary_and_silent_counterexamples_have_no_sweeps(audio, kind):
    time = np.arange(3 * 44100, dtype=np.float64) / 44100
    signal = 0.22 * np.sin(2 * np.pi * 300 * time)
    if kind == 'harmonic':
        signal += 0.06 * np.sin(2 * np.pi * 600 * time)
    elif kind == 'silence':
        signal[:] = 0
    result = analyze_unchanged(audio(data=signal))
    assert_continuous_geometry(result)
    assert result['plots']['sweeps'] == []
    assert result['metrics']['tonal_sweep_count'] == 0
    assert not any(item['code'] == 'repeated_tonal_sweep' for item in result['findings'])
    assert result['technical_eligibility'] == 'eligible-for-listening'


@pytest.mark.parametrize('profile', ['music.bass.v1', 'music.synthetic.v1',
                                    'sfx.synthetic.v1', 'speech.narration.v1'])
def test_declared_intent_does_not_turn_sweeps_into_music_timbre_warnings(audio, profile):
    signal, _ = chirps(44100, 6, REPEATED_SUPPORTS)
    result = analyze_unchanged(audio(data=signal), profile)
    assert result['profile']['id'] == profile
    assert not any(item['code'] == 'repeated_tonal_sweep' for item in result['findings'])
    checks = {item['id']: item['status'] for item in result['checks']}
    assert checks['repeated-tonal-sweeps'] == 'not-applicable'
    if resolve(profile)['family'] != 'music':
        assert checks['onset-description'] == 'not-applicable'
    assert result['technical_eligibility'] == 'eligible-for-listening'


def test_intentional_low_bass_glides_remain_a_technical_counterexample(audio):
    supports = [(0.5, 1.75), (2.25, 3.5), (4.0, 5.25)]
    signal, _ = chirps(44100, 6, supports, start_hz=100.0, end_hz=40.0)
    result = analyze_unchanged(audio(data=signal), 'music.bass.v1')
    assert result['profile']['id'] == 'music.bass.v1'
    assert result['metrics']['tonal_sweep_count'] == 0
    assert not any(item['code'] == 'repeated_tonal_sweep' for item in result['findings'])
    assert result['technical_eligibility'] == 'eligible-for-listening'


def test_long_file_events_survive_sparse_display_without_unbounded_plots(audio):
    supports = [(0.5, 1.25), (49.5, 50.25), (98.5, 99.25)]
    signal, expected = chirps(48000, 100, supports)
    result = analyze_unchanged(audio(rate=48000, data=signal))
    assert_sweep_intervals(result, expected)
    assert result['analysis_conditions']['spectral_coverage'] == 'sampled-windows-with-gaps'
    assert result['analysis_conditions']['spectral_window_count'] <= 1801
    assert len(result['plots']['features']['times']) <= 1801
    assert len(result['plots']['spectrum']['times']) <= 1801
    features = result['plots']['features']
    flux_column = next(index for index, column in enumerate(features['columns'])
                       if column['key'] == 'flux')
    display_fft = result['analysis_conditions']['n_fft']
    starts = [round(time * 48000 - display_fft / 2) for time in features['times']]
    gapped = [index for index in range(1, len(starts))
              if starts[index] - starts[index - 1] > display_fft]
    adjacent = [index for index in range(1, len(starts))
                if 0 < starts[index] - starts[index - 1] <= display_fft]
    assert gapped and adjacent  # The right-aligned tail is an adjacent counterexample.
    assert features['values'][0][flux_column] is None
    assert all(features['values'][index][flux_column] is None for index in gapped)
    assert all(np.isfinite(features['values'][index][flux_column]) for index in adjacent)
    checks = {item['id']: item['status'] for item in result['checks']}
    assert checks['repeated-tonal-sweeps'] == checks['onset-description'] == 'completed'


@pytest.mark.parametrize('frames', [4, 1000, 13230], ids=['four-samples', 'subwindow', '300ms'])
def test_short_native_evidence_abstains_without_false_zero_counts(audio, frames):
    time = np.arange(frames, dtype=np.float64) / 44100
    result = analyze_unchanged(audio(data=0.2 * np.sin(2 * np.pi * 440 * time)))
    assert result['analysis_conditions']['temporal']['status'] == 'insufficient-input'
    checks = {item['id']: item['status'] for item in result['checks']}
    assert checks['repeated-tonal-sweeps'] == checks['onset-description'] == 'insufficient-input'
    assert result['metrics']['tonal_sweep_count'] is None
    assert result['metrics']['detected_onset_count'] is None
    assert result['plots']['sweeps'] == result['plots']['onsets'] == []


def test_antiphase_stereo_preserves_temporal_channel_power(audio):
    signal, expected = chirps(44100, 6, REPEATED_SUPPORTS)
    mono = analyze_unchanged(audio(name='mono.wav', data=signal, subtype='FLOAT'))
    stereo = analyze_unchanged(audio(name='antiphase.wav', data=np.column_stack((signal, -signal)),
                                     subtype='FLOAT'))
    assert_sweep_intervals(stereo, expected)
    assert stereo['plots']['sweeps'] == mono['plots']['sweeps']
    assert stereo['metrics']['mono_fold_rms_ratio'] == pytest.approx(0, abs=1e-12)
    assert any(item['code'] == 'mono_cancellation' for item in stereo['findings'])


def test_impulse_onsets_use_native_frame_identity(audio):
    rate = 48000
    expected_frames = [round(seconds * rate) for seconds in (0.53, 1.21, 1.97, 2.73)]
    signal = np.zeros(4 * rate, dtype=np.float64)
    signal[expected_frames] = 0.4
    result = analyze_unchanged(audio(rate=rate, data=signal))
    conditions = assert_continuous_geometry(result)
    actual = result['plots']['onset_frames']
    assert len(actual) == len(expected_frames)
    assert result['metrics']['detected_onset_count'] == len(expected_frames)
    tolerance = conditions['n_fft'] + conditions['hop_frames']
    for observed, expected, seconds in zip(actual, expected_frames, result['plots']['onsets']):
        assert type(observed) is int
        assert abs(observed - expected) <= tolerance
        assert seconds == pytest.approx(observed / rate, abs=1e-6)


def test_subfloor_float_impulses_do_not_produce_onsets(audio):
    rate = 48000
    frames = [round(seconds * rate) for seconds in (0.53, 1.21, 1.97, 2.73)]
    signal = np.zeros(4 * rate, dtype=np.float64)
    signal[frames] = 0.4e-6
    result = analyze_unchanged(audio(rate=rate, data=signal, subtype='FLOAT'))
    assert_continuous_geometry(result)
    floor = 10 ** (result['profile']['thresholds']['silence_dbfs'] / 20)
    assert 0 < result['metrics']['sample_peak'] < floor
    assert 0 < result['metrics']['rms'] < floor
    assert result['metrics']['detected_onset_count'] == 0
    assert result['plots']['onsets'] == result['plots']['onset_frames'] == []


def test_onset_interval_cv_uses_exact_native_frame_intervals(audio):
    rate, period = 44100, 16384
    signal = np.zeros(4 * rate, dtype=np.float64)
    signal[[10000 + index * period for index in range(4)]] = 0.4
    result = analyze_unchanged(audio(rate=rate, data=signal, subtype='FLOAT'))
    assert_continuous_geometry(result)
    observed = result['plots']['onset_frames']
    assert len(observed) == 4
    intervals = np.diff(observed)
    assert np.array_equal(intervals, np.full(3, period))
    expected = float(np.std(intervals) / np.mean(intervals))
    assert expected == 0
    assert result['metrics']['onset_interval_cv'] == pytest.approx(expected, abs=1e-14)


def test_explicit_temporal_gaps_never_bridge_subminimum_runs():
    rate, n_fft, hop = 44100, 2048, 512
    starts = np.array([0, 512, 1024, 1536, 22050, 22562, 23074, 23586])
    ridge = 400 * np.exp2(2 * starts / rate)
    thresholds = resolve('music.trap.mix.v1')['thresholds']
    found = temporal.detect_sweeps(starts, ridge, np.full(len(starts), 0.8),
                                    np.full(len(starts), -12.0), sample_rate=rate,
                                    n_fft=n_fft, hop_frames=hop, total_frames=26000,
                                    thresholds=thresholds)
    assert found == []
    # A genuinely contiguous span with the same valid evidence must remain detectable.
    continuous = np.arange(20) * hop
    found = temporal.detect_sweeps(continuous, 400 * np.exp2(4 * continuous / rate),
                                    np.full(20, 0.8), np.full(20, -12.0), sample_rate=rate,
                                    n_fft=n_fft, hop_frames=hop, total_frames=12000,
                                    thresholds=thresholds)
    assert len(found) == 1
    assert found[0]['start_frame'] == 0
    assert found[0]['end_frame'] == 19 * hop + n_fft


def test_geometry_counts_final_native_window_without_padding_or_duplicate():
    partial = temporal.temporal_geometry(10001, 44100)
    assert partial['n_fft'] == 2048 and partial['hop_frames'] == 512
    assert partial['regular_window_count'] == 16
    assert partial['tail_window_start'] == 7953
    assert partial['window_count'] == 17
    aligned = temporal.temporal_geometry(10240, 44100)
    assert aligned['regular_window_count'] == aligned['window_count'] == 17
    assert aligned['tail_window_start'] is None


def test_window_budget_refuses_before_allocation_or_audio_open(tmp_path, monkeypatch):
    assert temporal.MAX_WINDOWS == 120000 and temporal.BATCH_WINDOWS == 64
    last_allowed = 2048 + (temporal.MAX_WINDOWS - 1) * 512
    assert temporal.temporal_geometry(last_allowed, 44100)['window_count'] == temporal.MAX_WINDOWS
    def forbidden(*args, **kwargs):
        raise AssertionError('Over-budget extraction reached allocation or file access')
    monkeypatch.setattr(temporal.np, 'empty', forbidden)
    monkeypatch.setattr(temporal.np, 'zeros', forbidden)
    monkeypatch.setattr(temporal.sf, 'SoundFile', forbidden)
    with pytest.raises(LabError, match='TEMPORAL_WINDOW_LIMIT'):
        temporal.temporal_geometry(last_allowed + 1, 44100)
    facts = {'sample_rate': 44100, 'frames': last_allowed + 1, 'channels': 1,
             'bytes': 2 * (last_allowed + 1) + 44,
             'duration_seconds': (last_allowed + 1) / 44100}
    with pytest.raises(LabError, match='TEMPORAL_WINDOW_LIMIT'):
        temporal.extract_temporal(Path(tmp_path / 'never-open.wav'), facts,
                                  resolve('music.trap.mix.v1')['thresholds'])


def observe_decoder_reads(monkeypatch):
    """Keep the real native decoder and record its actual requested/read spans."""
    real_sound_file = temporal.sf.SoundFile
    reads, streams = [], []

    class ObservedDecoder:
        def __init__(self, *args, **kwargs):
            self.stream = real_sound_file(*args, **kwargs)
            streams.append(self.stream)

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def __len__(self):
            return len(self.stream)

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def read(self, frames=-1, **kwargs):
            start = self.stream.tell()
            data = self.stream.read(frames, **kwargs)
            reads.append({'start': start, 'requested': frames, 'returned': len(data)})
            return data

    monkeypatch.setattr(temporal.sf, 'SoundFile', ObservedDecoder)
    return reads, streams


def test_extraction_reads_bounded_native_batches_covering_exact_tail(audio, monkeypatch):
    rate, frames = 96000, 270013
    time = np.arange(frames, dtype=np.float64) / rate
    signal = 0.2 * np.sin(2 * np.pi * 440 * time)
    path = audio(rate=rate, data=np.column_stack((signal, signal * 0.9)))
    before = sha256(path)
    facts = inspect_wav(path)
    geometry = temporal.temporal_geometry(frames, rate)
    assert geometry['window_count'] > 64 and geometry['tail_window_start'] is not None
    reads, streams = observe_decoder_reads(monkeypatch)
    result = temporal.extract_temporal(path, facts, resolve('music.trap.mix.v1')['thresholds'])
    assert result['status'] == 'completed'
    assert len(reads) == (geometry['window_count'] + geometry['batch_windows'] - 1) // geometry['batch_windows']
    covered = 0
    for read in reads:
        assert 0 < read['requested'] <= geometry['max_read_frames'] < frames
        assert read['returned'] == read['requested']
        assert 0 <= read['start'] <= covered
        covered = max(covered, read['start'] + read['returned'])
        assert covered <= frames
    assert covered == frames
    assert reads[-1]['start'] <= geometry['tail_window_start']
    assert reads[-1]['start'] + reads[-1]['returned'] == frames
    assert streams and all(stream.closed for stream in streams)
    assert sha256(path) == before


def test_cancellation_callback_stops_further_temporal_batch_reads(audio, monkeypatch):
    rate, frames = 96000, 270013
    time = np.arange(frames, dtype=np.float64) / rate
    path = audio(rate=rate, data=0.2 * np.sin(2 * np.pi * 440 * time))
    before = sha256(path)
    facts = inspect_wav(path)
    geometry = temporal.temporal_geometry(frames, rate)
    assert geometry['window_count'] > 2 * geometry['batch_windows']
    reads, streams = observe_decoder_reads(monkeypatch)

    class SyntheticCancellation(Exception):
        pass

    cancellation = SyntheticCancellation('Stop this task-owned synthetic extraction')
    progress = []

    def cancel_after_two_batches(fraction):
        progress.append(fraction)
        if len(reads) == 2:
            raise cancellation

    with pytest.raises(SyntheticCancellation) as caught:
        temporal.extract_temporal(path, facts, resolve('music.trap.mix.v1')['thresholds'],
                                  progress=cancel_after_two_batches)
    assert caught.value is cancellation
    assert progress[0] == 0 and 0 < progress[-1] < 1
    assert len(reads) == 2
    assert all(0 < read['requested'] <= geometry['max_read_frames'] for read in reads)
    assert reads[-1]['start'] + reads[-1]['returned'] < frames
    assert streams and all(stream.closed for stream in streams)
    assert sha256(path) == before
