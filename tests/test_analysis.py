import json
import struct
import numpy as np
import pytest
import soundfile as sf
from audio_quality_lab.analysis import analyze
from audio_quality_lab.fixtures import generate
from audio_quality_lab.profiles import profiles, resolve
from audio_quality_lab.util import LabError, sha256
from audio_quality_lab.wav import inspect_wav

@pytest.mark.parametrize('rate',[8000,16000,22050,44100,48000,96000])
@pytest.mark.parametrize('channels',[1,2])
def test_rates_channels(audio,rate,channels):
    path=audio(rate=rate,channels=channels)
    info=inspect_wav(path)
    assert info['sample_rate']==rate and info['channels']==channels

@pytest.mark.parametrize('subtype',['PCM_16','PCM_24','PCM_32','FLOAT'])
def test_supported_encodings(audio,subtype):
    path=audio(subtype=subtype)
    result=analyze(path,'unknown.v1')
    assert result['execution']=='completed'
    assert result['asset']['sha256']==sha256(path)
    assert result['metrics']['rms']==pytest.approx(.3/np.sqrt(2),abs=2e-5)
    assert result['metrics']['sample_peak']==pytest.approx(.3,abs=4e-5)
    assert result['metrics']['loudness_lufs'] is None
    json.dumps(result,allow_nan=False)

@pytest.mark.parametrize('profile',[p['id'] for p in profiles()])
def test_profiles_route_without_artistic_score(audio,profile):
    result=analyze(audio(),profile)
    assert result['human_acceptance']=='not-reviewed'
    assert result['delivery_compliance']=='not-assessed'
    assert 'quality_score' not in result
    checks={x['id']:x['status'] for x in result['checks']}
    family=resolve(profile)['family']
    if family!='speech':assert checks['speech-boundaries']=='not-applicable'
    if family!='music':assert checks['onset-description']=='not-applicable'
    if resolve(profile)['character']!='naturalistic' or family!='music':
        assert checks['repeated-tonal-sweeps']=='not-applicable'

def test_silence_has_null_db_not_false_zero(audio):
    result=analyze(audio(amplitude=0),'unknown.v1')
    assert result['metrics']['rms_dbfs'] is None
    assert result['diagnostic_disposition']=='review-required'
    assert result['technical_eligibility']=='eligible-for-listening'
    assert any(x['code']=='effectively_silent' for x in result['findings'])

@pytest.mark.parametrize('value',[float('nan'),float('inf'),float('-inf')])
def test_nonfinite_refused(audio,value):
    x=np.zeros(4410);x[100]=value
    with pytest.raises(LabError,match='NONFINITE'):
        analyze(audio(subtype='FLOAT',data=x),'unknown.v1')

def test_overrange_is_not_artistic_verdict(audio):
    result=analyze(audio(amplitude=1.2,subtype='FLOAT'),'unknown.v1')
    assert result['technical_eligibility']=='ineligible'
    assert result['human_acceptance']=='not-reviewed'

def test_dc_offset_detected(audio):
    result=analyze(audio(data=np.ones(4410)*.1),'unknown.v1')
    assert any(f['code']=='dc_offset' for f in result['findings'])

def test_antiphase_preserves_spectral_energy(audio):
    t=np.arange(44100)/44100;x=.2*np.sin(2*np.pi*1000*t)
    result=analyze(audio(data=np.column_stack((x,-x))),'music.synthetic.v1')
    assert result['metrics']['mono_fold_rms_ratio']<.001
    assert result['metrics']['left_right_correlation']==pytest.approx(-1,abs=1e-6)
    assert any(f['code']=='mono_cancellation' for f in result['findings'])
    assert np.median([r[1] for r in result['plots']['features']['values'] if r[1] is not None])>900

def test_gain_and_polarity_properties(audio):
    a=analyze(audio(name='a.wav',amplitude=.2,subtype='FLOAT'),'unknown.v1')
    b=analyze(audio(name='b.wav',amplitude=-.1,subtype='FLOAT'),'unknown.v1')
    assert a['metrics']['rms_dbfs']-b['metrics']['rms_dbfs']==pytest.approx(6.0206,abs=.002)
    assert a['metrics']['crest_factor_db']==pytest.approx(b['metrics']['crest_factor_db'],abs=.002)

def test_laser_fixture_and_intent_counterexample(tmp_path):
    items=generate(tmp_path/'controls')
    path=items[1]['path']
    natural=analyze(path,'music.trap.mix.v1')
    intentional=analyze(path,'sfx.synthetic.v1')
    assert natural['metrics']['tonal_sweep_count']>=3
    assert any(f['code']=='repeated_tonal_sweep' for f in natural['findings'])
    assert not any(f['code']=='repeated_tonal_sweep' for f in intentional['findings'])
    assert natural['asset']['sha256']==intentional['asset']['sha256']

def test_unknown_profile_refused(audio):
    with pytest.raises(LabError,match='Unknown profile'):analyze(audio(),'made-up')

def test_source_unchanged(audio):
    path=audio();before=path.read_bytes();analyze(path,'unknown.v1');assert path.read_bytes()==before

def test_tiny_signal_insufficient_window(audio):
    result=analyze(audio(data=np.array([0,.1,0,-.1])),'speech.narration.v1')
    assert any(c['id']=='spectral-features' and c['status']=='insufficient-input' for c in result['checks'])

def test_long_signal_discloses_spectral_gaps(audio):
    result=analyze(audio(seconds=100,rate=48000),'unknown.v1')
    assert result['analysis_conditions']['spectral_coverage']=='sampled-windows-with-gaps'
    assert result['analysis_conditions']['spectral_window_count']<=1801

@pytest.mark.parametrize('kind',['truncated','extra','wrong-magic','bad-align','duplicate-data'])
def test_bad_wav_rejected(audio,kind):
    path=audio();data=bytearray(path.read_bytes())
    if kind=='truncated':data=data[:-3]
    elif kind=='extra':data+=b'extra'
    elif kind=='wrong-magic':data[0:4]=b'RF64'
    elif kind=='bad-align':data[32:34]=struct.pack('<H',8)
    elif kind=='duplicate-data':
        data+=b'data'+struct.pack('<I',2)+b'\0\0';data[4:8]=struct.pack('<I',len(data)-8)
    path.write_bytes(data)
    with pytest.raises(LabError):inspect_wav(path)

@pytest.mark.parametrize('kwargs',[{'channels':1,'rate':4000},{'channels':1,'subtype':'PCM_U8'},{'data':np.zeros((4000,3))}])
def test_unsupported_audio(audio,kwargs):
    with pytest.raises(LabError):inspect_wav(audio(**kwargs))
