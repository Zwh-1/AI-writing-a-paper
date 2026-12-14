from copy import deepcopy
import pytest
from fastapi import HTTPException
from app import db, documents, security, citation_writing, citation_audit, writing_evidence_quality
from app.citation_sources import source, catalogue
from test_workbench import client,project,section,file
from test_writing_evidence_quality import material


def base(m):return '/api/v1/projects/'+m['pid']+'/citation-planning'

def load(c,m):
    result=c.get(base(m)+'/matrix');assert result.status_code==200,result.text
    return result.json()

def write(c,m,url,body,code=200,method='put'):
    token=load(c,m)['token'];result=c.request(method,base(m)+url,json={'token':token,'reviewer':'测试作者','note':'核对了来源和适用条件',**body})
    assert result.status_code==code,result.text
    return result.json()

def confirm(c,m):
    w=load(c,m);body={'request_key':db.uid(),'gaps_hash':w['gaps_hash'],'empty_sections':w['empty_sections'],'token':w['token']}
    out=write(c,m,'/revisions/confirm',body,method='post');assert out==write(c,m,'/revisions/confirm',body,method='post');return out['id']

def seed(c,m):
    item=c.get(base(m)+'/originals/'+m['ref']).json()['items'][0];item['quote']='模块分层便于维护'
    key=write(c,m,'/claims/new',{'section_id':m['section'],'claim_text':'已有研究如何评价分层？','evidence_type':'literature'})['id']
    data={'claim_id':key,'reference_id':m['ref'],'ranges':[item],'wording':'研究指出模块分层便于维护'}
    return item,key,data

def reviewed(c,m):
    item,key,data=seed(c,m)
    aid=write(c,m,'/assignments/new',data)['id']
    write(c,m,f'/assignments/{aid}/reviews',{'decision':'verified','quotes':[item['quote']]},method='post')
    return confirm(c,m),key,aid


def test_end_to_end_and_rewrite(client,material):
    m=material;pid=m['pid'];sid=m['section'];rid,key,aid=reviewed(client,m)
    ctx={};manifest={'section_id':sid};plan=citation_writing.packet(pid,sid);assert plan['revision_id']==rid
    citation_writing.apply(pid,sid,ctx,manifest,plan)
    assert ctx['references'][0]['id']==m['ref'] and ctx['project_evidence'][0]['payload']['text']=='模块分层便于维护'
    assert citation_audit.audit(pid)['blocked']
    value='研究指出模块分层便于维护'
    intent={'claim_id':'c1','reference_id':m['ref'],'assignment_id':aid,'plan_claim_id':key,'evidence_ids':plan['evidence_ids']}
    raw={'text':value+'。','claim_spans':[{'local_id':'c1','text':value}], 'citation_intents':[intent]}
    result=writing_evidence_quality.compile_paragraph(pid,raw,ctx,manifest)
    assert not result['findings'],result
    intent['assignment_id']='fake';assert not writing_evidence_quality.compile_paragraph(pid,raw,ctx,manifest)['citation_proposals']
    doc={'type':'doc','content':[result['node']]}
    rev=documents.save(security.require_section(sid),doc,None,citation_proposals=result['citation_proposals'])
    row=citation_audit.audit(pid)['occurrences'][0];assert row['links'][0]['decision']=='pending'
    with pytest.raises(HTTPException):citation_audit.freeze(pid,True)
    data={'revision_id':rev['id'],'anchor':row['anchor'],'assignment_id':aid,'text':value,'start':0,'plan_id':rid,'previous':row['links'][0]['previous'],'quotes':['模块分层便于维护']}
    write(client,m,'/occurrences/'+row['id']+'/reviews',data,method='post')
    write(client,m,'/occurrences/'+row['id']+'/reviews',data,409,'post')
    report=citation_audit.freeze(pid,True);assert report['stats']['covered']==1 and not report['blocked']
    assert client.patch('/api/v1/citations/'+row['id'],json={'support':'human_confirmed'}).status_code==409
    doc=deepcopy(doc);doc['content'][0]['content'][0]['text']='所有场景均已通过测试'
    documents.save(security.require_section(sid),doc,rev['id']);assert citation_audit.audit(pid)['blocked']
    with pytest.raises(HTTPException):citation_audit.validate_frozen(pid,{'citation_audit':report})


def test_empty_and_concurrency(client,material):
    m=material;w=load(client,m);confirm(client,m)
    plan=citation_writing.packet(m['pid'],m['section']);assert not plan['reference_ids']
    assert citation_audit.freeze(m['pid'],True)['stats']['ratio'] is None
    write(client,m,'/claims/new',{'token':w['token']},409)
    write(client,m,'/pause',{'paused':True});write(client,m,'/claims/new',{},409)
    write(client,m,'/pause',{'paused':False})


