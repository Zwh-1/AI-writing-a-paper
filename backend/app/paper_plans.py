"""Immutable whole-paper plans and transactional, versioned projections."""
from copy import deepcopy
from collections import Counter
from fastapi import HTTPException
from pydantic import ValidationError
from . import db, security, documents
from .writing_agent.common import digest, fail
from .paper_plan_models import PlanDocument, SemanticReview, PROTOCOL, COMPILER

MODES = {'new', 'outline', 'existing', 'revision', 'independent'}
HARD = {'follows_output'}


def head(pid):
    security.require_project(pid)
    return db.one('SELECT * FROM paper_plan_heads WHERE project_id=?', (pid,))


def get(pid, revision):
    security.require_project(pid)
    row = db.one('SELECT * FROM paper_plan_revisions WHERE id=? AND project_id=?', (revision, pid))
    if not row:
        fail('PLAN_NOT_FOUND', '方案不存在或不属于本项目', 404)
    event=db.one("SELECT payload FROM paper_plan_events WHERE plan_revision=? AND project_id=? AND kind='changed' ORDER BY created_at DESC LIMIT 1",(revision,pid))
    return {**row,'preparation_receipts':db.rows('SELECT preparation_id,state,result FROM paper_plan_preparation WHERE project_id=? AND plan_revision=?',(pid,revision)),'impact':db.loads((event or {}).get('payload'),None), **{k: db.loads(row[k], {}) for k in ('content', 'basis', 'adopted_output', 'lineage', 'validation')}}


def current(pid):
    row = head(pid)
    return get(pid, row['revision_id']) if row else None


def basis(pid):
    project = security.require_project(pid)
    state = db.one('SELECT * FROM writing_project_state WHERE project_id=?', (pid,)) or {}
    sections = db.rows("SELECT id,title,kind,parent_id,position,goal,target_words,dependencies FROM sections WHERE project_id=? AND state!='archived' ORDER BY position,id", (pid,))
    from .outline_binding import basis as outline_basis
    return {**outline_basis(pid),'outline_revision': project['outline_revision'], 'sections': sections,
            'core_version_id': state.get('core_version_id'), 'target_snapshot_id': state.get('target_snapshot_id'),
            'rule_package_id': project['rule_package_id'], 'title': project['title'],
            'brief_hash': digest(project['brief']),
            'terms': db.rows('SELECT zh,en FROM terms WHERE project_id=? ORDER BY zh,en', (pid,))}


def lineage(pid, evidence_ids=(), file_ids=(), revisions=(), inherited=None):
    from .writing_agent import evidence
    value = deepcopy(inherited or {})
    versions = value.setdefault('evidence_versions', {})
    permissions = value.setdefault('permission_stamps', {})
    for eid in evidence_ids:
        item = evidence.get(pid, eid)
        if not item['version_current'] or item['validity'] != 'current':
            fail('PLAN_SOURCE_CHANGED', '规划材料已不是当前有效观察', 409, evidence_id=eid)
        versions[eid] = item['origin_version']
        permissions[eid] = evidence.permission_stamp(pid, eid)
    files = value.setdefault('file_versions', {})
    for fid in file_ids:
        file = db.one('SELECT sha256,active FROM files WHERE id=? AND project_id=?', (fid, pid))
        if not file or not file['active']:
            fail('PLAN_SOURCE_CHANGED', '规划文件不存在或已停用', 409)
        files[fid] = file['sha256']
    saved = value.setdefault('revision_versions', {})
    for rid in revisions:
        row = db.one('SELECT r.* FROM revisions r JOIN sections s ON r.section_id=s.id WHERE r.id=? AND s.project_id=?', (rid, pid))
        if not row:
            fail('PLAN_SOURCE_CHANGED', '既有正文不属于本项目', 409)
        saved[rid] = digest(row['document'])
    return value


