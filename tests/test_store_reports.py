import json
import zipfile
from pathlib import Path
import pytest
from audio_quality_lab.comparison import compare
from audio_quality_lab.reports import export_bundle,verify_bundle
from audio_quality_lab.store import WorkspaceLease,Store
from audio_quality_lab.util import LabError,sha256,read_json


def test_copy_dedup_and_source_preservation(store,audio):
    source=audio();before=source.read_bytes()
    a=store.import_file(source);b=store.import_file(source)
    assert a['id']==b['id'] and len(store.assets())==1
    assert source.read_bytes()==before
    assert store.asset_path(a['id'])!=source
    assert sha256(store.asset_path(a['id']))==a['id']

@pytest.mark.parametrize('id',['../private','a'*63,'A'*64,'/etc/passwd'])
def test_asset_path_rejects_untrusted_identity(store,id):
    with pytest.raises(LabError):store.asset_path(id)


def test_lease_exclusive_and_reusable(tmp_path):
    root=tmp_path/'lease'
    with WorkspaceLease(root):
        with pytest.raises(LabError,match='WORKSPACE_IN_USE'):
            with WorkspaceLease(root):pass
    with WorkspaceLease(root):pass


def review(verdict='NO-GO',notes='private listening note',**kwargs):
    return dict(verdict=verdict,notes=notes,analysis_exposed=True,listening_condition='original-level',
                start_seconds=None,end_seconds=None,supersedes=None,**kwargs)


def test_reviews_append_bound_to_hash(store,completed):
    run,result,_=completed()
    a=store.add_review(run,review())
    b=review('GO');b['supersedes']=a['id']
    store.add_review(run,b)
    history=store.reviews(run)
    assert len(history)==2 and history[0]['verdict']=='NO-GO'
    assert history[1]['supersedes']==history[0]['id']
    assert all(r['asset_sha256']==result['asset']['sha256'] for r in history)
    assert store.result(run)['human_acceptance']=='not-reviewed'


def test_review_interval_and_superseding_identity(store,completed):
    run,_,_=completed()
    body=review();body['end_seconds']=100;body['start_seconds']=0
    with pytest.raises(LabError):store.add_review(run,body)
    body=review();body['supersedes']='0'*32
    with pytest.raises(LabError):store.add_review(run,body)


def test_draft_compare_and_swap_and_review_tombstone(store,completed):
    run,_,_=completed()
    d=store.draft(run);assert d['revision']==0
    d=store.draft(run,{'notes':'retain this','verdict':'NO-GO','base_revision':0})
    assert d['revision']==1
    with pytest.raises(LabError,match='REVISION_CONFLICT'):
        store.draft(run,{'notes':'stale','verdict':'GO','base_revision':0})
    assert store.draft(run)['notes']=='retain this'
    store.add_review(run,review(draft_revision=1))
    assert store.draft(run)['revision']==2 and store.draft(run)['notes']==''
    with pytest.raises(LabError):store.draft(run,{'notes':'stale','verdict':'GO','base_revision':1})


def test_result_tampering_detected(store,completed):
    run,_,_=completed();path=store.run_dir(run)/'result.json'
    path.write_text('{}')
    with pytest.raises(LabError,match='RESULT_INTEGRITY'):store.result(run)


def test_original_tampering_detected(store,completed,tmp_path):
    run,result,source=completed()
    target=store.asset_path(result['asset']['sha256']);target.chmod(0o644);target.write_bytes(b'corrupted')
    with pytest.raises(LabError,match='AUDIO_INTEGRITY'):export_bundle(store,run,tmp_path/'report.zip',include_audio=True)
    with pytest.raises(LabError,match='integrity'):store.import_file(source)


def test_private_report_default_and_manifest(store,completed,tmp_path):
    run,result,_=completed();store.add_review(run,review())
    path=export_bundle(store,run,tmp_path/'report.zip')
    assert verify_bundle(path)['status']=='PASS'
    with zipfile.ZipFile(path) as z:
        assert 'audio.wav' not in z.namelist()
        assert b'private listening note' not in z.read('reviews.json')
        assert b'private listening note' not in z.read('report.html')
        assert b'<script' not in z.read('report.html')
        assert z.read('spectrogram.png').startswith(b'\x89PNG')
        assert json.loads(z.read('result.json'))['asset']['sha256']==result['asset']['sha256']
    before=sha256(path)
    with pytest.raises(LabError,match='EXPORT_EXISTS'):export_bundle(store,run,path)
    assert sha256(path)==before


