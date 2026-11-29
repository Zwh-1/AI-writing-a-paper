"""Question reading, material work queues and strict-but-usable revision patches."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project,section,file
from app import db,documents,security,knowledge_units as units
from app import document_preparation,question_materials,writing_revision_patch as patches
from app import writing_material_requests as requests,writing_flow


def long_paper(client):
    pid=project(client);sid=section(client,pid)
    parts=['研究问题是凭证验证的边界。','研究方法采用单用户案例分析。',
        '适用条件仅为单用户和模拟数据。','实验结果仅说明当前样例正确。','研究局限是不支持多用户并发结论。']
    parts += [('附录材料不证明本项目成果。'*25)+str(n) for n in range(30)]
    original=file(client,pid,'\n\n'.join(parts));parsed=units.build(pid,original['id'])
    return pid,sid,original,parsed


def test_large_document_reads_question_and_distant_conditions_without_clipping(client,monkeypatch):
    pid,sid,original,parsed=long_paper(client)
    old_get=units.get;seen=[]
    def counted(*args,**kwargs):seen.append(args[1]);return old_get(*args,**kwargs)
    monkeypatch.setattr(units,'get',counted)
    context=document_preparation.prepare(pid,'凭证验证',sid,max_chars=900,
        findings={'items':[{'file_id':original['id'],'name':original['name'],
            'knowledge_unit_id':parsed['units'][0]['id']}]})
    body=''.join(row['text'] for row in context['knowledge_units'])
    assert all(word in body for word in ('研究方法','适用条件','实验结果','研究局限'))
    assert len(body)<=900 and len(set(seen))<len(parsed['units'])
    assert context['question_reading_ranges'][0]['unread_unit_count']>0
    assert context['question_reading_ranges'][0]['semantic_support']=='not_checked'
    assert all(row['complete'] and row['scope']=='question_bound_reading_range' for row in context['knowledge_units'])
    assert any(gap.get('kind')=='semantic_assessment_required' for gap in context['gaps'])
    assert not requests.collect({}, {}, {'gaps':context['gaps']})


def test_indivisible_oversized_unit_stays_unread_instead_of_truncated(client):
    pid=project(client);sid=section(client,pid);original=file(client,pid,'凭证验证研究方法与条件。'*500)
    units.build(pid,original['id'])
    result=document_preparation.prepare(pid,'凭证验证',sid,max_chars=600,
        findings={'items':[{'file_id':original['id'],'name':original['name']}]})
    assert not result['knowledge_units']
    assert any(g.get('kind')=='material_reading_required' for g in result['gaps'])


def test_question_reading_byte_budget_and_permission_are_fresh(client):
    pid,sid,original,parsed=long_paper(client)
    directory=__import__('app.document_reading',fromlist=['outline']).outline(pid,original['id'])
    result,trace=question_materials.read(pid,directory,'凭证验证',[],900,100)
    assert sum(len(row['text'].encode()) for row in result)<=100
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    with pytest.raises(HTTPException):question_materials.read(pid,directory,'凭证验证',[],900)


def test_ordinary_gaps_and_missing_materials_become_deduplicated_work():
    candidate={'missing_materials':['需补充隐私方案原文'],'retrieval_requests':[{'query':'需补充隐私方案原文'}]}
    context={'evidence_gaps':[{'file_id':'book','reason':'整篇超出预算'}]}
    plan=requests.collect(candidate,context,{'gaps':[{'file_id':'book','reason':'整篇超出预算'},
        {'reason':'向量索引尚未建立，使用全文检索'},{'kind':'semantic_assessment_required','reason':'已读但待核验'}]})
    assert len(plan)==2 and all(row['status']=='pending' for row in plan)
    assert any(row.get('file_id')=='book' for row in plan)


def example_patch():
    candidate={'paragraphs':[{'text':'正确内容保持不变。'},{'text':'需要补充依据的陈述。','source_ids':['s1']}],
        'missing_materials':[],'notes':''}
    contract=patches.contract(candidate,[{'paragraph_index':1}],allowed_reference_ids=['r1'])
    target=contract['paragraphs'][1]
    value={'schema':contract['schema'],'candidate_hash':contract['candidate_hash'],'patches':[
        {'paragraph_id':target['paragraph_id'],'old_hash':target['old_hash'],
         'paragraph':{'text':'有原文范围限制的陈述。','source_ids':['s1']}}]}
    return candidate,contract,value


def test_patch_feedback_does_not_reject_valid_edit_or_modify_top_level():
    candidate,contract,value=example_patch();before=deepcopy(candidate)
    value.update(notes='仍需作者核对',missing_materials=['尚缺实际执行记录'],retrieval_requests=[{'query':'实际记录'}])
    result,receipt=patches.apply(candidate,value,contract)
    assert candidate==before and result['paragraphs'][0]==candidate['paragraphs'][0]
    assert result['missing_materials']==[] and result['notes']==''
    assert receipt['model_feedback']['missing_materials']==value['missing_materials']
    assert result['paragraphs'][1]['text']=='有原文范围限制的陈述。'


def test_patch_can_add_only_server_allocated_claim_identity():
    candidate,contract,value=example_patch();target=contract['paragraphs'][1]
    value['patches'][0]['paragraph']['claim_spans']=[{'local_id':target['new_claim_ids'][0],
        'text':'有原文范围限制的陈述。','source_ids':['s1']}]
    result,_=patches.apply(candidate,value,contract)
    assert result['paragraphs'][1]['claim_spans'][0]['local_id']==target['new_claim_ids'][0]
    value['patches'][0]['paragraph']['claim_spans'][0]['local_id']='invented-id'
    with pytest.raises(ValueError,match='invented'):patches.apply(candidate,value,contract)


@pytest.mark.parametrize('field,value',[('notes',[]),('missing_materials','bad'),('retrieval_requests',[1]),('paragraphs',[])])
def test_patch_metadata_cannot_bypass_contract(field,value):
    candidate,contract,patch=example_patch();before=deepcopy(candidate);patch[field]=value
    with pytest.raises(ValueError):patches.apply(candidate,patch,contract)
    assert candidate==before


def test_supplemental_originals_are_available_to_exact_paragraph_patch():
    candidate,contract,_=example_patch()
    context={'sources':[{'id':'s1','text':'原有依据','file_id':'f1'},{'id':'s2','text':'补读原文','file_id':'f2'}],
        'references':[{'id':'r2','file_id':'f2'}],
        'repair_material_ids':{'source_ids':['s2'],'reference_ids':['r2']}}
    result=writing_flow._revision_patch_available_context(context,candidate,[{'paragraph_index':1}],1,contract)
    assert {row['id'] for row in result['sources']}=={'s1','s2'}
    assert result['revision_patch_contract']['paragraphs'][1]['allowed_reference_ids']==['r2']
    assert result['repair_policy']==result['revision_patch_contract']['response_contract']
    assert candidate['paragraphs'][0] not in [row['paragraph'] for row in result['candidate_to_repair']['paragraphs']]


from test_writing_flow_integration import writing_project,response
from test_writing_flow_safety import _running,_basis
from app import provider,tasks


def test_missing_material_is_read_then_used_by_accepted_patch(writing_project,monkeypatch):
    env=writing_project
    writing_flow.save_settings(env['pid'],{'max_revision_rounds':1,'originality_check':False})
    task=_running(env,verification_scope_version='legacy_full',revision_protocol_version='restricted_patch_v1')
    context,manifest=_basis(env);old=context['sources'][0]['id']
    new_file=file(env['client'],env['pid'],'隐私方案只覆盖单用户环境，不支持多用户并发结论。')
    candidate=tasks.candidate_from_text(db.dumps({'paragraphs':[
        {'text':'模块职责清晰有助于维护。','source_ids':[old]},
        {'text':'隐私方案适用于全部用户。','source_ids':[old]}],
        'missing_materials':['需要补读隐私方案原文']}))[0]
    checks=0;patch_calls=[]
    def transport(system,user,images=None):
        nonlocal checks
        value=db.loads(user)
        if value.get('operation')=='review_candidate_discourse':
            return response({'coverage_complete':True,'findings':[]})
        if 'claim_reviews' in system:
            checks+=1
            return response({'claim_reviews':[{'claim_id':claim['claim_id'],
                'support':'unsupported' if checks==1 and claim['paragraph_index']==1 else 'supported',
                'source_quotes':[{'source_id':value['actual_sources'][0]['id'],'quote':value['actual_sources'][0]['text']}]
                } for claim in value['claims']],'point_reviews':[],'findings':[]})
        approved=value['revision_patch_contract'];patch_calls.append(value)
        target=approved['paragraphs'][1]
        new_source=next(row for row in value['sources'] if row.get('file_id')==new_file['id'])
        return response({'schema':'restricted_patch_v1','candidate_hash':approved['candidate_hash'],
            'patches':[{'paragraph_id':target['paragraph_id'],'old_hash':target['old_hash'],
                'paragraph':{'text':'隐私方案只覆盖单用户环境。','source_ids':[new_source['id']]}}],
            'missing_materials':[],'notes':'已收缩适用范围'})
    monkeypatch.setattr(provider,'generate',transport)
    current,_,_,report,_=writing_flow.finish(task,security.require_section(env['sid']),candidate,
        'Synthetic writer.',context,manifest,tasks.candidate_from_text)
    assert patch_calls and report['repair_rounds'][0]['accepted'],report['repair_rounds']
    assert current['paragraphs'][0]==candidate['paragraphs'][0]
    assert current['paragraphs'][1]['text']=='隐私方案只覆盖单用户环境。'
    assert any(row['origin']=='missing_materials' and row['attempts']==1 for row in report['material_requests'])
    assert report['repair_rounds'][0]['patch_receipt']['model_feedback']['notes']=='已收缩适用范围'



def test_topic_ranges_prefer_actual_sections_over_contents_page(client):
    pid=project(client);sid=section(client,pid)
    parts=['目录\n研究方法\n适用条件\n实验结果\n研究局限',
        '无关附录。'*80,'研究方法采用凭证验证案例。','适用条件为单用户。','实验结果仅限样例。','研究局限为没有并发实测。']
    parts+=['附录中不包含新的研究结论。'*40 for _ in range(8)]
    original=file(client,pid,'\n\n'.join(parts));units.build(pid,original['id'])
    from app.document_reading import outline
    rows,trace=question_materials.read(pid,outline(pid,original['id']),'凭证验证',[],1200)
    text=''.join(row['text'] for row in rows)
    assert '研究方法采用凭证验证案例。' in text and '研究局限为没有并发实测。' in text
    assert not trace['document_text_complete']


def test_cached_review_must_keep_valid_initial_severity_repair_receipt(monkeypatch):
    from app.writing_agent import paper_review_reuse as reuse
    rows={'main':{'project_id':'p','status':'completed','manifest':db.dumps({'stage':'paper_chunk','scope_id':'scope'})},
        'repair':{'project_id':'p','status':'completed','manifest':db.dumps({'stage':'paper_chunk_severity_repair',
            'scope_id':'scope','severity_repair_for':'main'})}}
    monkeypatch.setattr(db,'one',lambda sql,args:rows.get(args[0]))
    record={'scope_id':'scope','node_ids':['node'],'coverage_complete':True,
        'coverage_receipt':{'initial_run_id':'main','declaration':'reported_true','severity_repair':{'run_id':'repair'}}}
    parsed={'findings':[],'summary':'已核对','coverage_complete':True}
    assert reuse.complete('p',record,parsed)
    rows['repair']['status']='outcome_unknown'
    assert not reuse.complete('p',record,parsed)


def test_already_read_legacy_material_needs_assessment_instead_of_repeated_search():
    assert not requests.collect({}, {}, {'gaps':[
        {'reason':'已读取旧版文档来源文本；解析完整性与语义条件尚未核对'},
        {'reason':'本次文献阅读仍待核对：方法、结果、局限'}]})



def test_question_guidance_never_reads_ocr_without_its_complete_native_slide(monkeypatch):
    rows=[{'unit_id':'native','ordinal':1,'characters':3000,'origin':'pptx_slide','locator':{'page':1}},
          {'unit_id':'other','ordinal':2,'characters':9000,'origin':'pptx_slide','locator':{'page':3}},
          {'unit_id':'neighbour','ordinal':3,'characters':20,'origin':'pptx_slide','locator':{'page':2}},
          {'unit_id':'ocr','ordinal':4,'characters':20,'origin':'ocr','locator':{'page':1}}]
    for row in rows:row.update(review_state='candidate',heading_path=[],label='原页文本')
    texts={'native':'摘要教学条件。'+'甲'*2993,'other':'乙'*9000,
           'neighbour':'丙'*20,'ocr':'正确示例哈希上链。'+'丁'*11}
    monkeypatch.setattr(db,'rows',lambda *a,**k:[{'id':key,'preview':text[:512]} for key,text in texts.items()])
    monkeypatch.setattr(units,'get',lambda pid,uid,**k:{'id':uid,'text':texts[uid]})
    directory={'file_id':'slides','parse_id':'parse','extension':'.pptx','units':rows}
    hits=[{'file_id':'slides','knowledge_unit_id':'ocr'}]
    small,_=question_materials.read('p',directory,'哈希上链',hits,500,intent='guidance')
    assert not small
    large,_=question_materials.read('p',directory,'哈希上链',hits,4000,intent='guidance')
    assert {'native','ocr'}<={row['id'] for row in large}
