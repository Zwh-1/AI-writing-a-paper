"""Native writing adapts to the same source-dependent question-card service."""
from copy import deepcopy
from .. import db,project_fact_memory,project_memory
from ..knowledge_lineage import validation_scope
from . import evidence
from .common import digest,fail


def shared_context(data):
    return {**data,'section_contract':data.get('contract',{}),'project_evidence':data.get('evidence',[]),
            'instruction':data.get('instruction',data.get('revision_instructions',''))}


@db.read_session()
@validation_scope(fresh=True)
def prepare(task,data,manifest):
    grounding=data.get('project_grounding')
    if not grounding or not grounding.get('snapshot_id'):return None
    value=shared_context(data);originals=value['project_evidence']
    restored=project_fact_memory.restore(task,value,grounding,originals)
    if not restored:return None
    data['project_understanding']=deepcopy(restored['understanding'])
    data['project_grounding']=restored['grounding'];data['evidence']=originals
    for model in originals:
        item=evidence.get(task['project_id'],model['id'],remote=True)
        manifest.setdefault('evidence_versions',{})[item['id']]=item['origin_version']
        manifest.setdefault('permission_stamps',{})[item['id']]=evidence.permission_stamp(task['project_id'],item['id'])
        manifest.setdefault('evidence_payload_hashes',{})[item['id']]=item['payload_hash']
    manifest['project_grounding_hash']=data['project_grounding']['hash']
    manifest['project_understanding_hash']=data['project_understanding']['hash']
    if restored['packet']['status']!='complete' or data.get('available_sources'):return None
    return {'summary':db.dumps(restored['understanding']),'evidence_ids':[row['id'] for row in originals],
            'tool_observation_ids':[],'limit_reached':False,'shared_mechanism_cache_hit':True}


def save(task,data,manifest,judgment):
    grounding=data.get('project_grounding');rows=judgment.get('project_observations',[])
    if not grounding or not rows:return
    questions={q['id']:q for q in grounding['questions']};provided={e['id'] for e in data.get('evidence',[])};seen=set()
    for row in rows:
        if (not isinstance(row,dict) or row.get('question_id') not in questions or row['question_id'] in seen
                or row.get('status') not in ('observed','partial','unknown') or not isinstance(row.get('summary'),str)
                or not isinstance(row.get('evidence_ids'),list) or not set(row['evidence_ids'])<=provided
                or row['status']=='observed' and not row['evidence_ids']):
            fail('INVALID_PROJECT_OBSERVATION','项目观察必须绑定实际给定的问题与证据')
        seen.add(row['question_id'])
    understanding={'observations':rows,'workflows':[],'identity_gaps':[],
                   'run_ids':[],'unresolved_read_requests':[],'semantic_support':'not_granted'}
    project_fact_memory.save(task,shared_context(data),grounding,data.get('evidence',[]),understanding)
