"""Local inventory/preflight without model requests or hidden source promotion."""
from . import db,security
from .section_evidence_policy import resolve,assess


@db.read_session()
def chapter_preflight(pid,section,snapshot_id):
    from .writing_agent import evidence
    head=db.one('SELECT contract_heads_json FROM writing_project_state WHERE project_id=?',(pid,))
    cid=db.loads(head['contract_heads_json'],{}).get(section['id']) if head else None
    contract=db.one('SELECT content_json FROM section_contract_versions WHERE id=? AND project_id=?',(cid,pid)) if cid else None
    contract=db.loads(contract['content_json'],{}) if contract else {}
    items=[];blocked=[]
    for identity in dict.fromkeys([*contract.get('evidence_ids',[]),*contract.get('required_evidence_ids',[])]):
        try:
            item=evidence.get(pid,identity,remote=True)
            if not item['version_current'] or item['validity']!='current':
                blocked.append({'evidence_id':identity,'reason':{'code':'EVIDENCE_STALE',
                    'message':'指定证据已不是当前有效观察，请重新读取并核对'}})
            else:items.append(item)
        except __import__('fastapi').HTTPException as error:
            blocked.append({'evidence_id':identity,'reason':error.detail})
    policy=resolve(section,contract)
    result=assess(policy,items,snapshot_id=snapshot_id,blocked=blocked or None)
    # Inventory can establish that a source awaits reading, not that its content
    # satisfies a claim. Avoid blocking startup solely because no reading was
    # registered before the first preparation pass.
    if result['status']=='needs_material' and not blocked:
        code=db.one("SELECT COUNT(*) AS n FROM repository_snapshot_files WHERE snapshot_id=? AND relative_path NOT LIKE '%.md' AND relative_path NOT LIKE '%.json'",(snapshot_id,))['n'] if snapshot_id else 0
        from .material_policy import research_sql
        literature=db.one("SELECT COUNT(*) AS n FROM files f WHERE f.project_id=? AND f.active=1 AND f.status='ready' AND "+research_sql('f')+
            " AND EXISTS(SELECT 1 FROM sources s WHERE s.file_id=f.id)",(pid,))['n']
        for requirement in result['requirements']:
            possible=code if 'code' in requirement['source_types'] else literature if 'research_original' in requirement['source_types'] else 0
            if requirement['status']=='missing' and possible:requirement['status']='needs_reading'
        if all(row['status']!='missing' for row in result['requirements']):result['status']='ready_with_gaps'
    return {'section_id':section['id'],'title':section['title'],'kind':section['kind'],
            'policy':policy,'assessment':result,'model_requests':0,'read_scope':'inventory_not_semantic_verification'}


@db.read_session()
def overview(pid,snapshot_id=None,section_id=None):
    security.require_project(pid)
    head=db.one('SELECT target_snapshot_id FROM writing_project_state WHERE project_id=?',(pid,))
    snapshot_id=snapshot_id or (head['target_snapshot_id'] if head else None)
    snapshot=db.one('SELECT * FROM repository_snapshots WHERE id=? AND project_id=?',(snapshot_id,pid)) if snapshot_id else None
    if snapshot_id and not snapshot:raise __import__('fastapi').HTTPException(404,'快照不属于当前项目')
    from .project_source_identity import get
    source=get(pid,snapshot['binding_id'],snapshot) if snapshot else None
    index=db.one('SELECT * FROM project_retrieval_indexes WHERE snapshot_id=?',(snapshot_id,)) if snapshot else None
    if index:index['details']=db.loads(index['diagnostics_json'],{})
    from .project_retrieval import config
    parses=db.rows('SELECT parse_state,COUNT(*) AS n FROM repository_snapshot_files WHERE snapshot_id=? GROUP BY parse_state',(snapshot_id,)) if snapshot else []
    sections=db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived' ORDER BY position",(pid,))
    if section_id:
        sections=[section for section in sections if section['id']==section_id]
        if not sections:raise __import__('fastapi').HTTPException(404,'章节不属于当前项目')
    chapters=[chapter_preflight(pid,section,snapshot_id) for section in sections]
    readings=db.rows('SELECT * FROM project_reading_receipts WHERE project_id=? AND snapshot_id=? ORDER BY created_at DESC LIMIT 40',(pid,snapshot_id)) if snapshot else []
    traces=db.rows('SELECT id,section_id,query,strategy_version,receipt_json,created_at FROM project_retrieval_runs WHERE project_id=? ORDER BY created_at DESC LIMIT 10',(pid,))
    for trace in traces:trace['receipt']=db.loads(trace.pop('receipt_json'),{})
    cache=db.one('SELECT COUNT(*) AS n FROM project_understanding_cache WHERE project_id=? AND snapshot_id=?',(pid,snapshot_id))['n'] if snapshot else 0
    cards=db.one("SELECT COUNT(*) AS n FROM project_fact_cards WHERE project_id=? AND snapshot_id=? AND question_hash NOT LIKE 'flow.%'",(pid,snapshot_id))['n'] if snapshot else 0
    workflows=db.one("SELECT COUNT(*) AS n FROM project_fact_cards WHERE project_id=? AND snapshot_id=? AND question_hash LIKE 'flow.%'",(pid,snapshot_id))['n'] if snapshot else 0
    gaps=[]
    if source and source['source_kind']=='unknown':gaps.append({'code':'SOURCE_IDENTITY_UNKNOWN','reason':'旧绑定尚未声明来源类型，请核对目录是工作目录、冻结副本还是导入包'})
    if source and source['source_kind']=='frozen_copy':gaps.append({'code':'FROZEN_COPY','reason':'当前来源是冻结副本，真实项目目录后续修改不会自动进入此副本'})
    return {'schema':'project.retrieval.overview.v1','project_id':pid,'snapshot_id':snapshot_id,
        'source_identity':source,'index':index or {'status':'not_built'},'active_mode':config(pid)['mode'],'parse_states':parses,
        'sections':chapters,'recent_readings':readings,'recent_retrievals':traces,
        'cache':{'completed_understanding_packets':cache,'source_dependent_fact_cards':cards,'source_dependent_workflows':workflows},
        'gaps':gaps,'model_requests':0,'semantic_support':'not_granted'}