def validate_lineage(pid, value, remote=False, independent=False):
    from .writing_agent import evidence
    from .writing_isolation import original_evidence
    for eid, version in value.get('evidence_versions', {}).items():
        item = evidence.get(pid, eid, remote=remote)
        if not item['version_current'] or item['validity'] != 'current' or item['origin_version'] != version:
            fail('PLAN_SOURCE_CHANGED', '计划引用的实际材料版本已变化', 409, evidence_id=eid)
        if evidence.permission_stamp(pid, eid) != value.get('permission_stamps', {}).get(eid):
            fail('PLAN_SOURCE_REVOKED', '计划及派生内容的来源权限已变化，请重新核对', 409, evidence_id=eid)
        if independent and not original_evidence(item):
            fail('PLAN_DRAFT_LINEAGE', '独立重写不能使用旧稿派生事实', 409)
    for fid, sha in value.get('file_versions', {}).items():
        row = db.one('SELECT * FROM files WHERE id=? AND project_id=?', (fid, pid))
        if not row or not row['active'] or row['sha256'] != sha:
            fail('PLAN_SOURCE_CHANGED', '计划来源文件已变化或停用', 409)
        if remote and not security.file_allows_remote(fid, pid):
            fail('PLAN_SOURCE_REVOKED', '计划派生来源禁止外发', 403)
        if independent and row['role'] == 'draft':
            fail('PLAN_DRAFT_LINEAGE', '独立重写不能使用旧稿派生计划', 409)
    for rid, sha in value.get('revision_versions', {}).items():
        row = db.one('SELECT r.* FROM revisions r JOIN sections s ON r.section_id=s.id WHERE r.id=? AND s.project_id=?', (rid, pid))
        if not row or digest(row['document']) != sha:
            fail('PLAN_SOURCE_CHANGED', '计划使用的原正文版本不可用', 409)
        if independent:
            fail('PLAN_DRAFT_LINEAGE', '独立重写不能把旧正文整理当作原始事实', 409)
        if remote:
            from .writing_agent.provenance import revision_permissions
            revision_permissions(pid, rid)


def _cycle(edges, label):
    graph = {}
    for producer, consumer in edges:
        graph.setdefault(consumer, []).append(producer)
    done, path = set(), []
    def visit(identity):
        if identity in path:
            fail('PLAN_DEPENDENCY_CYCLE', label, path=path[path.index(identity):] + [identity])
        if identity in done:
            return
        path.append(identity)
        for source in graph.get(identity, []):
            visit(source)
        path.pop(); done.add(identity)
    for identity in graph:
        visit(identity)


