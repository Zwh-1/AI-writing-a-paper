"""Whole-paper corrections must change source-reading preparation, not only prose."""
from copy import deepcopy
import pytest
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


def test_effective_retrieval_budget_is_explicit_without_database_access():
    budget={'max_read_rounds':1,'max_read_bytes':16000,'max_observations':10,'max_followup_bytes':32000}
    context={'instruction':'当前任务要求。','_retrieval_budget':budget}
    before=deepcopy(context)
    result=understanding._base_request({'project_id':'no-database'},{'id':'section'},context,
        {'snapshot_id':'snapshot','questions':[],'coverage':{}},[])
    assert result['retrieval_budget']==budget and context==before
    assert '_retrieval_budget' not in result


def test_task_scoped_original_pin_enters_actual_understanding_request(client,monkeypatch):
    section={'id':'implementation','kind':'implementation'}
    context={'operation':'revise','project_grounding':{'snapshot_id':'snapshot','readings':[{'evidence_id':'head'}]},
             'project_evidence':[{'id':'head','payload':{'text':'声明'}},
                                 {'id':'pinned-body','payload':{'text':'实际完整方法'}},
                                 {'id':'navigation-only','payload':{'text':'未选择导航'}}]}
    observed=[]
    for item in context['project_evidence']:
        item.update(origin_type='code',origin_id='snapshot',kind='code_observation')
        item['payload']['path']='project.ts'
    def capture(task,section,context,grounding,originals):
        observed.extend(originals)
        raise RuntimeError('stop before any provider call')
    monkeypatch.setattr(understanding,'_base_request',capture)
    with pytest.raises(RuntimeError,match='stop before'):
        understanding.prepare({'id':'task','project_id':'project'},section,context,
                              {'task_scoped_recovery_evidence_ids':['pinned-body']},'system')
    assert [row['id'] for row in observed]==['head','pinned-body']
    assert observed[1]['payload']['text']=='实际完整方法'
