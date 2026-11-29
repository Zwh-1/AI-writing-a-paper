import pytest
from app import reading_context,db
from app.writing_agent import evidence,repository


def test_code_delivery_checks_exact_range_permissions_and_real_wire(monkeypatch):
    receipt={'id':'code-receipt','snapshot_id':'snapshot','evidence_id':'evidence',
        'relative_path':'source.ts','line_start':1,'line_end':2,'char_start':0,'char_end':8,
        'file_sha256':'file-hash','permission_stamp':'permission'}
    monkeypatch.setattr(db,'one',lambda *args:{'target_snapshot_id':'snapshot'})
    monkeypatch.setattr(evidence,'get',lambda *args,**kwargs:{'version_current':True,'validity':'current','payload':{'text':'原始源码范围。'}})
    monkeypatch.setattr(evidence,'permission_stamp',lambda *args:'permission')
    raw={'text':'原始源码范围。','file_sha256':'file-hash','char_start':0,'char_end':8}
    monkeypatch.setattr(repository,'read',lambda *args,**kwargs:raw)
    value=reading_context._project_reading_delivery('project',receipt,['原始源码范围。'])
    assert value['receipt_kind']=='project_code_range' and value['passages'][0]['provided_to_model']
    assert not reading_context._project_reading_delivery('project',receipt,['仅有搜索摘要'])['passages'][0]['provided_to_model']
    raw['file_sha256']='changed'
    with pytest.raises(ValueError,match='内容或范围'):reading_context._project_reading_delivery('project',receipt,[])
    raw['file_sha256']='file-hash'
    monkeypatch.setattr(evidence,'permission_stamp',lambda *args:'revoked')
    with pytest.raises(ValueError,match='权限'):reading_context._project_reading_delivery('project',receipt,[])
