"""Evidence-based automatic decisions; machine decisions never impersonate a human."""
import re,hashlib
from fastapi import HTTPException
from . import db,rule_engine
from .source_payload import source_hash

VERSION='rule-review-v2'
ACTIVE=('confirmed','machine_verified')
DIRECTIVE=re.compile(r'必须|不得|禁止|应当|建议|需要|不少于|不超过|不得超过|至少|至多|要求|应采用|应包括|应包含|应说明|应使用')
DOMAIN=re.compile(r'论文|摘要|关键词|参考文献|引用|文献综述|研究方法|研究背景|实验|数据|结果|结论|标题|正文|字体|字号|行距|页边距|缩进|图表|学术|抄袭|编造|剽窃')
EXAMPLE=re.compile(r'错误示例|反例|不合格示例|错误写法|以下为错误|正例|范例|例如|举例|❌|✅|错误[一二三四五六七八九十0-9]+[：:]|写作示范')
CONDITIONAL=re.compile(r'如果|除非|除.{0,20}外|当.{1,30}时|视情况|按.{1,20}类型|分别|或者|二选一')
GRADE=re.compile(r'[ABCDＡＢＣＤ]\s*级|评分范围|评级|达到.{0,12}等级',re.I)


def source_policy(pid):return db.setting('rule_source_policy:'+pid,{})

def authority(pid,source,policy=None,rule=None):
    from .rule_semantics import authority_override
    value=authority_override(db.setting('rule_source_authority:'+pid,{}),source,rule)
    return value or (policy if policy is not None else source_policy(pid)).get(source.get('file_id'),'course')


def local_candidates(source):
    from .rule_text_integrity import units
    result=[]
    flowing=source.get('method')=='windows_ocr' or str(source.get('source_file','')).lower().endswith('.pdf')
    for _,_,line in units(source['text'],flowing):
        line=line.strip()
        if 8<=len(line)<=12000 and DIRECTIVE.search(re.sub(r'\s+','',line)) and DOMAIN.search(re.sub(r'\s+','',line)):
            result.append({'source_id':source['id'],'quote':line,'statement':line,'modality':'pending','scope':'global','category':'content'})
    return result


def review_one(rule,source,policy,semantic=False,evidence=None):
    from .rule_ai import exact_quote
    from .rule_text_integrity import inspect_rule
    statement=rule['statement'].strip();signal=re.sub(r'\s+','',statement)
    if source.get('source_file','').startswith('MCP规则候选-'):return 'needs_resolution',{},['工具提取文本不是原出处，需关联真实原件或由用户明确新增要求']
    origin=db.loads(source.get('locator'),{}).get('extraction_origin') or source.get('method')
    if origin in {'windows_ocr','unverified_image_transcript','visual_transcription'}:
        return 'needs_resolution',{},['原图文字观察尚未逐字核对，不能仅凭OCR字面表达自动确认规范']
    if source.get('source_kind') in ('grading_criteria','research_publication','writing_sample'):
        return 'conditional_reference',{},['来源类型 '+source['source_kind']+' 保留为有来源的条件参考，未推定为本项目通用写作要求']
    integrity=inspect_rule(rule,source)
    if integrity['needs_attention']:return 'needs_resolution',{},[integrity['issue'],'条款完整性尚未通过，不按片段自动确认或归档']
    if rule['modality'] in ('example','counterexample'):
        return 'example',{},['保留原有正反例分类，不作为论文约束启用']
    rubric=bool(re.search(r'等级|评分|评价',source.get('source_file','')))
    if GRADE.search(signal):
        return 'conditional_reference',{},['评分等级或评价指标保留为条件参考；未推定本项目必须达到某一等级']
    quote=exact_quote(source['text'],evidence if semantic and evidence is not None else statement)
    if quote is None:return 'needs_resolution',{},['表述并非原文逐字条款，保留自动复核；未以相似度冒充证据']
    position=source['text'].find(quote);context=source['text'][max(0,position-80):position+len(quote)]
    if EXAMPLE.search(re.sub(r'\s+','',context)):
        return 'example',{},['保留正反例，不作为论文约束自动启用']
    if not semantic and (not DIRECTIVE.search(signal) or not DOMAIN.search(signal)):
        return 'knowledge',{},['知识说明或缺少明确规范表达，不作为硬性要求']
    from .rule_applicability import reference_use
    special=reference_use(statement)
    if special:return 'conditional_reference',{},[special[1]]
    if len(statement)>280 or CONDITIONAL.search(signal):
        return 'needs_resolution',{},['复杂条件或多段要求需要局部复核']
    if db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(rule['id'],)):
        return 'needs_resolution',{},['保留已有适用条件，交由局部复核']
    selected_authority=authority(rule['project_id'],source,policy,rule)
    if selected_authority=='reference':return 'knowledge',{},['该来源按项目政策仅作知识参考']
    inferred=rule_engine.infer(statement,rule['scope'])
    modality='recommended' if re.search(r'建议|宜|可以',signal) or selected_authority!='binding' or not DIRECTIVE.search(signal) else 'mandatory'
    reasons=['原文依据可逐字定位，语义审核保留数字、否定与限定条件' if semantic else '条款逐字存在于当前原文，保留数字、否定与限定条件','来源为约束依据' if selected_authority=='binding' else '课程资料按建议启用，未推定为学校强制要求']
    category='format' if inferred['checker']=='format_value' else rule['category']
    return 'machine_verified',{'state':'machine_verified','modality':modality,'scope':inferred['scope'],'checker':inferred['checker'],'rule_key':inferred['rule_key'],'value':db.dumps(inferred['value']),'category':category},reasons


