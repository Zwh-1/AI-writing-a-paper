from copy import deepcopy
from datetime import datetime,timezone
import pytest
from fastapi import HTTPException
from test_workbench import client,project  # noqa: F401
from test_expense_evidence import configured,seed
from test_manuscript_expense_ack import actual
from app import db,documents,paper_writing,security,provider_identity
from app.paper_stream_recovery import recover
from app.writing_agent.common import blob,digest


@pytest.fixture
def received(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);tid=db.uid();stamp=db.now()
    doc=documents.normalize(documents.text_document('中文正文32。\n关键词：测试'))
    source={'section_id':'cn','kind':'abstract','document':doc,'text':documents.plain(doc),'manifest':{}}
    out={'paper_sections':[source],'complete':False}
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,result,status,attempt,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (tid,pid,'write_paper',db.dumps({'budget_limit':20}),db.dumps(out),'failed',1,stamp,stamp))
    binding={'task_id':tid,'source_section_id':'cn','source_text_hash':digest(source['text'])}
    rid=seed(pid,cfg,status='outcome_unknown',extra={**actual(cfg),'section_id':'en','paper_translation':binding,'base_revision_id':None})
    db.execute('UPDATE generation_runs SET task_id=? WHERE id=?',(tid,rid))
    other=seed(pid,cfg,status='outcome_unknown',extra=actual(cfg))
    db.execute("UPDATE tasks SET status='succeeded' WHERE project_id=? AND status='queued'",(pid,))
    wire={'path':'/v1/chat/completions','body':{'model':cfg['model'],'stream':True,'messages':[{'role':'user','content':source['text']}]}}
    prepared={**wire,'wire_hash':digest(wire)};pb=blob(prepared)
    terminal={'terminal_status':'stop','remote_id':'actual-response','event':{'id':'actual-response','choices':[{'finish_reason':'stop'}]},
              'raw_usage':{'prompt_tokens':100,'completion_tokens':5}}
    tb=blob(terminal);intent=db.uid();attempt=db.uid()
    db.execute('INSERT INTO request_intents VALUES(?,?,?,?,?,?,?,?,?,?)',(intent,pid,tid,rid,1,'write_paper','hash','outcome_unknown',stamp,stamp))
    db.execute('INSERT INTO request_intent_runs VALUES(?,?)',(intent,rid))
    run=db.one('SELECT * FROM generation_runs WHERE id=?',(rid,));identity=provider_identity.effective(run)['effective']
    db.execute('INSERT INTO provider_attempts(id,intent_id,ordinal,state,identity,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
               (attempt,intent,1,'outcome_unknown',db.dumps(identity),stamp,stamp))
    db.execute('INSERT INTO provider_attempt_details(attempt_id,project_id,task_id,prepared_blob,prepared_hash,terminal_blob,terminal_hash,last_transport_activity_at) VALUES(?,?,?,?,?,?,?,?)',
               (attempt,pid,tid,pb,pb,tb,tb,datetime.now(timezone.utc).timestamp()+1))
    db.execute('INSERT INTO request_execution_events(intent_id,attempt_id,event_type,detail,created_at) VALUES(?,?,?,?,?)',
               (intent,attempt,'response_received',db.dumps({'http_status':200,'provider_request_id':'actual-http-id'}),stamp))
    text='{"paragraphs":[{"text":"English32."}],"missing_materials":[],"notes":""}'
    for seq,part in enumerate((text[:30],text[30:]),1):
        db.execute('INSERT INTO stream_chunks VALUES(?,?,?,?,?)',(rid,seq,part,'upstream_delta',stamp))
    monkeypatch.setattr(security,'require_section',lambda sid:{'id':'en','project_id':pid,'kind':'abstract_en','current_revision_id':None})
    monkeypatch.setattr(paper_writing,'validate_request',lambda task:None)
    return pid,tid,rid,other,attempt,out,terminal