def test_explicit_audio_notes_export(store,completed,tmp_path):
    run,result,source=completed();store.add_review(run,review(notes='<script>alert(1)</script>'))
    path=export_bundle(store,run,tmp_path/'included.zip',include_audio=True,include_notes=True)
    with zipfile.ZipFile(path) as z:
        assert z.read('audio.wav')==source.read_bytes()
        assert b'&lt;script&gt;' in z.read('report.html')
        assert b'<script>alert' not in z.read('report.html')
    assert verify_bundle(path)['members_verified']==9


def test_manifest_tampering_fails(store,completed,tmp_path):
    run,_,_=completed();path=export_bundle(store,run,tmp_path/'good.zip')
    bad=tmp_path/'bad.zip'
    with zipfile.ZipFile(path) as src,zipfile.ZipFile(bad,'w') as dst:
        for name in src.namelist():dst.writestr(name,b'changed' if name=='result.json' else src.read(name))
    with pytest.raises(LabError):verify_bundle(bad)

def raw_member_zip(path, name):
    # ZipInfo also normalizes names when writing on Windows. Replace equal-length
    # local/central filename bytes so the fixture truly contains the raw path.
    encoded = name.encode('ascii')
    placeholder = b'x' * len(encoded)
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr(placeholder.decode('ascii'), 'bad')
        z.writestr('manifest.json', '{}')
    raw = path.read_bytes()
    assert raw.count(placeholder) == 2
    raw = raw.replace(placeholder, encoded)
    assert raw.count(encoded) == 2
    path.write_bytes(raw)
    with zipfile.ZipFile(path) as z:
        assert z.infolist()[0].orig_filename == name


@pytest.mark.parametrize('name',['../outside','C:/outside','/absolute','a\\b','report.html\0hidden'])
def test_zip_slip_rejected(tmp_path,name):
    path=tmp_path/'bad.zip'
    raw_member_zip(path, name)
    with pytest.raises(LabError,match='Unsafe'):verify_bundle(path)


def test_zip_forward_slash_member_is_not_an_unsafe_path(tmp_path):
    path = tmp_path/'safe-path-invalid-manifest.zip'
    raw_member_zip(path, 'a/b')
    with pytest.raises(LabError, match='Unsupported bundle manifest'):
        verify_bundle(path)


def test_comparison_is_descriptive_with_attenuation(store,completed):
    a,_,_=completed(name='a.wav',amplitude=.1);b,_,_=completed(name='b.wav',amplitude=.4)
    record=compare(store,a,b)
    assert record['quality_ranking'] is None and record['same_profile']
    assert record['audition_gains'][0]==pytest.approx(1)
    assert record['audition_gains'][1]==pytest.approx(.25,abs=.001)


def test_blind_mappings_are_private_and_key_bound(store,completed):
    a,_,_=completed(name='a.wav',amplitude=.1);b,_,_=completed(name='b.wav',amplitude=.4)
    public=store.create_blind(a,b)
    assert set(public)=={'id','key'}
    with pytest.raises(LabError):store.blind(public['id'],'wrong')
    session=store.blind(public['id'],public['key'])
    assert {session['a'],session['b']}=={a,b}
    receipt=store.blind_review(public['id'],public['key'],{'preference':'BOTH-NO-GO','notes':'test','listening_condition':'original-level'})
    assert a not in json.dumps(receipt) and b not in json.dumps(receipt)


def test_identical_audio_not_valid_blind_pair(store,completed):
    a,_,source=completed();asset=store.import_file(source)
    with pytest.raises(LabError):store.create_blind(a,a)


def test_recovery_does_not_claim_completion_or_replay(store,completed):
    run,_,_=completed();store.set_job(run,'running');store.recover_jobs()
    assert store.job(run)['status']=='interrupted'
    with pytest.raises(LabError):store.result(run)


def test_bounded_json_rejects_duplicate_and_nonfinite(tmp_path):
    p=tmp_path/'a.json'
    for data in ['{"x":1,"x":2}','{"x":NaN}']:
        p.write_text(data)
        with pytest.raises(LabError):read_json(p)