def record(pid,before,after,source,outcome,reasons):
    db.execute('INSERT INTO rule_decisions(project_id,rule_id,version,source_hash,outcome,reasons,before_row,after_row,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(pid,before['id'],VERSION,source_hash(source),outcome,db.dumps(reasons),db.dumps(before),db.dumps(after),db.now()))


@db.atomic
def review_project(pid,source_ids=None):
    from .rule_generations import visible
    policy=source_policy(pid);counts={};changed=[]
    selected=set(source_ids) if source_ids is not None else None
    sources={s['id']:s for s in db.rows("SELECT s.*,f.sha256 AS file_sha256,f.name AS source_file,sp.kind AS source_kind,p.text AS page_text FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN file_source_profiles sp ON sp.file_id=f.id LEFT JOIN pages p ON p.id=s.page_id WHERE f.project_id=? AND f.active=1 AND f.role='rules' AND f.status='ready' AND (p.id IS NULL OR p.review_state!='not_applicable')",(pid,))}
    for rule in visible(pid,db.rows("SELECT * FROM rules WHERE project_id=? AND state IN ('candidate','machine_verified','reference_only') ORDER BY created_at,id",(pid,))):
        sid=rule['source_id']
        if selected is not None and sid not in selected:continue
        source=sources.get(sid)
        if not source:continue
        from .rule_text_integrity import inspect_rule
        complete=not inspect_rule(rule,source)['needs_attention']
        prior=db.one('SELECT * FROM rule_decisions WHERE rule_id=? AND restored=0 ORDER BY id DESC LIMIT 1',(rule['id'],))
        if source.get('source_kind') in ('grading_criteria','research_publication','writing_sample') and prior and ('来源类型 '+source['source_kind']) not in prior['reasons']:prior=None
        if prior and rule['checker']=='manual' and rule_engine.infer(rule['statement'],rule['scope'])['checker']!='manual' and not db.setting('rule_human_overlay:'+pid+':'+rule['id']):prior=None
        if complete and prior and prior['source_hash']==source_hash(source) and db.loads(prior['after_row'])==rule and rule['state']=='candidate' and prior['outcome'] in ('knowledge','example','conditional_reference'):
            db.execute("UPDATE rules SET state='reference_only' WHERE id=?",(rule['id'],))
            after=db.one('SELECT * FROM rules WHERE id=?',(rule['id'],))
            record(pid,rule,after,source,prior['outcome'],db.loads(prior['reasons'],[]));counts[prior['outcome']]=counts.get(prior['outcome'],0)+1;continue
        if complete and prior and prior['version']==VERSION and prior['source_hash']==source_hash(source) and db.loads(prior['after_row'])==rule:
            if not (rule['state']=='candidate' and rubric_candidate(rule,source)):
                counts[prior['outcome']]=counts.get(prior['outcome'],0)+1;continue
        outcome,updates,reasons=review_one(rule,source,policy)
        if outcome in ('knowledge','example','conditional_reference'):updates={'state':'reference_only'}
        if rule['state'] in ('machine_verified','reference_only') and not updates:
            db.execute("UPDATE rules SET state='candidate' WHERE id=?",(rule['id'],))
        if updates:
            merged={**rule,**updates}
            db.execute('UPDATE rules SET state=?,modality=?,scope=?,checker=?,rule_key=?,value=?,category=? WHERE id=?',tuple(merged[k] for k in ('state','modality','scope','checker','rule_key','value','category'))+(rule['id'],))
            changed.append(rule['id'])
        after=db.one('SELECT * FROM rules WHERE id=?',(rule['id'],))
        record(pid,rule,after,source,outcome,reasons);counts[outcome]=counts.get(outcome,0)+1
    # Same-level incompatible machine constraints are quarantined as a group.
    # Existing human choices retain priority. No arbitrary "newer file wins" rule.
    from . import rules
    for group in rules.conflicts(pid,mandatory_only=True):
        for item in group['rules']:
            before=db.one('SELECT * FROM rules WHERE id=?',(item['id'],))
            if before['state']!='machine_verified':continue
            db.execute("UPDATE rules SET state='candidate' WHERE id=?",(before['id'],))
            after=db.one('SELECT * FROM rules WHERE id=?',(before['id'],))
            record(pid,before,after,sources[before['source_id']],'conflict',['同适用范围存在不相容的强制要求，已按组隔离'])
    from .rule_duplicates import detect,merge
    merged=0
    for group in detect([r for r in __import__('app.rule_workspace',fromlist=['entries']).entries(pid) if r['state'] in ('confirmed','machine_verified')]):
        # Only the existing exact signature groups are eligible, never fuzzy matches.
        canonical=group.get('canonical_id')
        members=group.get('rules',[])
        if canonical and members:
            ids=[r['id'] for r in members if r['id']!=canonical]
            if ids:merge(pid,canonical,ids);merged+=len(ids)
    return {'outcomes':counts,'changed':len(changed),'merged':merged,'machine_verified':db.one("SELECT COUNT(*) n FROM rules WHERE project_id=? AND state='machine_verified'",(pid,))['n'],'requires_individual_confirmation':False}


def rubric_candidate(rule,source):
    return bool(GRADE.search(rule['statement']))


def current_decisions(pid,rule_ids=None):
    result={}
    for row in latest_decision_rows(pid,rule_ids):
        result[row['rule_id']]={'id':row['id'],'outcome':row['outcome'],'reasons':db.loads(row['reasons'],[]),'version':row['version'],'source_hash':row['source_hash']}
    return result


def latest_decision_rows(pid,rule_ids=None):
    if rule_ids is not None and not rule_ids:return []
    scope=' AND rule_id IN (SELECT value FROM json_each(?))' if rule_ids is not None else ''
    return db.rows('''SELECT d.* FROM rule_decisions d JOIN
        (SELECT rule_id,MAX(id) AS id FROM rule_decisions WHERE project_id=? AND restored=0'''+scope+''' GROUP BY rule_id) latest
        ON latest.id=d.id''',(pid,db.dumps(rule_ids)) if rule_ids is not None else (pid,))


@db.atomic
def restore(pid,decision_id):
    row=db.one('SELECT * FROM rule_decisions WHERE id=? AND project_id=? AND restored=0',(decision_id,pid))
    if not row:raise HTTPException(404,'自动审核记录不存在或已撤回')
    current=db.one('SELECT * FROM rules WHERE id=?',(row['rule_id'],));after=db.loads(row['after_row'])
    if current!=after:raise HTTPException(409,'条款已有后续修改，不能覆盖')
    before=db.loads(row['before_row'])
    for key in ('statement','source_id','state','modality','scope','checker','rule_key','value','category','decision_note'):
        db.execute('UPDATE rules SET '+key+'=? WHERE id=?',(before[key],row['rule_id']))
    db.execute('UPDATE rule_decisions SET restored=1 WHERE id=?',(decision_id,))
    db.audit(pid,'restore_machine_review',{'decision_id':decision_id,'rule_id':row['rule_id']})
    return {'restored':row['rule_id']}


def machine_valid(rule):
    row=db.one('SELECT * FROM rule_decisions WHERE rule_id=? AND restored=0 ORDER BY id DESC LIMIT 1',(rule['id'],))
    source=db.one('SELECT s.*,f.sha256 AS file_sha256,f.name AS source_file,sp.kind AS source_kind,p.text AS page_text FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN file_source_profiles sp ON sp.file_id=f.id LEFT JOIN pages p ON p.id=s.page_id WHERE s.id=?',(rule['source_id'],))
    return machine_matches(rule,row,source)


def machine_matches(rule,row,source,receipt_snapshot=None,signature_inputs=None):
    if not row or row['outcome']!='machine_verified':return False
    if not source or row['source_hash']!=source_hash(source):return False
    if source.get('source_kind') in ('grading_criteria','research_publication','writing_sample'):return False
    from .rule_source_context import requires_original_comparison
    if requires_original_comparison(source):return False
    from .rule_text_integrity import inspect_rule
    if inspect_rule(rule,source)['needs_attention']:return False
    from . import ai_autopilot as auto
    receipt=receipt_snapshot if receipt_snapshot is not None else auto.receipt(rule['project_id'],'rule',rule['id'])
    if receipt.get('decision_method')=='scoped-source-review-v1' or receipt.get('signature_version')=='rule.source_context.v2':
        expected=auto.rule_signature(rule,source,signature_inputs['condition'],signature_inputs['policy']) if signature_inputs is not None else auto.rule_fingerprint(rule,auto.rule_source(rule))
        if receipt.get('fingerprint')!=expected:return False
    after=db.loads(row['after_row'],{})
    return all(rule.get(k)==after.get(k) for k in ('statement','state','modality','scope','checker','rule_key','value','category','operations','source_id'))


from .rule_snapshot import read_snapshot

@read_snapshot()
def machine_validity(pid,items):
    """One source/condition/receipt snapshot; no per-rule database lookup."""
    if not items:return {}
    decision_rows=db.rows('''SELECT d.*, CASE WHEN row_number() OVER (ORDER BY d.id)=1 THEN (SELECT value FROM settings WHERE key=?) END AS snapshot_policy, CASE WHEN row_number() OVER (ORDER BY d.id)=1 THEN (SELECT value FROM settings WHERE key=?) END AS snapshot_authorities FROM rule_decisions d JOIN (SELECT rule_id,MAX(id) AS id FROM rule_decisions WHERE project_id=? AND restored=0 GROUP BY rule_id) latest ON latest.id=d.id''',('rule_source_policy:'+pid,'rule_source_authority:'+pid,pid))
    policy={};authorities={};decisions={}
    for row in decision_rows:
        selected_policy=row.pop('snapshot_policy');selected_authorities=row.pop('snapshot_authorities')
        if selected_policy is not None:policy=db.loads(selected_policy,{})
        if selected_authorities is not None:authorities=db.loads(selected_authorities,{})
        decisions[row['rule_id']]=row
    ids=[r['id'] for r in items];sources={};receipts={};conditions={}
    from .rule_semantics import authority_override
    for offset in range(0,len(ids),400):
        batch=ids[offset:offset+400];marks=','.join('?' for _ in batch)
        rows=db.rows("SELECT s.*,f.sha256 AS file_sha256,f.name AS source_file,f.role,f.active,f.egress,p.text AS page_text,p.page_number,p.images,p.notes,p.review_state,sp.kind AS source_kind,r.id AS snapshot_rule_id,r.statement AS snapshot_statement,rc.expression AS snapshot_condition,receipt.value AS receipt_json FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id LEFT JOIN file_source_profiles sp ON sp.file_id=f.id JOIN rules r ON r.source_id=s.id LEFT JOIN rule_conditions rc ON rc.rule_id=r.id LEFT JOIN settings receipt ON receipt.key=('ai_autopilot:'||f.project_id||':rule:'||r.id) WHERE f.project_id=? AND r.project_id=? AND r.id IN ("+marks+")",(pid,pid,*batch))
        for row in rows:
            rid=row.pop('snapshot_rule_id');statement=row.pop('snapshot_statement');expr=row.pop('snapshot_condition')
            conditions[rid]={'expression':expr} if expr is not None else None
            receipts[rid]=db.loads(row.pop('receipt_json'),{})
            row['_authority_override']=authority_override(authorities,row,{'id':rid,'statement':statement});sources[rid]=row
    return {rule['id']:machine_matches(rule,decisions.get(rule['id']),sources.get(rule['id']),receipts.get(rule['id'],{}),{'condition':conditions.get(rule['id']),'policy':policy}) for rule in items}


def page_hash(page):return hashlib.sha256(db.dumps([page['text'],[(s['id'],source_hash(s)) for s in db.rows('SELECT s.*,f.sha256 AS file_sha256 FROM sources s JOIN files f ON f.id=s.file_id WHERE s.page_id=? ORDER BY s.id',(page['id'],))]]).encode()).hexdigest()


def page_covered(page):
    row=db.one('SELECT * FROM rule_page_checks WHERE page_id=?',(page['id'],))
    from .rule_extraction_coverage import VERSION as coverage_version
    from .material_visual_coverage import unread_pages
    if any(p['page_id']==page['id'] for p in unread_pages(page['file_id'])):return False
    if row and (row['method']=='complete_source_work_items' or row['method'].startswith('document-rule')) and not row['method'].endswith(':'+coverage_version):return False
    return bool(row and row['outcome']=='machine_covered' and row['content_hash']==page_hash(page))


def update_page_coverage(pid,task=None):
    from .rule_pipeline import source_scope
    from .rule_extraction_coverage import VERSION as coverage_version,current_receipt
    # One projection per table keeps large workspaces off thousands of separate
    # connections, without holding a write transaction over the whole project.
    with db.read_session():
        grouped={}
        for source in source_scope(pid):
            if source['page_id']:grouped.setdefault(source['page_id'],[]).append(source)
        if not grouped:return
        page_ids=db.dumps(list(grouped))
        work={}
        for row in db.rows("SELECT source_id,source_hash,part_start,part_end,result FROM rule_work_items WHERE project_id=? AND state IN ('completed_empty','completed_with_rules') ORDER BY part_start",(pid,)):
            if current_receipt(row):work.setdefault((row['source_id'],row['source_hash']),[]).append(row)
        pages={p['id']:p for p in db.rows('SELECT id,text FROM pages WHERE id IN (SELECT value FROM json_each(?))',(page_ids,))}
        page_sources={}
        for source in db.rows('SELECT s.*,f.sha256 AS file_sha256 FROM sources s JOIN files f ON f.id=s.file_id WHERE s.page_id IN (SELECT value FROM json_each(?)) ORDER BY s.id',(page_ids,)):
            page_sources.setdefault(source['page_id'],[]).append((source['id'],source_hash(source)))
        progress=None
        if task:
            from .ai_autopilot_progress import PreparationProgress
            progress=PreparationProgress(task,'核对原页覆盖',len(grouped),35)
        for index,(page_id,sources) in enumerate(grouped.items(),1):
            if progress:progress.update(index)
            complete=True
            for source in sources:
                end=0
                for row in work.get((source['id'],source_hash(source)),[]):
                    if row['part_start']>end:break
                    end=max(end,row['part_end'])
                if end<len(source['text']):complete=False;break
            page=pages.get(page_id)
            if complete and page and page['text'].strip():
                fingerprint=hashlib.sha256(db.dumps([page['text'],page_sources.get(page_id,[])]).encode()).hexdigest()
                db.execute('INSERT OR REPLACE INTO rule_page_checks VALUES(?,?,?,?,?)',(page_id,fingerprint,'complete_source_work_items:'+coverage_version,'machine_covered',db.now()))
            elif not complete:
                db.execute("DELETE FROM rule_page_checks WHERE page_id=? AND method LIKE 'complete_source_work_items%'",(page_id,))
