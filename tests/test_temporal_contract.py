"""Optional native timing evidence cannot turn gaps into completed diagnostics."""
from copy import deepcopy

import pytest
from click.testing import CliRunner

from audio_quality_lab.analysis import analyze
from audio_quality_lab.cli import main
from audio_quality_lab.contracts import validate_result
from audio_quality_lab.util import LabError, atomic_json, object_hash


def reseal(result):
    result['reproducibility_key'] = object_hash({
        'asset': result['asset']['sha256'], 'profile': result['profile'],
        'engine': result['engine'], 'conditions': result['analysis_conditions'],
    })


@pytest.fixture
def measured(audio):
    return analyze(audio(seconds=1), 'music.trap.mix.v1')


def test_current_continuous_temporal_record_validates(measured):
    validate_result(measured)


def test_historical_record_without_temporal_metadata_remains_valid(measured):
    del measured['analysis_conditions']['temporal']
    del measured['plots']['onset_frames']
    measured['engine']['version'] = '0.1.0'
    measured['engine']['source_sha256'] = '1' * 64
    measured['profile']['id'] = 'historical.custom.v1'
    profile = dict(measured['profile'])
    profile.pop('sha256')
    measured['profile']['sha256'] = object_hash(profile)
    reseal(measured)
    validate_result(measured)


@pytest.mark.parametrize(('field', 'replacement'), [
    ('frame_count', 44101), ('sample_rate', 48000), ('frame_count', True),
    ('window_count', True), ('hop_frames', 4096), ('n_fft', 1024),
    ('window_count', 1), ('window_count', 999), ('window_count', 120001),
    ('regular_window_count', 0), ('tail_window_start', None),
    ('first_window_start_frame', True), ('last_window_end_frame', 44099),
    ('coverage', 'sampled-windows-with-gaps'), ('status', 'insufficient-input'),
    ('max_windows', 120001), ('batch_windows', 65), ('max_read_frames', 1),
    ('minimum_real_windows', True), ('minimum_duration_seconds', 0),
    ('native_rate', 1), ('transformations', ['resample']),
    ('fft_size_rule', 'sampled'), ('ridge_interpolation', 'none'),
])
def test_resealed_temporal_metadata_contradictions_are_rejected(measured, field, replacement):
    measured['analysis_conditions']['temporal'][field] = replacement
    reseal(measured)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(measured)


@pytest.mark.parametrize('replacement', [None, [], {}, 'completed'])
def test_present_temporal_metadata_must_be_complete(measured, replacement):
    measured['analysis_conditions']['temporal'] = replacement
    reseal(measured)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(measured)


def test_short_temporal_record_remains_valid_but_cannot_claim_completion(audio):
    result = analyze(audio(seconds=.1), 'music.trap.mix.v1')
    validate_result(result)
    result['analysis_conditions']['temporal']['status'] = 'completed'
    reseal(result)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(result)


def test_short_temporal_input_cannot_complete_timing_check(audio):
    result = analyze(audio(seconds=.1), 'music.trap.mix.v1')
    for check in result['checks']:
        if check['id'] == 'onset-description':
            check['status'] = 'completed'
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(result)


def with_events(result):
    result = deepcopy(result)
    rate = result['asset']['sample_rate']
    temporal = result['analysis_conditions']['temporal']
    nfft, hop = temporal['n_fft'], temporal['hop_frames']
    frame = 10 * hop + nfft // 2
    result['plots']['onset_frames'] = [frame]
    result['plots']['onsets'] = [round(frame / rate, 6)]
    result['metrics']['detected_onset_count'] = 1
    result['metrics']['onset_interval_cv'] = None
    first, last = 2 * hop, 20 * hop + nfft
    result['plots']['sweeps'] = [{
        'start_frame': first, 'end_frame': last,
        'start': round(first / rate, 6), 'end': round(last / rate, 6),
        'direction': 'up', 'octaves': 1.0,
    }]
    result['metrics']['tonal_sweep_count'] = 1
    return result


def test_consistent_native_event_frames_validate(measured):
    validate_result(with_events(measured))


