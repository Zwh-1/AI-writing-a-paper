from copy import deepcopy
import pytest
from fastapi import HTTPException
from app import tasks,writing_live,writing_flow,resource_refs,writing_task_pipeline as pipeline


def fixture(monkeypatch):
    task={'id':'task','project_id':'project','kind':'write_paper'}
    manifest={'live_input_versions':{'knowledge_heads':[{'file_id':'new','parse_id':'old'}]},
              'evidence_versions':{'code':'v'}}
    calls=[]
    monkeypatch.setattr(resource_refs,'source_files',lambda *args:{'original'})
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',lambda pid,m:calls.append(('source',deepcopy(m))))
    monkeypatch.setattr(tasks,'_validate_model_presend',lambda t,m:calls.append(('presend',deepcopy(m))))
    def sync(pid,context,m):m.update(knowledge_unit_versions={'new-unit':'actual-hash'},file_ids=['new','original'])
    monkeypatch.setattr(writing_flow,'sync_manifest',sync)
    monkeypatch.setattr(writing_live,'versions',lambda *args:{'knowledge_heads':[{'file_id':'new','parse_id':'current'}]})
    monkeypatch.setattr(writing_live,'validate',lambda pid,m,*args:calls.append(('live',deepcopy(m))))
    return task,manifest,calls


def test_newly_prepared_material_is_frozen_after_content_validation(monkeypatch):
    task,manifest,calls=fixture(monkeypatch);old=deepcopy(manifest)
    value=pipeline.freeze_prepared_inputs(task,{},manifest)
    assert [name for name,m in calls]==['source','presend','source','live']
    assert calls[1][1]['file_ids']==['original']
    assert calls[2][1]['knowledge_unit_versions']=={'new-unit':'actual-hash'}
    assert calls[3][1]['file_ids']==['original']
    assert value['live_input_versions']['knowledge_heads'][0]['parse_id']=='current'
    assert manifest==old


@pytest.mark.parametrize('gate',['cached','newly_read'])
def test_content_or_permission_failure_cannot_be_rebased(monkeypatch,gate):
    task,manifest,calls=fixture(monkeypatch)
    def deny(pid,m):
        if gate=='cached' or m.get('knowledge_unit_versions'):
            raise HTTPException(403,'original revoked')
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',deny)
    monkeypatch.setattr(writing_live,'versions',lambda *args:pytest.fail('revoked original must not get a new envelope'))
    with pytest.raises(HTTPException):pipeline.freeze_prepared_inputs(task,{},manifest)
