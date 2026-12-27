import contextlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from audio_quality_lab.analysis import analyze
from audio_quality_lab.cli import main
from audio_quality_lab.contracts import AnalyzeRequest, DraftRequest, Result, validate_result
from audio_quality_lab.store import Store
from audio_quality_lab.util import LabError, source_fingerprint


def test_engine_fingerprint_and_output_schema(audio):
    result=analyze(audio(),'unknown.v1')
    assert result['engine']['source_sha256']==source_fingerprint()
    assert len(source_fingerprint())==64
    validate_result(result)
    assert Result.model_validate(result).execution=='completed'


@pytest.mark.parametrize('field',['engine','metrics','profile','asset','plots','checks'])
def test_incomplete_result_not_a_success(audio,field):
    result=analyze(audio(),'unknown.v1');del result[field]
    with pytest.raises(LabError,match='RESULT_CONTRACT'):validate_result(result)


def test_result_policy_cannot_hide_warning(audio):
    result=analyze(audio(),'unknown.v1')
    result['findings'].append({'severity':'warn'})
    with pytest.raises(LabError):validate_result(result)


def test_result_profile_and_assessment_identity_enforced(audio):
    result=analyze(audio(),'unknown.v1')
    result['profile']['thresholds']['silence_dbfs']=-50
    with pytest.raises(LabError):validate_result(result)


def test_minimal_forged_pass_is_incomplete(tmp_path):
    p=tmp_path/'fake.json';p.write_text(json.dumps({'schema':'nw.audio-lab.result/v1','execution':'completed','diagnostic_disposition':'no-advisory-findings'}))
    result=CliRunner().invoke(main,['check',str(p)])
    assert result.exit_code==4 and 'INCOMPLETE' in result.output


def test_input_types_are_not_silently_coerced():
    with pytest.raises(ValidationError):DraftRequest(base_revision='1')


def test_future_schema_not_modified(tmp_path):
    root=tmp_path/'future';root.mkdir();db=root/'workspace.sqlite3'
    with contextlib.closing(sqlite3.connect(db)) as c:
        c.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)')
        c.execute("INSERT INTO meta VALUES ('schema','999')")
        c.commit()
    before=db.read_bytes()
    with pytest.raises(LabError,match='Unsupported workspace'):Store(root)
    assert db.read_bytes()==before
    assert sorted(p.name for p in root.iterdir())==['workspace.sqlite3']


def test_concurrent_same_audio_import_is_deduplicated(store,audio):
    path=audio(seconds=1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:store.import_file(path),range(8)))
    assert len({x['id'] for x in results})==1
    assert len(store.assets())==1
    assert list((store.root/'incoming').iterdir())==[]
