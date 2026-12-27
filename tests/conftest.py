from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import numpy as np
import pytest
import soundfile as sf
from audio_quality_lab.analysis import analyze
from audio_quality_lab.store import Store
from audio_quality_lab.util import atomic_json, sha256

@pytest.fixture
def audio(tmp_path):
    def create(name='tone.wav', rate=44100, channels=1, seconds=.25, amplitude=.3, subtype='PCM_16', data=None):
        path=tmp_path/name
        if data is None:
            t=np.arange(int(rate*seconds))/rate
            data=amplitude*np.sin(2*np.pi*440*t)
            if channels==2:
                data=np.column_stack((data,data*.9))
        sf.write(path,data,rate,subtype=subtype)
        return path
    return create

@pytest.fixture
def store(tmp_path):
    return Store(tmp_path/'workspace')

@pytest.fixture
def completed(store,audio):
    def create(name='tone.wav',profile='unknown.v1',**kwargs):
        source=audio(name=name,**kwargs)
        asset=store.import_file(source)
        job=store.new_job(asset['id'],profile)
        result=analyze(store.asset_path(asset['id']),profile)
        result['run_id']=job['id']
        path=store.run_dir(job['id'])/'result.json'
        atomic_json(path,result)
        store.set_job(job['id'],'completed',result_hash=sha256(path))
        return job['id'],result,source
    return create