def test_untrusted_evidence_and_locks(client,material):
    m=material;item,key,data=seed(client,m)
    write(client,m,'/assignments/new',{**data,'ranges':[{**item,'quote':'虚构数据'}]},422)
    write(client,m,'/assignments/new',{**data,'reference_id':'another'},422)
    write(client,m,'/assignments/new',{**data,'ranges':[{**item,'hash':'wrong'}]},409)
    aid=write(client,m,'/assignments/new',{**data,'locked':True,'wording':'所有场景都适用'})['id']
    write(client,m,'/assignments/'+aid,data,409)
    write(client,m,f'/assignments/{aid}/reviews',{'decision':'verified','quotes':[item['quote']]},422,'post')
    write(client,m,'/assignments/'+aid,{'unlock':True});write(client,m,'/assignments/'+aid,{**data,'status':'rejected'})
    assert not load(client,m)['valid_ids']


def test_revoke_and_new_parse(client,material):
    m=material;pid=m['pid'];rid,key,aid=reviewed(client,m)
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(m['fid'],))
    with pytest.raises(HTTPException):citation_writing.packet(pid,m['section'])
    assert not load(client,m)['valid_ids']
    assert client.get(base(m)+'/revisions/'+rid).json()['assignments'][aid]['status']=='verified'


def test_card_and_suggestions(client,material):
    m=material;item,key,data=seed(client,m)
    write(client,m,'/cards/'+m['ref'],{'state':'read','fields':{}},422)
    write(client,m,'/cards/'+m['ref'],{'state':'read','fields':{'method':'模块分层'},'ranges':[item]})
    assert client.get(base(m)+'/cards/'+m['ref']).json()['history'][0]['state']=='read'
    result=write(client,m,'/suggestions',{'claim_id':key},method='post');assert result['items'][0]['reference_id']==m['ref'] and not result['external_requests']
    assert not load(client,m)['valid_ids']


def test_no_review_chapter_two_siblings_and_empty_annotation():
    from app.literature_allocation import allocate,annotate
    rows=[{'id':str(i),'metadata':'{}'} for i in range(48)]
    result=allocate([{'id':s,'kind':'system_design'} for s in ['a','b']],rows)
    assert len(result['a'])==len(result['b'])==24 and not set(result['a'])&set(result['b'])
    assert not annotate(rows,{},plan_ids=[])[0]['in_reference_plan']
    assert annotate(rows,{})[0]['in_reference_plan']


def test_cross_chapter_and_active_evidence_invalidation(client,material):
    m=material;pid=m['pid'];other=section(client,pid);rid,key,aid=reviewed(client,m)
    assert not citation_writing.packet(pid,other)['reference_ids']
    claim=write(client,m,'/claims/new',{'section_id':other,'claim_text':'如何设计模块边界？','evidence_type':'literature'})['id']
    first=load(client,m)['assignments'][aid]
    second=write(client,m,'/assignments/new',{'reference_id':m['ref'],'claim_id':claim,'ranges':first['ranges'],'wording':'研究指出模块分层便于维护','conditions':'分层','relation':'partial'})['id']
    write(client,m,f'/assignments/{second}/reviews',{'decision':'verified','quotes':['模块分层便于维护']},method='post')
    confirm(client,m)
    for sid,expected in [(m['section'],aid),(other,second)]:
        plan=citation_writing.packet(pid,sid)
        assert plan['reference_ids']==[m['ref']] and [a['assignment_id'] for a in plan['assignments']]==[expected]
    db.execute("UPDATE evidence_items SET validity='stale' WHERE id=?",(first['evidence_ids'][0],))
    assert aid not in load(client,m)['valid_ids']
    with pytest.raises(HTTPException):citation_writing.packet(pid,m['section'])


def test_empty_plan_filters_discovered_literature(client,material):
    m=material;pid=m['pid'];sid=m['section'];confirm(client,m);ctx=deepcopy(m['context']);ctx['project_evidence']=[{'id':'book','kind':'literature'},{'id':'real','kind':'code_observation'}]
    citation_writing.apply(pid,sid,ctx,{},citation_writing.packet(pid,sid))
    assert not ctx['sources'] and not ctx['references'] and [e['id'] for e in ctx['project_evidence']]==['real']
    ctx['references']=[{'id':'fake'}]
    with pytest.raises(HTTPException):citation_writing.validate_request(ctx)


