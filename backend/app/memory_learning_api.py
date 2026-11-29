"""Authenticated author controls; model tools can search/read but cannot confirm."""
from fastapi import APIRouter,HTTPException
from . import db,security,research_records as records,resource_refs,project_memory
from . import memory_learning as learning,memory_consolidation as consolidation,memory_validation as validation
from . import memory_retrieval,memory_usage,memory_episodes

router=APIRouter()

@router.get('/projects/{pid}/memory/learning-policy')
def get_policy(pid):return learning.policy(pid)

@router.put('/projects/{pid}/memory/learning-policy')
def put_policy(pid,body:dict):return learning.save_policy(pid,body)

@router.post('/projects/{pid}/memory/search')
def search(pid,body:dict):
    if set(body)-{'query','section_id','task_id','operation','limit','include_candidates'}:raise HTTPException(422,'检索字段无效')
    if type(body.get('include_candidates',False)) is not bool:raise HTTPException(422,'候选开关无效')
    task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(body['task_id'],pid)) if body.get('task_id') else None
    if body.get('task_id') and not task:raise HTTPException(404,'任务不属于项目')
    return memory_retrieval.search(pid,body.get('query',''),section_id=body.get('section_id'),task=task,
        operation=body.get('operation'),limit=body.get('limit',12),include_candidates=body.get('include_candidates',False))

@router.get('/projects/{pid}/memory/learning')
def overview(pid,offset:int=0,limit:int=30,kind:str="all"):
    security.require_project(pid)
    if offset<0 or not 1<=limit<=100:raise HTTPException(422,'分页范围无效')
    entries=project_memory.view(pid,offset,limit,kind_filter=kind)
    dirty=db.one('SELECT * FROM memory_learning_dirty WHERE project_id=?',(pid,))
    runs=db.rows("SELECT id,status,phase,created_at,updated_at,error FROM tasks WHERE project_id=? AND kind='memory_consolidate' ORDER BY created_at DESC LIMIT 20",(pid,))
    return {**entries,'learning_policy':learning.policy(pid),'dirty':dirty,'runs':runs,
        'stage_progress':consolidation.progress(pid),'usage_counts':[dict(row) for row in db.rows('SELECT event_kind,COUNT(*) count FROM memory_usage_events WHERE project_id=? GROUP BY event_kind',(pid,))]}

@router.post('/projects/{pid}/memory/episodes/scan')
def scan(pid,body:dict):
    if set(body)-{'limit','after'} or not isinstance(body.get('after',''),str) or len(body.get('after',''))>160:raise HTTPException(422,'扫描参数无效')
    return memory_episodes.scan(pid,limit=body.get('limit',16),after=body.get('after',''))

@router.get('/projects/{pid}/memory/{identity}/episode')
def episode(pid,identity):return memory_episodes.read(pid,identity)

@router.get('/projects/{pid}/memory/{identity}/read')
def read(pid,identity):return memory_retrieval.read(pid,identity)

@router.post('/projects/{pid}/memory/proposals')
@db.atomic
def propose(pid,body:dict):
    if set(body)-{'subject','text','source_refs','source_memory_ids','applicability','topic','scope'}:raise HTTPException(422,'候选字段无效')
    if not isinstance(body.get('subject'),str) or not isinstance(body.get('text'),str):raise HTTPException(422,'请填写经验主题和正文')
    conditions=validation._conditions(body.get('applicability',{}))
    refs=body.get('source_refs',[])
    source_ids=body.get('source_memory_ids',[])
    if not isinstance(source_ids,list) or len(source_ids)>30 or any(not isinstance(x,str) for x in source_ids):raise HTTPException(422,'来源记忆清单无效')
    if not isinstance(refs,list):raise HTTPException(422,'来源清单无效')
    refs=[*refs,*[resource_refs.make(pid,'note',identity) for identity in source_ids]]
    if not isinstance(refs,list) or not refs or len(refs)>30:raise HTTPException(422,'候选经验必须关联真实来源')
    resource_refs.validate(pid,refs)
    return learning.create(pid,'procedural_experience',body['subject'],body['text'],refs=refs,scope=body.get('scope'),
        metadata={'origin':{'actor_type':'local_author_candidate'},'applicability':conditions,'topic':body.get('topic','workflow')})

