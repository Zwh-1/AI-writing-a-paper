"""Replay actual local Surya inference through current adoption contracts."""
import importlib.util,json,os
from pathlib import Path
import pytest
from test_workbench import client,project
from app import db,parsers,parsing_service as ps,model_install,security
ARTIFACTS=os.environ.get('PAPER_SURYA_LITERATURE_ARTIFACTS')
pytestmark=pytest.mark.skipif(not ARTIFACTS,reason='Explicit local inference artifact path required')

@pytest.mark.parametrize('number,job,kind',[(4,'6af4b237fcfc415a8bdea5902b4de2a7','table'),(23,'a7199dd803cc4eee801094464a2da3cf','figure')])
def test_actual_local_inference_replay_and_adoption(client,monkeypatch,tmp_path,number,job,kind):
    monkeypatch.setattr(model_install,'status',lambda *a,**k:{'ready':False})
    root=Path(__file__).resolve().parents[1];artifacts=Path(ARTIFACTS);jobdir=root/'.runtime'/'surya-jobs'/job
    monkeypatch.setenv('SURYA_DATA_ROOT',str(tmp_path/'service'))
    spec=importlib.util.spec_from_file_location('surya_actual_replay',root/'services'/'surya_service.py');service=importlib.util.module_from_spec(spec);spec.loader.exec_module(service)
    def raw(tool):
        value=json.loads((jobdir/tool/'document'/'results.json').read_text(encoding='utf8'));return next(iter(value.values()))
    blocks=service.normalize_results(raw('surya_layout'),raw('surya_ocr'))
    pid=project(client);f,_=parsers.register_file(pid,'surya-actual.pdf',(jobdir/'document.pdf').read_bytes());parsers.parse_file(f['id'],native_only=True)
    task={'id':'replay-'+job,'project_id':pid};result=ps.save_result(task,f,'surya-local',{'blocks':blocks},None)
    payload=json.loads(security.safe_object(result['data']['blob_sha256']).read_bytes())
    assert payload['coverage']['complete'] and len(payload['blocks'])>2
    assert any(b['type']==kind for b in payload['blocks']),[b['type'] for b in result['blocks']]
    adopted=ps.adopt(pid,result['id'],result['revision'])
    units=db.rows('select * from knowledge_units where parse_id=?',(adopted['parse_id'],))
    assert units and all(db.loads(u['locator']).get('page')==1 for u in units)
    (artifacts/(str(number)+'-current-normalized.json')).write_text(json.dumps({'coverage':payload['coverage'],'blocks':payload['blocks'],'parse_id':adopted['parse_id'],'machine_only':True},ensure_ascii=False,indent=2),encoding='utf8')
