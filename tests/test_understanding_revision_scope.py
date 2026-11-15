"""Whole-paper corrections must change source-reading preparation, not only prose."""
from copy import deepcopy
from test_workbench import client
from app import project_understanding as understanding


def test_whole_paper_revision_replans_reading_and_cannot_reuse_old_understanding(client):
    task={'project_id':'project','id':'revision-task'}
    section={'id':'implementation','kind':'implementation'}
    context={'instruction':'只按已读代码写作。','section':section,
        'project':{'title':'凭证平台'},'thesis_core':{},'section_contract':{},'rules':[]}
    grounding={'snapshot_id':'snapshot','questions':[],
        'readings':[{'evidence_id':'original'}],'candidate_files':[], 'coverage':{}}
    originals=[{'id':'original','payload':{'text':'原来实际提供的源码。'}}]
    prior=understanding._base_request(task,section,context,grounding,originals)
    key_before=understanding._checkpoint_key(task,section,context,{},grounding,prior)
    revised=deepcopy(context)
    revised['paper_revision']={'instruction':'补读EvolutionSBT.sol第555至625行及630至711行，区分两类进化。',
        'findings':[{'section_ids':['implementation'],'message':'未展开进化函数。'},
                    {'section_ids':['literature'],'message':'其他章节的文献格式问题。'}]}
    before=deepcopy((revised,originals,grounding))
    request=understanding._base_request(task,section,revised,grounding,originals)
    key_after=understanding._checkpoint_key(task,section,revised,{},grounding,request)
    assert key_after!=key_before
    assert 'EvolutionSBT.sol第555至625行' in request['instruction']
    assert prior['instruction'] in request['instruction']
    assert request['revision_findings']==[revised['paper_revision']['findings'][0]]
    # A correction is a reading request; it does not fabricate supplied evidence.
    assert request['project_evidence']==originals
    assert (revised,originals,grounding)==before


def test_ordinary_generation_keeps_the_prior_request_and_cache_identity():
    task={'project_id':'p'};section={'id':'s'}
    context={'instruction':'原有写作要求。'}
    grounding={'snapshot_id':'snapshot','questions':[],'coverage':{}}
    before=understanding._base_request(task,section,context,grounding,[])
    after=understanding._base_request(task,section,{**context,'paper_revision':None},grounding,[])
    assert before==after and before['instruction']=='原有写作要求。'
    assert 'revision_findings' not in before