def test_semantic_limits_and_sentence_anchor():
    from app.citation_plans import risk_issues
    for actual,quote,limit in [('性能提升','两者相关','小样本'),('方法导致结果','方法与结果相关',''),('测量性能','没有测量性能',''),('证据表明','转引证据表明','')]:
        assert risk_issues(actual,[{'quote':quote}],limit)
    text='前一句。 仅限小样本，未发现提高。 '
    assert citation_audit.adjacent_sentence(text,len(text))==('仅限小样本，未发现提高。',5)


def test_counterexample_alone_does_not_discharge_positive_claim(client,material):
    m=material;item,key,data=seed(client,m)
    aid=write(client,m,'/assignments/new',{**data,'relation':'counterexample'})['id']
    write(client,m,f'/assignments/{aid}/reviews',{'decision':'verified','quotes':[item['quote']]},method='post')
    assert any(r['claim_id']==key and r['blocking'] for r in load(client,m)['gaps'])


def test_actual_write_task_uses_plan(client,material,monkeypatch):
    from test_workbench import manual_package
    from app import tasks,provider
    m=material;pid=m['pid'];sid=m['section'];manual_package(client,pid)
    monkeypatch.setenv('PAPER_API_KEY','synthetic-writing-credential')
    cfg=provider.config();cfg['model']='test-model';db.set_setting('provider',cfg)
    rid,key,aid=reviewed(client,m);seen=[]
    def fake(system,user,images=None):
        data=db.loads(user);value='研究指出模块分层便于维护'
        if 'messages' in data:reply={'agent_transport':True,'text':db.dumps({'action':'done','summary':'已经读取原文'}),'tool_calls':[],'message':None,'items':[],'finish':'stop','reported_model':'test-model'}
        elif data.get('operation')=='verify_claim_batch':
            src=data['actual_sources'][0]
            reply={'claim_reviews':[{'claim_id':claim['claim_id'],'support':'supported','source_quotes':[{'source_id':src['id'],'quote':src['text']}]} for claim in data['claims']],'point_reviews':[],'findings':[]}
        elif data.get('operation')=='review_candidate_discourse':reply={'coverage_complete':True,'findings':[],'rule_reviews':[{'rule_id':r['id'],'status':'satisfied','paragraph_indices':[0],'quote':value,'reason':'已核对'} for r in data.get('rule_applications',[])]}
        else:
            seen.append(data);plan=data['citation_plan'];assert plan['revision_id']==rid and '逐篇覆盖' not in system
            intent={'claim_id':'c1','reference_id':m['ref'],'assignment_id':aid,'plan_claim_id':key,'evidence_ids':plan['evidence_ids']}
            reply={'paragraphs':[{'text':value+'。','claim_spans':[{'local_id':'c1','text':value,'evidence_ids':plan['evidence_ids']}],'citation_intents':[intent]}],'missing_materials':[]}
        return {'text':db.dumps(reply),'usage':{'input_tokens':28,'output_tokens':10},'cost':0,'remote_id':db.uid(),'request_hash':db.uid()}
    monkeypatch.setattr(provider,'generate',fake)
    t=client.post(f'/api/v1/sections/{sid}/writing-tasks',json={'base_revision_id':None,'operation':'generate'});assert t.status_code==200,t.text
    tid=t.json()['id'];assert tasks.run_one(tid);row=db.one('SELECT * FROM tasks WHERE id=?',(tid,));assert row['status']=='succeeded',(row['error'],len(seen))
    assert seen and any(n['type']=='citation' for n in documents.nodes(db.loads(row['result'])['document']))



def test_confirmed_plan_blocks_unplanned_literature_in_search_and_read(client,material):
    from app import writing_retrieval
    from app.resource_refs import make
    m=material
    reviewed(client,m)
    outside=file(client,m['pid'],'另一篇未列入本章计划的文献原文。')
    source=db.one('SELECT * FROM sources WHERE file_id=?',(outside['id'],))
    handle=make(m['pid'],'source',source['id'],file_id=outside['id'])
    with pytest.raises(HTTPException) as search_error:
        writing_retrieval.search(m['pid'],m['section'],'未列入计划的文献',channels=['literature'],source_refs=[handle])
    assert search_error.value.status_code==409
    with pytest.raises(HTTPException) as read_error:
        writing_retrieval.read(m['pid'],m['section'],[handle],'未列入计划的文献')
    assert read_error.value.status_code==409


def test_confirmed_empty_plan_blocks_manual_literature_read(client,material):
    from app import writing_retrieval
    from app.resource_refs import make
    m=material
    confirm(client,m)
    source=db.one('SELECT * FROM sources WHERE file_id=?',(m['fid'],))
    handle=make(m['pid'],'source',source['id'],file_id=m['fid'])
    with pytest.raises(HTTPException) as error:
        writing_retrieval.read(m['pid'],m['section'],[handle],'文献内容')
    assert error.value.status_code==409