def test_known_terminal_and_original_fragments_recover_without_releasing_other_unknowns(received):
    pid,tid,rid,other,attempt,out,_=received
    old=db.one('SELECT * FROM generation_runs WHERE id=?',(rid,));unrelated=db.one('SELECT * FROM generation_runs WHERE id=?',(other,))
    result=recover(pid,tid,{'run_id':rid,'checkpoint_hash':paper_writing.paper_hash(out)})
    assert result['recovered'] and result['model_requests_sent']==0 and result['fee_settlement'] is False
    current=db.one('SELECT * FROM generation_runs WHERE id=?',(rid,));meta=db.loads(current['manifest'])
    assert current['status']=='completed' and current['remote_id']=='actual-response' and current['cost']==pytest.approx(.00012)
    assert current['reserved']==old['reserved'] and db.one('SELECT * FROM generation_runs WHERE id=?',(other,))==unrelated
    assert meta['response_evidence']['provider_request_id']=='actual-http-id'
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])['recovered_translation_run_ids']=={'en':rid}
    assert db.one('SELECT status FROM tasks WHERE id=?',(tid,))['status']=='incomplete'
    assert recover(pid,tid,{'run_id':rid,'checkpoint_hash':'unused-on-idempotent-replay'})['idempotent']


@pytest.mark.parametrize('mode',['no_terminal','bad_hash','gap','incomplete','usage_missing','source_changed','identity_changed','checkpoint_changed'])
def test_partial_ambiguous_or_stale_streams_cannot_be_promoted(received,mode):
    pid,tid,rid,other,attempt,out,terminal=received
    expected=paper_writing.paper_hash(out)
    if mode=='no_terminal':db.execute('UPDATE provider_attempt_details SET terminal_blob=NULL WHERE attempt_id=?',(attempt,))
    elif mode=='bad_hash':db.execute('UPDATE provider_attempt_details SET prepared_hash=? WHERE attempt_id=?',('wrong',attempt))
    elif mode=='gap':db.execute('DELETE FROM stream_chunks WHERE run_id=? AND seq=1',(rid,))
    elif mode in ('incomplete','usage_missing'):
        if mode=='incomplete':terminal['terminal_status']='length'
        else:terminal['raw_usage']={}
        identity=blob(terminal);db.execute('UPDATE provider_attempt_details SET terminal_blob=?,terminal_hash=? WHERE attempt_id=?',(identity,identity,attempt))
    elif mode=='source_changed':
        out=deepcopy(out);out['paper_sections'][0]['text']+='修改';db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(out),tid));expected=paper_writing.paper_hash(out)
    elif mode=='identity_changed':db.execute('UPDATE provider_attempts SET identity=? WHERE id=?',(db.dumps({'model':'other'}),attempt))
    else:expected='wrong'
    before=db.rows('SELECT * FROM generation_runs')
    with pytest.raises(HTTPException):recover(pid,tid,{'run_id':rid,'checkpoint_hash':expected})
    assert db.rows('SELECT * FROM generation_runs')==before


def test_returned_keyword_field_is_promoted_losslessly_instead_of_silently_ignored():
    source={'document':documents.text_document('正文。\n关键词：代币')}
    original={'paragraphs':[{'text':'Body.','keywords':'token'}],'missing_materials':[],'notes':'original note'}
    before=deepcopy(original);data,changes=paper_writing.translation_data(original,source)
    assert original==before and [p['text'] for p in data['paragraphs']]==['Body.','Keywords: token']
    assert changes[0]['text_unchanged'] and data['notes']=='original note'


def test_unrequested_keywords_and_undefined_translation_fields_are_not_silently_adopted():
    with pytest.raises(ValueError):paper_writing.translation_data({'paragraphs':[{'text':'Body.','keywords':'new'}]},
                                                                {'document':documents.text_document('正文。')})
    with pytest.raises(ValueError):paper_writing.translation_data({'paragraphs':[{'text':'Body.','unknown_fact':'new'}]},
                                                                {'document':documents.text_document('正文。')})