@pytest.mark.parametrize('mutation', [
    'onset-frame-bool', 'onset-frame-off-grid', 'onset-time', 'onset-array-count',
    'onset-metric-count', 'sweep-frame-bool', 'sweep-start-off-grid',
    'sweep-end-outside', 'sweep-time', 'sweep-metric-count',
])
def test_misaligned_native_events_are_rejected(measured, mutation):
    result = with_events(measured)
    plots, metrics = result['plots'], result['metrics']
    if mutation == 'onset-frame-bool':
        plots['onset_frames'][0] = True
    elif mutation == 'onset-frame-off-grid':
        plots['onset_frames'][0] += 1
    elif mutation == 'onset-time':
        plots['onsets'][0] += .01
    elif mutation == 'onset-array-count':
        plots['onset_frames'].append(10000)
    elif mutation == 'onset-metric-count':
        metrics['detected_onset_count'] = 2
    elif mutation == 'sweep-frame-bool':
        plots['sweeps'][0]['start_frame'] = False
    elif mutation == 'sweep-start-off-grid':
        plots['sweeps'][0]['start_frame'] += 1
    elif mutation == 'sweep-end-outside':
        plots['sweeps'][0]['end_frame'] = result['asset']['frames'] + 1
    elif mutation == 'sweep-time':
        plots['sweeps'][0]['end'] += .01
    elif mutation == 'sweep-metric-count':
        metrics['tonal_sweep_count'] = 2
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(result)


def test_cli_check_rejects_resealed_sparse_completed_metadata(measured, tmp_path):
    measured['analysis_conditions']['temporal']['hop_frames'] = 4096
    reseal(measured)
    target = tmp_path / 'sparse-completed.json'
    atomic_json(target, measured)
    checked = CliRunner().invoke(main, ['check', str(target)])
    assert checked.exit_code == 4 and 'INCOMPLETE' in checked.output


@pytest.mark.parametrize('replacement', [-79.0, 0.0, 1.0, True, None, '-80'])
def test_temporal_onset_floor_rejects_mismatch_or_invalid_number(measured, replacement):
    measured['analysis_conditions']['temporal']['onset_floor_dbfs'] = replacement
    reseal(measured)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(measured)


def test_temporal_onset_floor_is_required_when_temporal_metadata_is_present(measured):
    del measured['analysis_conditions']['temporal']['onset_floor_dbfs']
    reseal(measured)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(measured)


def test_temporal_onset_floor_uses_recorded_profile_not_current_catalog(measured):
    measured['profile']['thresholds']['silence_dbfs'] = -72.0
    profile = dict(measured['profile'])
    profile.pop('sha256')
    measured['profile']['sha256'] = object_hash(profile)
    reseal(measured)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(measured)
    measured['analysis_conditions']['temporal']['onset_floor_dbfs'] = -72.0
    reseal(measured)
    validate_result(measured)


def test_temporal_reference_fft_must_match_embedded_profile_after_reseal(measured):
    # Both references round to the same native FFT. Geometry alone cannot
    # detect that this result contradicts the profile it claims to have used.
    measured['analysis_conditions']['temporal']['reference_n_fft'] = 2049
    reseal(measured)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(measured)


@pytest.mark.parametrize('reference', [2048.0, True, '2048'])
def test_temporal_embedded_profile_reference_fft_requires_integer(measured, reference):
    measured['profile']['thresholds']['n_fft'] = reference
    profile = dict(measured['profile'])
    profile.pop('sha256')
    measured['profile']['sha256'] = object_hash(profile)
    reseal(measured)
    with pytest.raises(LabError, match='RESULT_CONTRACT'):
        validate_result(measured)


def test_temporal_custom_embedded_reference_fft_remains_valid(measured):
    measured['profile']['id'] = 'historical.custom-reference.v1'
    measured['profile']['thresholds']['n_fft'] = 2049
    measured['analysis_conditions']['temporal']['reference_n_fft'] = 2049
    profile = dict(measured['profile'])
    profile.pop('sha256')
    measured['profile']['sha256'] = object_hash(profile)
    reseal(measured)
    validate_result(measured)
