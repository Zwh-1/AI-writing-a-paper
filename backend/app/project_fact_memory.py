"""Source-dependent mechanism cards shared by every native writing entry."""
from copy import deepcopy
from functools import wraps
from pathlib import Path

from fastapi import HTTPException
from . import db
from .writing_agent.common import digest

VERSION='project.fact.cards.v3'


def scope(task,context,grounding,*,section=None):
    selected_memory=[{key:value for key,value in row.items() if key in
        ('id','revision','kind','subject','text','classification','section_versions','source_refs','priority','scope')}
        for row in (context.get('project_memory') or {}).get('items',[])]
    selected_memory.sort(key=digest)
    policy=context.get('section_evidence_policy')
    if section is not None or policy is None:
        from .section_evidence_policy import resolve
        selected_section=section if section is not None else context.get('section')
        if not isinstance(selected_section,dict):
            body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload')
            sid=body.get('section_id') if isinstance(body,dict) else None
            selected_section=db.one('SELECT kind FROM sections WHERE id=? AND project_id=?',
                (sid,task['project_id'])) if sid else None
        policy=resolve(selected_section or {},context.get('section_contract'),
                       operation=context.get('operation','generate'))
    return [VERSION,task['project_id'],grounding['snapshot_id'],context.get('project'),
            context.get('thesis_core'),context.get('instruction'),context.get('terminology'),
            (context.get('paper_revision') or {}).get('instruction'),
            context.get('rules'),context.get('rule_applications'),context.get('section_contract',context.get('contract')),
            policy,selected_memory]


def request_scope_hashes(task,context,grounding):
    canonical=scope(task,context,grounding)
    # Older pending records may predate default-policy expansion. Keep those
    # unresolved requests visible without invalidating completed v3 fact cards.
    legacy=list(canonical);legacy[-2]=None
    return list(dict.fromkeys([digest(canonical),digest(legacy)]))


def key(task,context,grounding,question):
    return digest([scope(task,context,grounding),question['id'],question['question']])


def save(task,context,grounding,originals,understanding):
    if not grounding.get('snapshot_id'):return
    if not db.one('SELECT id FROM repository_snapshots WHERE id=? AND project_id=?',
        (grounding['snapshot_id'],task['project_id'])):return
    from .writing_agent import evidence
    by_id={item['id']:item for item in originals}
    questions={question['id']:question for question in grounding['questions']}
    pending={row.get('question_id') for row in [*understanding.get('read_requests',[]),*understanding.get('unresolved_read_requests',[])]}
    with db.transaction():
        for observation in understanding.get('observations',[]):
            if observation.get('status')!='observed' or observation.get('question_id') in pending or not observation.get('evidence_ids'):continue
            question=questions[observation['question_id']]
            identities=set(observation['evidence_ids'])
            flows=[flow for flow in understanding.get('workflows',[]) if
                all(identity in identities for step in flow['steps'] for identity in step['evidence_ids'])]
            if not identities<=set(by_id):continue
            dependencies={}
            for identity in sorted(identities):
                item=evidence.get(task['project_id'],identity,remote=True)
                dependencies[identity]={'origin_version':item['origin_version'],
                    'permission_stamp':evidence.permission_stamp(task['project_id'],identity)}
            packet={'schema':VERSION,'observation':deepcopy(observation),'workflows':deepcopy(flows),
                'identity_gaps':understanding.get('identity_gaps',[]),'run_ids':understanding.get('run_ids',[]),
                'source_question':deepcopy(question),'semantic_support':'not_granted'}
            db.execute('INSERT INTO project_fact_cards VALUES(?,?,?,?,?,?) ON CONFLICT(project_id,snapshot_id,question_hash) '
                'DO UPDATE SET packet_json=excluded.packet_json,dependencies_json=excluded.dependencies_json,updated_at=excluded.updated_at',
                (task['project_id'],grounding['snapshot_id'],key(task,context,grounding,question),
                 db.dumps(packet),db.dumps(dependencies),db.now()))
        for flow in understanding.get('workflows',[]):
            identities={identity for step in flow['steps'] for identity in step['evidence_ids']}
            if not identities or not identities<=set(by_id):continue
            dependencies={}
            for identity in sorted(identities):
                item=evidence.get(task['project_id'],identity,remote=True)
                dependencies[identity]={'origin_version':item['origin_version'],
                    'permission_stamp':evidence.permission_stamp(task['project_id'],identity)}
            packet={'schema':VERSION,'kind':'workflow','scope_hash':digest(scope(task,context,grounding)),
                'flow':deepcopy(flow),'run_ids':understanding.get('run_ids',[]),'semantic_support':'not_granted'}
            db.execute('INSERT INTO project_fact_cards VALUES(?,?,?,?,?,?) ON CONFLICT(project_id,snapshot_id,question_hash) '
                'DO UPDATE SET packet_json=excluded.packet_json,dependencies_json=excluded.dependencies_json,updated_at=excluded.updated_at',
                (task['project_id'],grounding['snapshot_id'],'flow.'+digest([scope(task,context,grounding),flow]),
                 db.dumps(packet),db.dumps(dependencies),db.now()))


