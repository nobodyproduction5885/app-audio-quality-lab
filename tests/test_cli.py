import json
from click.testing import CliRunner
from audio_quality_lab.cli import main


def test_cli_inspect_verify_and_refuse_overwrite(audio,tmp_path):
    runner=CliRunner();source=audio();out=tmp_path/'report'
    result=runner.invoke(main,['inspect',str(source),'--profile','unknown.v1','--out',str(out)])
    assert result.exit_code==0,result.output
    assert (out/'report.zip').is_file()
    verify=runner.invoke(main,['verify',str(out/'report.zip')])
    assert verify.exit_code==0 and json.loads(verify.output)['status']=='PASS'
    second=runner.invoke(main,['inspect',str(source),'--out',str(out)])
    assert second.exit_code!=0 and 'already exists' in second.output
    policy=runner.invoke(main,['check',str(out/'result.json')])
    assert policy.exit_code==0
    assert 'artistic acceptance is independent' in policy.output


def test_fixture_batch_and_existing_refusal(tmp_path):
    runner=CliRunner();dest=tmp_path/'fixtures'
    result=runner.invoke(main,['make-fixtures','--out',str(dest)])
    assert result.exit_code==0,result.output
    assert 'NOT a voice' in result.output
    assert len(json.loads((dest/'batch.json').read_text())['items'])==6
    assert runner.invoke(main,['make-fixtures','--out',str(dest)]).exit_code!=0


def test_invalid_batch_fails_before_output(tmp_path):
    p=tmp_path/'batch.json';p.write_text('{"schema":"nw.audio-lab.batch/v1","items":[{"path":"missing.wav","profile_id":"unknown.v1"}]}')
    out=tmp_path/'not-created'
    r=CliRunner().invoke(main,['batch',str(p),'--out',str(out)])
    assert r.exit_code!=0 and not out.exists()


def test_doctor_read_only():
    r=CliRunner().invoke(main,['doctor'])
    assert r.exit_code==0 and json.loads(r.output)['network_required_at_runtime'] is False