@router.post('/projects/{pid}/memory/{identity}/configure')
def configure(pid,identity,body:dict):return validation.configure(pid,identity,body)

@router.get('/projects/{pid}/memory/{identity}/validation')
def checks(pid,identity):return validation.view(pid,identity)

@router.post('/projects/{pid}/memory/{identity}/validate')
def check(pid,identity,body:dict):return validation.validate(pid,identity,body)

@router.post('/projects/{pid}/memory/{identity}/retract')
def retract(pid,identity,body:dict):return validation.retract(pid,identity,body)

@router.get('/projects/{pid}/memory/{identity}/usage')
def usage(pid,identity):return memory_usage.list_usage(pid,identity)

@router.post('/projects/{pid}/memory/{identity}/evaluate')
def evaluate(pid,identity,body:dict):return memory_usage.evaluate(pid,identity,body)

@router.post('/projects/{pid}/memory/consolidations/preview')
def preview(pid,body:dict):
    if set(body)-{'limit','mode'}:raise HTTPException(422,'预览字段无效')
    return consolidation.preview(pid,limit=body.get('limit'),mode=body.get('mode','local'))

@router.post('/projects/{pid}/memory/consolidations')
def consolidate(pid,body:dict):return consolidation.enqueue(pid,body)


@router.post('/projects/{pid}/memory/experiments')
def create_experiment(pid,body:dict):
    from .memory_experiments import create
    return create(pid,body)

@router.get('/projects/{pid}/memory/experiments/{identity}')
def experiment_results(pid,identity):
    from .memory_experiments import results
    return results(pid,identity)

@router.post('/projects/{pid}/memory/experiments/{identity}/assess')
def assess_experiment(pid,identity,body:dict):
    from .memory_experiments import get
    value=get(pid,identity)
    if body.get('task_id') not in value['task_ids']:raise HTTPException(404,'任务不属于该实验')
    from .ai_runtime.context_experiments import assess
    return assess(pid,body)


@router.get('/projects/{pid}/memory/{identity}/replay')
def replay_episode(pid,identity,attempt:int|None=None,episode_revision:int|None=None):
    if attempt is not None and attempt<1:raise HTTPException(422,'执行次数须为正整数')
    if episode_revision is not None and episode_revision<1:raise HTTPException(422,'经历版本须为正整数')
    return memory_episodes.replay(pid,identity,attempt=attempt,episode_revision=episode_revision)


@router.get('/projects/{pid}/memory/model-assessments')
def model_assessments(pid):
    from .memory_model_strategy import snapshot
    return {'entries':snapshot(pid),'method':'explicit_author_replay_observation','model_requests':0}

@router.post('/projects/{pid}/memory/model-assessments')
def assess_model_route(pid,body:dict):
    from .memory_model_strategy import assess
    return assess(pid,body)


@router.get('/projects/{pid}/memory/model-assessments/preview')
def preview_model_assessment(pid,run_id:str):
    from .memory_model_strategy import preview
    return preview(pid,run_id)


@router.get('/projects/{pid}/memory/validation-options')
def validation_options(pid):
    security.require_project(pid)
    snapshots=db.rows("SELECT id,state,created_at FROM repository_snapshots WHERE project_id=? ORDER BY created_at DESC LIMIT 100",(pid,))
    artifacts=[]
    for row in db.rows("SELECT id,name,metadata FROM artifacts WHERE project_id=? AND kind='writing_check' ORDER BY created_at DESC LIMIT 100",(pid,)):
        try:meta=validation._execution(pid,row['id'])
        except HTTPException:continue
        artifacts.append({'id':row['id'],'name':row['name'],**meta})
    return {'snapshots':snapshots,'artifacts':artifacts,'model_requests':0}