def restore(task,context,grounding,originals):
    if not grounding.get('snapshot_id'):return None
    if not db.one('SELECT id FROM repository_snapshots WHERE id=? AND project_id=?',
        (grounding['snapshot_id'],task['project_id'])):return None
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{}) or {}
    if body.get('force_project_understanding'):return None
    from .writing_agent import evidence
    observations=[];flows=[];missing=[];runs=[];gaps=[];restored=deepcopy(grounding)
    known={item['id'] for item in originals};added=[];hits=0
    for question in grounding['questions']:
        row=db.one('SELECT * FROM project_fact_cards WHERE project_id=? AND snapshot_id=? AND question_hash=?',
            (task['project_id'],grounding['snapshot_id'],key(task,context,grounding,question)))
        if not row:
            missing.append(question['id']);continue
        dependencies=db.loads(row['dependencies_json'],{});validated=[]
        try:
            if not dependencies:raise ValueError('No fact dependencies')
            for identity,stamp in dependencies.items():
                item=evidence.get(task['project_id'],identity,remote=True)
                if (not item['version_current'] or item['validity']!='current' or
                    item['origin_type']=='code' and item['origin_id']!=grounding['snapshot_id'] or
                    stamp!={'origin_version':item['origin_version'],'permission_stamp':evidence.permission_stamp(task['project_id'],identity)}):
                    raise ValueError('Fact dependency changed')
                validated.append(item)
        except (HTTPException,ValueError):
            missing.append(question['id']);continue
        packet=db.loads(row['packet_json'],{})
        observation=packet.get('observation')
        if not isinstance(observation,dict) or observation.get('status')!='observed':
            missing.append(question['id']);continue
        if set(question.get('evidence_ids',[]))-set(packet.get('source_question',{}).get('evidence_ids',[])):
            missing.append(question['id']);continue
        if not set(observation.get('evidence_ids',[]))<=set(dependencies):
            missing.append(question['id']);continue
        hits+=1;observations.append(deepcopy(observation))
        for flow in packet.get('workflows',[]):
            if all(identity in dependencies for step in flow['steps'] for identity in step['evidence_ids']) and flow not in flows:
                flows.append(deepcopy(flow))
        runs.extend(packet.get('run_ids',[]));gaps.extend(packet.get('identity_gaps',[]))
        for item in validated:
            if item['id'] not in known:
                model={**evidence.for_model(item),'origin_type':item['origin_type'],'origin_id':item['origin_id']}
                originals.append(model);added.append(model);known.add(item['id'])
            if item['origin_type']=='code' and item['id'] not in {read['evidence_id'] for read in restored['readings']}:
                payload=item['payload']
                from .project_grounding import categories
                restored['readings'].append({**{key:payload[key] for key in ('path','line_start','line_end','char_start','char_end','file_sha256') if key in payload},
                    'categories':categories(payload['path']),'evidence_id':item['id'],'restored_from_fact_card':True})
    if not observations:return None
    for row in db.rows("SELECT packet_json,dependencies_json FROM project_fact_cards WHERE project_id=? AND snapshot_id=? AND question_hash LIKE 'flow.%'",
        (task['project_id'],grounding['snapshot_id'])):
        packet=db.loads(row['packet_json'],{})
        if packet.get('scope_hash')!=digest(scope(task,context,grounding)):continue
        dependencies=db.loads(row['dependencies_json'],{});validated=[]
        try:
            for identity,stamp in dependencies.items():
                item=evidence.get(task['project_id'],identity,remote=True)
                if (not item['version_current'] or item['validity']!='current' or
                    stamp!={'origin_version':item['origin_version'],'permission_stamp':evidence.permission_stamp(task['project_id'],identity)}):
                    raise ValueError('Workflow dependency changed')
                validated.append(item)
        except (HTTPException,ValueError):continue
        flow=packet.get('flow')
        if not flow or not all(identity in dependencies for step in flow['steps'] for identity in step['evidence_ids']):continue
        if flow not in flows:flows.append(flow)
        runs.extend(packet.get('run_ids',[]))
        for item in validated:
            if item['id'] in known:continue
            model={**evidence.for_model(item),'origin_type':item['origin_type'],'origin_id':item['origin_id']}
            originals.append(model);added.append(model);known.add(item['id'])
            if item['origin_type']=='code':
                payload=item['payload'];from .project_grounding import categories
                restored['readings'].append({**{key:payload[key] for key in ('path','line_start','line_end','char_start','char_end','file_sha256') if key in payload},
                    'categories':categories(payload['path']),'evidence_id':item['id'],'restored_from_fact_card':True})
    for model in added:
        if model['id'] not in {item['id'] for item in context.get('project_evidence',[])}:
            context.setdefault('project_evidence',[]).append(model)
    restored['coverage']['read_ranges']=len(restored['readings'])
    restored['coverage']['read_files']=len({read['path'] for read in restored['readings']})
    restored['hash']=digest({key:value for key,value in restored.items() if key not in {'hash','retrieval_trace_id'}})
    understanding={'schema':'project_understanding.v1','snapshot_id':grounding['snapshot_id'],
        'observations':observations,'workflows':flows,'identity_gaps':list(dict.fromkeys(gaps)),
        'read_requests':[],'unresolved_read_requests':[],'run_ids':list(dict.fromkeys(runs)),
        'status':'model_assisted_requires_verification','fact_card_cache_hits':hits,
        'shared_mechanism_cache_hit':True,'semantic_support':'not_granted'}
    understanding['hash']=digest(understanding)
    return {'packet':{'status':'partial' if missing else 'complete'},'grounding':restored,
        'originals':originals,'understanding':understanding,'run_ids':understanding['run_ids'],
        'persistent_cache_hit':True,'missing_question_ids':missing,'manifest_needs_sync':bool(added)}


def singleflight(function):
    @wraps(function)
    def guarded(task,section,context,manifest,writer_system,**kwargs):
        grounding=context.get('project_grounding')
        if not grounding or not grounding.get('snapshot_id'):
            return function(task,section,context,manifest,writer_system,**kwargs)
        from filelock import FileLock,Timeout
        identity=digest(scope(task,context,grounding,section=section))
        folder=Path(db.DB_PATH).resolve().parent/'tmp'/'project-understanding-locks'
        folder.mkdir(parents=True,exist_ok=True)
        try:
            with FileLock(str(folder/(identity+'.lock')),timeout=615):
                return function(task,section,context,manifest,writer_system,**kwargs)
        except Timeout as error:
            raise HTTPException(409,{'code':'PROJECT_UNDERSTANDING_BUSY','stage':'project_understanding',
                'message':'相同项目问题正在理解，已保留本任务；完成后可复用现有结果继续。'}) from error
    return guarded