def structural(pid, raw):
    try:
        plan = PlanDocument.model_validate(raw).model_dump()
    except ValidationError as error:
        fail('PLAN_STRUCTURE_INVALID', '全文方案不符合有界结构契约', errors=error.errors(include_url=False, include_context=False, include_input=False))
    if len(db.dumps(plan).encode('utf-8')) > 2_000_000:
        fail('PLAN_CAPACITY_EXCEEDED', '方案超过单版本容量，请拆分不必要任务')
    from .outline_binding import bind
    bind(pid,plan)
    groups = {key: {row['id']: row for row in plan[key]} for key in ('nodes', 'tasks', 'requirements', 'visuals', 'preparations')}
    all_ids = []
    for key, rows in groups.items():
        if len(rows) != len(plan[key]):
            fail('PLAN_DUPLICATE_ID', '方案实体编号重复', group=key)
        all_ids.extend(rows)
    if len(set(all_ids)) != len(all_ids):
        fail('PLAN_DUPLICATE_ID', '不同实体不能共用编号')
    nodes, tasks = groups['nodes'], groups['tasks']
    active = {row['id']: row for row in db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived'", (pid,))}
    sections = set()
    owned_tasks = Counter()
    for node in nodes.values():
        sid = node['section_id']
        if node['new_section']:
            other = db.one('SELECT id FROM sections WHERE id=?', (sid,))
            if other and sid not in active:
                fail('PLAN_SECTION_FOREIGN', '新目录身份已被占用')
        elif sid not in active:
            fail('PLAN_SECTION_FOREIGN', '计划目录不存在或不属于当前项目', section_id=sid)
        if node['heading_node_id']:
            section = active.get(sid)
            rev = documents.current(section) if section else None
            headings = [n for n in db.loads(rev['document'], {}).get('content',[]) if n.get('type') == 'heading' and n.get('attrs', {}).get('nodeId') == node['heading_node_id']] if rev else []
            if len(headings) != 1:
                fail('PLAN_HEADING_INVALID', '章内小节必须引用唯一的真实标题节点')
        else:
            if sid in sections:
                fail('PLAN_DUPLICATE_HEADING', '同一目录节点有多个内容所有者')
            sections.add(sid)
        if node['parent_id'] and node['parent_id'] not in nodes:
            fail('PLAN_NODE_PARENT', '小节父级不存在')
        if any(tid not in tasks or tasks[tid]['node_id'] != node['id'] for tid in node['task_ids']):
            fail('PLAN_TASK_OWNER', '段落任务必须属于它列出的目录位置')
        owned_tasks.update(node['task_ids'])
    if set(active) - sections:
        fail('PLAN_OUTLINE_INCOMPLETE', '方案必须覆盖全部现有目录，不能静默省略章节', section_ids=sorted(set(active)-sections))
    anchors=[(n['section_id'],n['heading_node_id']) for n in nodes.values() if n['heading_node_id']]
    if len(anchors)!=len(set(anchors)):fail('PLAN_DUPLICATE_HEADING','同一真实标题不能被两个计划节点持有')
    directory_edges=[(nodes[n['parent_id']]['section_id'],n['section_id']) for n in nodes.values() if n['parent_id'] and not n['heading_node_id']]
    _cycle(directory_edges,'计划映射后的实际目录存在循环')
    _cycle([(n['parent_id'], n['id']) for n in nodes.values() if n['parent_id']], '目录层级存在循环')
    for identity in nodes:
        cursor, depth = identity, 0
        while cursor:
            depth += 1; cursor = nodes[cursor]['parent_id']
            if depth > 6:
                fail('PLAN_DEPTH_EXCEEDED', '目录层级最多六层')
    for task in tasks.values():
        if task['node_id'] not in nodes or owned_tasks[task['id']] != 1:
            fail('PLAN_TASK_OWNER', '每项任务必须有且仅有一个内容所有者')
        if task['words_min'] > task['words_max']:
            fail('PLAN_WORD_RANGE', '建议字数下限不能高于上限')
        for key, collection in (('evidence_requirement_ids', 'requirements'), ('visual_ids', 'visuals')):
            if set(task[key]) - set(groups[collection]):
                fail('PLAN_UNKNOWN_REFERENCE', '任务引用了未知要求或图表', task_id=task['id'])
        kind = nodes[task['node_id']]['kind']
        if task['assertion'] in ('result', 'inference') and not task['evidence_requirement_ids'] and kind not in ('abstract', 'abstract_en', 'conclusion'):
            fail('PLAN_EVIDENCE_REQUIRED', '效果或推导任务必须明确依据要求', task_id=task['id'])
        if task['assertion']=='result' and kind not in ('abstract','abstract_en','conclusion'):
            required=[groups['requirements'][rid] for rid in task['evidence_requirement_ids'] if groups['requirements'][rid]['required']]
            if not any(set(r['source_types'])&{'execution','data','deployment'} for r in required):
                fail('PLAN_RESULT_OBLIGATION','实际结果任务需要不可跳过的真实结果依据',task_id=task['id'])
        for cid in task['claim_ids']:
            if not db.one('SELECT id FROM claim_versions WHERE id=? AND project_id=?', (cid, pid)):
                fail('PLAN_CLAIM_FOREIGN', '任务主张不属于本项目')
    for req in groups['requirements'].values():
        if len(req['expected_scope']) > 20 or any(not k.strip() or not v.strip() or len(k) > 100 or len(v) > 2000 for k,v in req['expected_scope'].items()):
            fail('PLAN_SCOPE_INVALID', '证据适用条件超出容量')
        for eid in req['evidence_ids']:
            from .writing_agent import evidence
            evidence.get(pid, eid)
    for visual in groups['visuals'].values():
        if visual['anchor_task_id'] not in tasks or visual['id'] not in tasks[visual['anchor_task_id']]['visual_ids']:
            fail('PLAN_VISUAL_ANCHOR', '图表必须有唯一首次解释任务并被该任务采用')
        if sum(visual['id'] in t['visual_ids'] for t in tasks.values()) != 1:
            fail('PLAN_VISUAL_DUPLICATE', '同一图表不能重复登记首次生成任务')
        if set(visual['requirement_ids']) - set(groups['requirements']):
            fail('PLAN_UNKNOWN_REFERENCE', '图表引用未知证据要求')
        if visual['artifact_id'] and not db.one('SELECT id FROM artifacts WHERE id=? AND project_id=?', (visual['artifact_id'], pid)):
            fail('PLAN_ASSET_FOREIGN', '图表资产不属于本项目')
    for prep in groups['preparations'].values():
        if set(prep['requirement_ids']) - set(groups['requirements']) or set(prep['visual_ids']) - set(groups['visuals']):
            fail('PLAN_UNKNOWN_REFERENCE', '准备项引用未知要求')
    edges = []
    for edge in plan['edges']:
        if edge['producer'] not in set(all_ids) or edge['consumer'] not in tasks:
            fail('PLAN_UNKNOWN_REFERENCE', '依赖必须引用已登记实体和消费任务')
        producer=next((row for key in groups for row in groups[key].values() if row['id']==edge['producer']),None)
        if any(key not in producer for key in edge['consumed_fields']):fail('PLAN_DEPENDENCY_FIELD','依赖的消费字段不存在')
        if edge['relation'] == 'follows_output':
            if edge['producer'] not in tasks:
                fail('PLAN_DEPENDENCY_TYPE', '正文依赖必须引用上游正文任务')
            edges.append((edge['producer'], edge['consumer']))
        if edge['relation'] in ('needs_result', 'needs_evidence') and edge['producer'] not in groups['requirements'] and edge['producer'] not in groups['preparations']:
            fail('PLAN_DEPENDENCY_TYPE', '材料依赖必须引用证据要求或准备项')
    _cycle(edges, '正文任务依赖存在循环')
    section_edges = [(nodes[tasks[a]['node_id']]['section_id'], nodes[tasks[b]['node_id']]['section_id']) for a,b in edges]
    _cycle([(a,b) for a,b in section_edges if a != b], '当前章节分组产生循环，请将交错任务拆为可执行小节')
    kinds={n['section_id']:n['kind'] for n in nodes.values() if not n['heading_node_id']}
    implicit=list(section_edges)
    body_sections={nodes[t['node_id']]['section_id'] for t in tasks.values() if kinds[nodes[t['node_id']]['section_id']] not in ('abstract','abstract_en','conclusion')}
    for sid,kind in kinds.items():
        if kind in ('conclusion','abstract','abstract_en'):implicit.extend((source,sid) for source in body_sections if source!=sid)
        if kind in ('abstract','abstract_en'):implicit.extend((source,sid) for source,k in kinds.items() if k=='conclusion' and source!=sid)
        if kind=='abstract_en':implicit.extend((source,sid) for source,k in kinds.items() if k=='abstract' and source!=sid)
    _cycle([(a,b) for a,b in implicit if a!=b],'实际执行依赖与摘要/结论规则形成循环')
    counts = Counter(nodes[t['node_id']]['section_id'] for t in tasks.values())
    if any(count > 60 for count in counts.values()):
        fail('PLAN_CAPACITY_EXCEEDED', '每个实际写作节最多60项任务，请拆为小节')
    for node in nodes.values():
        if not node['task_ids'] and not any(n['parent_id'] == node['id'] for n in nodes.values()):
            fail('PLAN_EMPTY_LEAF', '末级小节不能没有具体任务')
    ordered=[]
    def append_children(parent):
        for node in plan['nodes']:
            if node['parent_id']==parent:ordered.append(node);append_children(node['id'])
    append_children(None)
    plan['nodes']=ordered
    plan['tasks']=[tasks[tid] for node in ordered for tid in node['task_ids']]
    return plan


@db.atomic
def create(pid, raw, *, mode='outline', parent=None, task_id=None, source_lineage=None, frozen_basis=None, replace_lineage=False):
    security.require_project(pid)
    if frozen_basis is None:
        from .paper_plan_sources import assert_current
        assert_current(pid)
    if mode not in MODES:
        fail('PLAN_MODE_INVALID', '未知规划模式')
    inherited = get(pid, parent)['lineage'] if parent and not replace_lineage else {}
    sources = deepcopy(inherited)
    for key, value in (source_lineage or {}).items():
        sources.setdefault(key, {}).update(value)
    plan = structural(pid, raw)
    scope=frozen_basis or basis(pid)
    if scope.get('outline_revision_id')!=basis(pid).get('outline_revision_id'):fail('PLAN_OUTLINE_MISMATCH','提纲版本已变化',409)
    eids = {eid for req in plan['requirements'] for eid in req['evidence_ids']}
    heading_revisions=[active['current_revision_id'] for n in plan['nodes'] if n['heading_node_id'] for active in db.rows('SELECT current_revision_id FROM sections WHERE id=? AND project_id=?',(n['section_id'],pid)) if active['current_revision_id']]
    sources = lineage(pid, eids, revisions=heading_revisions, inherited=sources)
    validate_lineage(pid, sources, independent=mode == 'independent')
    identity = db.uid()
    db.execute('INSERT INTO paper_plan_revisions(id,project_id,parent_id,protocol,mode,content,content_hash,basis,lineage,task_id,created_at,outline_revision_id,requirement_snapshot_id,outline_basis_hash,execution_protocol) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               (identity,pid,parent,PROTOCOL,mode,db.dumps(plan),digest(plan),db.dumps(scope),db.dumps(sources),task_id,db.now(),scope.get('outline_revision_id'),scope.get('requirement_snapshot_id'),scope.get('outline_revision_id') and digest(scope['outline_meanings']),'paper.execution.v1' if scope.get('outline_revision_id') else None))
    result=get(pid,identity)
    if parent and not replace_lineage:
        from .paper_plan_preparation_receipts import inherit
        inherit(pid,get(pid,parent),result)
    if replace_lineage:
        db.execute('INSERT INTO paper_plan_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,identity,'sources_rebuilt',db.dumps({'audit_parent':parent,'policy':'全新规划，不发送或继承旧派生内容；重新核验全部任务'}),db.now()))
    return result


def record_review(pid, revision, raw, run_ids=()):
    plan = get(pid, revision)
    review = SemanticReview.model_validate(raw).model_dump()
    requirements = {r['id']:r for r in plan['content']['requirements']}
    if len({r['requirement_id'] for r in review['bindings']}) != len(review['bindings']):
        fail('PLAN_REVIEW_INVALID', '证据检查不能重复覆盖同一要求')
    for row in review['bindings']:
        req = requirements.get(row['requirement_id'])
        if not req or set(row['evidence_ids']) - set(req['evidence_ids']):
            fail('PLAN_REVIEW_INVALID', '核验引用了本要求未读取的依据')
        if row['status'] == 'supports' and not row['evidence_ids']:
            fail('PLAN_REVIEW_INVALID', '没有原始依据不能判定支持')
    for finding in review['findings']:
        if finding.get('severity') not in ('blocker','warning','info') or not str(finding.get('message','')).strip():
            fail('PLAN_REVIEW_INVALID', '规划审查问题格式无效')
    validate_lineage(pid, plan['lineage'], remote=True, independent=plan['mode']=='independent')
    report = {'content_hash':plan['content_hash'], 'semantic':review, 'run_ids':list(run_ids), 'checked_at':db.now(), 'lineage_hash':digest(plan['lineage'])}
    db.execute("UPDATE paper_plan_revisions SET validation=?,state='validated' WHERE id=? AND state IN ('candidate','validated')", (db.dumps(report),revision))
    return get(pid, revision)


def _receipt(pid, operation, key, request):
    row = db.one('SELECT * FROM paper_plan_receipts WHERE project_id=? AND operation=? AND key=?', (pid,operation,key))
    if row and row['request_hash'] != digest(request):
        fail('PLAN_IDEMPOTENCY_CONFLICT', '同一操作标识不能用于不同输入',409)
    return db.loads(row['result'],{}) if row else None


@db.atomic
def accept(pid, revision, expected_head, key):
    request = {'revision':revision,'expected_head':expected_head}
    replay = _receipt(pid,'accept',key,request)
    if replay:
        return {**replay,'idempotent_replay':True}
    plan = get(pid,revision)
    old_head = head(pid)
    if (old_head or {}).get('revision_id') != expected_head:
        fail('PLAN_VERSION_CONFLICT','活跃方案已变化，请比较后再采用',409,current_head=old_head)
    if plan['state'] not in ('validated','accepted'):
        fail('PLAN_REVIEW_REQUIRED','采用前需要完成独立的全文方案审查')
    report = plan['validation']; semantic = report.get('semantic',{})
    if report.get('content_hash') != plan['content_hash'] or not semantic.get('coverage_complete'):
        fail('PLAN_REVIEW_INCOMPLETE','方案检查不完整或已过期')
    blockers = [f for f in semantic.get('findings',[]) if f['severity']=='blocker']
    if blockers or plan['content']['unresolved_core']:
        fail('PLAN_CORE_UNRESOLVED','核心范围或已发现的规划阻塞尚未解决',findings=blockers,unresolved_core=plan['content']['unresolved_core'])
    if digest(basis(pid)) != digest(plan['basis']):
        fail('PLAN_VERSION_CONFLICT','规划基准的目录、规则或研究范围已变化',409)
    validate_lineage(pid,plan['lineage'],independent=plan['mode']=='independent')
    from .outline_binding import projection
    author=projection(pid)
    if author and plan.get('outline_revision_id')!=author['id']:fail('PLAN_OUTLINE_MISMATCH','全文方案不属于当前已投影提纲',409)
    from .paper_plan_sources import assert_current
    assert_current(pid)
    from .outline_binding import projection
    author=projection(pid)
    if author and plan.get('outline_revision_id')!=author['id']:fail('PLAN_OUTLINE_MISMATCH','全文方案不属于当前已投影提纲',409)
    content = structural(pid,plan['content']); nodes={n['id']:n for n in content['nodes']}
    from .paper_plan_runtime import requirement_status
    requirement_map={r['id']:r for r in content['requirements']}
    from .paper_plan_preparation_receipts import ready as preparation_ready
    core_missing=[p['id'] for p in content['preparations'] if p['block_scope']=='core' and not preparation_ready(pid,plan,p)]
    if core_missing:fail('PLAN_CORE_UNRESOLVED','核心准备项尚未满足，不能以限制说明代替',preparation_ids=core_missing)
    active = {s['id']:s for s in db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived'",(pid,))}
    for node in content['nodes']:
        sid=node['section_id']
        if node['heading_node_id']:
            continue
        parent=nodes[node['parent_id']]['section_id'] if node['parent_id'] else None
        if node['new_section'] and sid not in active:
            parent_section=active.get(parent)
            if parent_section and parent_section['current_revision_id']:
                fail('PLAN_MIGRATION_REQUIRED','已有正文下新增小节需要先建立标题迁移候选，或引用现有标题锚点',409,section_id=parent)
            db.execute('INSERT INTO sections(id,project_id,parent_id,title,kind,position,target_words,goal) VALUES(?,?,?,?,?,?,?,?)',
                       (sid,pid,parent,node['title'],node['kind'],len(active)+1,0,node['purpose']))
            active[sid]=security.require_section(sid)
    task_by_id={t['id']:t for t in content['tasks']}
    dependencies={sid:set() for sid in active}
    for edge in content['edges']:
        if edge['relation']!='follows_output':continue
        a=nodes[task_by_id[edge['producer']]['node_id']]['section_id']; b=nodes[task_by_id[edge['consumer']]['node_id']]['section_id']
        if a!=b:dependencies[b].add(a)
    from .writing_agent.common import state
    writing=state(pid); heads=deepcopy(writing['contracts']); projection_hashes={}
    old_core=db.one('SELECT content_json FROM thesis_core_versions WHERE id=? AND project_id=?',(writing['core_version_id'],pid)) if writing['core_version_id'] else None
    core_content=db.loads((old_core or {}).get('content_json'),{})
    desired_core={**core_content,'research_question':content['research_question'],'scope':content['work_scope'],'method':content['abstract_plan']['approach']}
    core_id=writing['core_version_id']
    if desired_core!=core_content:
        from .writing_agent.contracts import save_core
        core_id=save_core(pid,desired_core,core_id)['id']
    for position,node in enumerate(content['nodes'],1):
        if node['heading_node_id']:continue
        sid=node['section_id']; section_tasks=[t for t in content['tasks'] if nodes[t['node_id']]['section_id']==sid]
        words=sum((t['words_min']+t['words_max'])//2 for t in section_tasks)
        parent=nodes[node['parent_id']]['section_id'] if node['parent_id'] else None
        if plan.get('outline_revision_id'):
            position=active[sid]['position'];words=active[sid]['target_words'] or words
            dependencies[sid].update(db.loads(active[sid]['dependencies'],[]))
        db.execute('UPDATE sections SET title=?,kind=?,parent_id=?,position=?,goal=?,target_words=?,dependencies=? WHERE id=? AND project_id=?',
                   (node['title'],node['kind'],parent,position,node['purpose'],words,db.dumps(sorted(dependencies[sid])),sid,pid))
        contract={'goal':node['purpose'],'depends_on_sections':sorted(dependencies[sid]),'paper_plan_revision':revision,
                  'task_ids':[t['id'] for t in section_tasks], 'evidence_ids':list(dict.fromkeys(eid for req in content['requirements'] if req['id'] in {rid for t in section_tasks for rid in t['evidence_requirement_ids']} for eid in req['evidence_ids']))}
        cid=db.uid(); db.execute('INSERT INTO section_contract_versions VALUES(?,?,?,?,?,?,?)',
                    (cid,pid,sid,heads.get(sid),db.dumps(contract),digest(contract),db.now()))
        heads[sid]=cid; projection_hashes[sid]=digest(contract)
    db.execute('UPDATE writing_project_state SET contract_heads_json=?,core_version_id=?,revision=revision+1 WHERE project_id=?',(db.dumps(heads),core_id,pid))
    for zh,en in content['terminology'].items():
        if not zh.strip() or not en.strip() or len(zh)>300 or len(en)>1000:fail('PLAN_TERMINOLOGY_INVALID','术语需要完整且有界的中英文对应')
        db.execute('INSERT INTO terms VALUES(?,?,?,?) ON CONFLICT(project_id,zh) DO UPDATE SET en=excluded.en',(db.uid(),pid,zh,en))
    db.execute('UPDATE projects SET outline_revision=outline_revision+1,updated_at=? WHERE id=?',(db.now(),pid))
    adopted={'scope':basis(pid),'contract_heads':heads,'projection_hashes':projection_hashes,'compiler':COMPILER}
    if old_head and old_head['revision_id']!=revision:
        db.execute("UPDATE paper_plan_revisions SET state='superseded' WHERE id=?",(old_head['revision_id'],))
    db.execute("UPDATE paper_plan_revisions SET state='accepted',adopted_output=?,accepted_at=? WHERE id=?",(db.dumps(adopted),db.now(),revision))
    db.execute('INSERT INTO paper_plan_heads(project_id,revision_id,generation) VALUES(?,?,1) ON CONFLICT(project_id) DO UPDATE SET revision_id=excluded.revision_id,generation=generation+1',(pid,revision))
    reused=0
    if old_head and old_head['revision_id']!=revision and not get(pid,revision).get('outline_revision_id'):
        from .paper_plan_runtime import reuse_unchanged
        reused=reuse_unchanged(pid,get(pid,old_head['revision_id']),get(pid,revision))
        from .paper_plan_partial_rebase import reuse as reuse_partial
        reused+=reuse_partial(pid,get(pid,old_head['revision_id']),get(pid,revision))
    result={'revision_id':revision,'generation':head(pid)['generation'],'outline_revision':adopted['scope']['outline_revision'],'reused_checks':reused}
    db.execute('INSERT INTO paper_plan_receipts VALUES(?,?,?,?,?)',(pid,'accept',key,digest(request),db.dumps(result)))
    db.execute('INSERT INTO paper_plan_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,revision,'accepted',db.dumps({'previous':expected_head,'origin_plan_revision':revision}),db.now()))
    return result


def validate_current(pid, revision=None, *, remote=False, independent=False):
    from .outline_execution import running_plan
    frozen=running_plan(pid,revision,remote)
    if frozen:return frozen
    from .outline_binding import projection
    author=projection(pid,True)
    plan=get(pid,revision) if revision else current(pid)
    if author and (plan or {}).get('outline_revision_id')!=author['id']:fail('PLAN_OUTLINE_MISMATCH','请采用当前提纲对应的全文方案',409)
    if not plan:return None
    h=head(pid)
    if not h or h['revision_id']!=plan['id'] or plan['state']!='accepted':
        fail('PLAN_VERSION_CONFLICT','任务方案已被替代；保留旧结果，不能自动作为当前结果采用',409)
    if digest(basis(pid))!=digest(plan['adopted_output'].get('scope')):
        fail('PLAN_PROJECTION_DRIFT','目录、规则、研究范围或规划投影已变化，请建立计划变更候选',409)
    state=db.one('SELECT * FROM writing_project_state WHERE project_id=?',(pid,)) or {}
    if state.get('core_version_id')!=plan['adopted_output']['scope'].get('core_version_id'):
        fail('PLAN_PROJECTION_DRIFT','研究核心已变化',409)
    actual=db.loads(state.get('contract_heads_json'),{})
    for sid,cid in plan['adopted_output'].get('contract_heads',{}).items():
        if actual.get(sid)!=cid:fail('PLAN_PROJECTION_DRIFT','章节合同已被独立修改',409,section_id=sid)
    validate_lineage(pid,plan['lineage'],remote=remote,independent=independent)
    return plan


def change(pid, revision, raw, expected_hash, *, reason='作者调整'):
    old=get(pid,revision)
    if expected_hash!=old['content_hash']:fail('PLAN_VERSION_CONFLICT','编辑基准已变化',409)
    result=create(pid,raw,mode=old['mode'],parent=revision)
    before={t['id']:digest(t) for t in old['content']['tasks']}; after={t['id']:digest(t) for t in result['content']['tasks']}
    changed=sorted(identity for identity in before.keys()|after.keys() if before.get(identity)!=after.get(identity))
    from .paper_plan_runtime import semantic_hash
    sections={n['section_id'] for n in [*old['content']['nodes'],*result['content']['nodes']]}
    affected=sorted(sid for sid in sections if semantic_hash(old,sid)!=semantic_hash(result,sid))
    from .paper_plan_governance import impact
    result['impact']={'actions':impact(old,result),'changed_task_ids':changed,'affected_section_ids':affected,'reason':reason,'requires_review':True,
        'policy':'按局部语义、实际材料和消费字段核对，未改变内容的章节可复用有效检查'}
    db.execute('INSERT INTO paper_plan_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,result['id'],'changed',db.dumps(result['impact']),db.now()))
    return result


@db.atomic
def review_candidate(pid,revision):
    plan=get(pid,revision)
    if plan['state'] in ('candidate','validated'):return plan
    for row in db.rows("SELECT id FROM paper_plan_revisions WHERE project_id=? AND parent_id=? AND content_hash=? AND state IN ('candidate','validated') ORDER BY created_at DESC",(pid,revision,plan['content_hash'])):
        prior=get(pid,row['id'])
        if digest(prior['basis'])==digest(basis(pid)):
            validate_lineage(pid,prior['lineage'],remote=True)
            return prior
    return create(pid,plan['content'],mode=plan['mode'],parent=revision)


def save_incomplete(pid,content,task,source_lineage,body,problem):
    security.require_project(pid)
    # A typed but structurally invalid candidate is editable, never an execution head.
    from .paper_plan_models import IncompletePlanDocument
    document=IncompletePlanDocument.model_validate(content).model_dump()
    identity=db.uid()
    db.execute('INSERT INTO paper_plan_revisions(id,project_id,parent_id,protocol,mode,content,content_hash,basis,lineage,state,validation,task_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (identity,pid,body.get('parent'),PROTOCOL,body.get('mode','outline'),db.dumps(document),digest(document),db.dumps(body['basis']),db.dumps(source_lineage),'building',db.dumps({'structural_problem':problem,'semantic':{'coverage_complete':False,'findings':[{'severity':'blocker','message':'结构尚未通过，需先修订'}]}}),task['id'],db.now()))
    return get(pid,identity)
