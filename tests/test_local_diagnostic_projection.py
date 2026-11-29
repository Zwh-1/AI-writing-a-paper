from copy import deepcopy
import json
import pytest
from fastapi import HTTPException
from app import db,documents,paper_writing
from app.writing_agent.common import digest,blob
from app.local_diagnostic_projection import current,binding,obsolete_mapping
from app.writing_evidence_quality import _asserts_measurement
from test_paper_writing import finish
from test_paper_review_coverage import manuscript,base_manuscript
from test_workbench import client


@pytest.mark.parametrize('text',[
 '源码和断言均不作为用例已运行的证明。',
 '第二章梳理去中心化身份与可验证凭证、零知识证明以及教育数据隐私保护。',
])
def test_static_scope_is_not_an_observed_measurement(text):
 assert not _asserts_measurement(text)
 assert _asserts_measurement(text+'测试已经通过全部用例。')


def fixture_mapping(monkeypatch):
 from app import local_diagnostic_projection as mod
 text='原段讨论设计，另一句不匹配。';finding={'id':'f','kind':'claim_mapping_invalid',
  'method':'deterministic_evidence_contract','claim_id':'c1','paragraph_index':0,
  'message':'主张定位或已读依据无效：主张原句必须在正文中唯一出现；重复原句请提供精确范围'}
 prior={'section_id':'s','document':documents.text_document(text),'writing_quality':{'findings':[finding]}}
 oldnode=prior['document']['content'][0];nid=oldnode['attrs']['nodeId']
 item=deepcopy(prior);item['document']['content'][0]['content']=[{'type':'text','text':'修订后的源码范围说明。'}]
 raw=json.dumps({'paragraphs':[{'text':text,'claim_spans':[{'local_id':'c1','text':'未出现的原句。'}]}]}).encode()
 import hashlib
 identity=hashlib.sha256(raw).hexdigest()
 monkeypatch.setattr(mod.db,'one',lambda *a,**k:{'status':'completed','manifest':json.dumps({'section_id':'s','output_blob':identity})})
 class Object:
  def read_bytes(self):return raw
 monkeypatch.setattr(mod.security,'safe_object',lambda value:Object())
 monkeypatch.setattr(mod,'predecessors',lambda output:[prior])
 return mod,{'id':'task','project_id':'project'}, {'paper_sections':[item]},prior,raw


@pytest.mark.parametrize('mode',['valid','unchanged','mapped','wrong_finding','wrong_archive','wrong_run_state'])
def test_only_exact_replaced_failed_annotation_can_be_retired(monkeypatch,mode):
 mod,task,output,prior,raw=fixture_mapping(monkeypatch);item=output['paper_sections'][0]
 if mode=='unchanged':item['document']=deepcopy(prior['document'])
 if mode=='mapped':item['document']['content'][0]['attrs']['claimEvidence']=[{'local_id':'c1'}]
 if mode=='wrong_archive':monkeypatch.setattr(mod,'predecessors',lambda output:[])
 if mode=='wrong_run_state':monkeypatch.setattr(mod.db,'one',lambda *a,**k:{'status':'outcome_unknown'})
 before=deepcopy(output)
 if mode!='valid':
  with pytest.raises(HTTPException):obsolete_mapping(task,output,'run','other' if mode=='wrong_finding' else 'f')
 else:
  receipt=obsolete_mapping(task,output,'run','f')
  assert receipt['source_support_granted'] is False and receipt['new_model_requests']==0
  output['local_diagnostic_projections']=[receipt]
  result,_=current(output);assert result['s']==[]
  item['document']['content'][0]['content'][0]['text']+='再次修改'
  result,_=current(output);assert result['s']==prior['writing_quality']['findings']
 assert before['paper_sections'][0]['writing_quality']==item['writing_quality']


def test_projection_never_reclassifies_a_model_blocker_or_an_actual_result():
 for method,text in [('model_assisted','这些记录不说明其已运行通过。'),
                     ('deterministic_evidence_contract','测试已经通过全部用例。')]:
  finding={'id':'f','kind':'result_evidence_level','method':method,'text':text,'severity':'blocker'}
  item={'section_id':'s','document':documents.text_document(text),'text':text,'manifest':{},
        'writing_quality':{'findings':[finding]}}
  output={'paper_sections':[item]};before=deepcopy(output)
  result,receipt=current(output)
  assert result['s']==[finding] and not receipt and output==before


def test_native_classification_projection_preserves_hash_review_and_ledger(manuscript):
 env=manuscript;tid,output=finish(env)
 item=next(s for s in output['paper_sections'] if s['kind']=='introduction')
 text='这些记录不说明其已在运行环境中通过测试。'
 item.update(document=documents.text_document(text),text=text)
 item['writing_quality']={'findings':[{'id':'old','kind':'result_evidence_level',
  'method':'deterministic_evidence_contract','text':text}], 'semantic':{'findings':['keep']}}
 output['paper_hash']=paper_writing.paper_hash(output)
 known={'id':'semantic','severity':'blocker','kind':'argument','message':'真实阻断'}
 output['whole_paper_review']={'paper_hash':output['paper_hash'],'status':'completed',
  'coverage_complete':True,'findings':[known]}
 paper_writing.checkpoint(tid,output);before=deepcopy(output);ledger=db.rows('SELECT * FROM generation_runs')
 result=env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/refresh-local-checks',
  json={'paper_hash':output['paper_hash'],'classification_only':True})
 assert result.status_code==200,result.text
 saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
 assert saved['paper_hash']==before['paper_hash'] and saved['paper_sections']==before['paper_sections']
 assert saved['whole_paper_review']==before['whole_paper_review'] and result.json()['local_error_count']>=1
 assert db.rows('SELECT * FROM generation_runs')==ledger
