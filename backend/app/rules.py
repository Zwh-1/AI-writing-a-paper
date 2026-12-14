import re
from fastapi import HTTPException
from . import db
NUM={'一':1,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10,'二十':20,'三十':30}
def extract(pid):
    """Local candidate extraction shares the same original-input view as AI extraction."""
    from .rule_original_inputs import prepare
    from .rule_pipeline import source_scope
    from .rule_extraction_coverage import classification_issue
    from .rule_engine import infer,DEFAULT_OPERATIONS
    from .rule_duplicates import source_duplicate
    from .rule_text_integrity import units
    prepared=prepare(pid);added=0
    for source in source_scope(pid):
        flowing=source.get('method') in ('windows_ocr','ocr_complete') or str(source.get('source_file','')).lower().endswith('.pdf')
        for _,_,literal in units(source['text'],flowing):
            if not 3<=len(literal.strip())<=12000:continue
            inferred=infer(literal)
            compact=re.sub(r'\s+','',literal)
            explicit_format=bool(re.search(r'关键词|字号|字体|行距|页边距|缩进|上标|图表|表格',compact) and re.search(r'\d|小[一二三四五六]|[一二三四五六]号|宋体|黑体|楷体|仿宋',compact))
            if not classification_issue(literal,'knowledge',source['text']) and inferred['checker']=='manual' and not explicit_format:continue
            if source_duplicate(pid,source['id'],literal):continue
            category='format' if inferred['checker']=='format_value' else 'reference' if '参考文献' in re.sub(r'\s+','',literal) else 'content'
            db.execute('INSERT INTO rules(id,project_id,source_id,category,scope,statement,modality,checker,rule_key,value,decision_note,created_at,operations) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (db.uid(),pid,source['id'],category,inferred['scope'],literal,'pending',inferred['checker'],inferred['rule_key'],db.dumps(inferred['value']),
                 '本地按完整原文识别的候选，尚未完成语义分类或采用；原文：'+literal,db.now(),db.dumps(DEFAULT_OPERATIONS)))
            added+=1
    return {'added':added,'prepared_originals':prepared['created'],'provider_calls':0}

def conflicts(pid,mandatory_only=False,items=None):
    where=" AND state IN ('confirmed','machine_verified') AND modality='mandatory'" if mandatory_only else " AND state NOT IN ('rejected','reference_only') AND modality NOT IN ('example','counterexample')"
    from .rule_generations import visible
    from .rule_precedence import resolve,incompatible
    from .rule_constraints import family
    if items is None:working=visible(pid,db.rows("SELECT r.*,rc.expression AS condition_expression FROM rules r LEFT JOIN rule_conditions rc ON rc.rule_id=r.id WHERE r.project_id=?"+where,(pid,)))
    else:working=[{**r,'condition_expression':db.dumps(r.get('conditions',{}))} for r in items if (r['state'] in ('confirmed','machine_verified') and r['modality']=='mandatory' if mandatory_only else r['state'] not in ('rejected','reference_only') and r['modality'] not in ('example','counterexample'))]
    selected,_=resolve(pid,working)
    groups={}
    from .rule_semantics import compile_rule,effective
    for original in selected:
        sem=original.get('routing') or compile_rule({**original,'conditions':db.loads(original.get('condition_expression'),original.get('conditions',{}))})
        if original.get('checker')=='manual' and not sem.get('compiled_check'):continue
        keys=('id','project_id','source_id','statement','scope','category','modality','state','checker','rule_key','value','operations','decision_note','created_at','source_precedence','source_file','source_file_id','source_page_id','page_number','edit_revision')
        r={k:original[k] for k in keys if k in original}
        r['conditions']=db.loads(original.get('condition_expression'),original.get('conditions',{}))
        r=effective(r,sem)
        if r.get('checker')=='manual':continue
        groups.setdefault(family(r),[]).append(r)
    result=[]
    for key,items in groups.items():
        involved={};edges=[]
        for i,a in enumerate(items):
            for b in items[i+1:]:
                if incompatible(a,b):
                    involved[a['id']]=a;involved[b['id']]=b
                    edges.append({'left':a['id'],'right':b['id'],'reason':'作用对象和条件重叠，约束交集为空'})
        if involved:result.append({'key':key,'scope':next(iter(involved.values()))['scope'],'rules':list(involved.values()),'edges':edges})
    return result
@db.atomic
def publish(pid,*,approved_source_retirements=()):
    from .rule_workspace import diagnostics
    status=diagnostics(pid,**({'approved_source_retirements':approved_source_retirements} if approved_source_retirements else {}))
    if status['blockers']:raise HTTPException(422,status['blockers'][0])
    from .rule_generations import visible
    rr=visible(pid,db.rows("SELECT * FROM rules WHERE project_id=? AND state IN ('confirmed','machine_verified') AND modality IN ('mandatory','recommended')",(pid,)))
    version=db.one('SELECT COALESCE(MAX(version),0)+1 AS n FROM rule_packages WHERE project_id=?',(pid,))['n'];rid=db.uid()
    for row in rr:
        condition=db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(row['id'],));row['conditions']=db.loads(condition['expression'],{}) if condition else {}
    from .rule_precedence import resolve
    rr,resolutions=resolve(pid,rr)
    from .rule_semantics import source_contexts,compile_rule
    contexts=source_contexts(pid,rr)
    from .rule_semantics import adopted_overrides
    rr,_=adopted_overrides(pid,rr,contexts)
    rr=[{**r,'semantics':compile_rule(r,contexts.get(r.get('source_id'))),
         'source_context_hash':contexts.get(r.get('source_id'),{}).get('context_hash')} for r in rr]
    dependencies={b['source_id'] for r in rr for b in r['semantics'].get('context_bindings',[])}
    dependencies|={r['semantics']['context']['source_id'] for r in rr if (r['semantics'].get('context') or {}).get('source_id')}
    if not dependencies<=set(contexts):contexts=source_contexts(pid,rr)
    source_snapshot=__import__('app.security',fromlist=['put_blob']).put_blob(db.dumps({'schema':'rule.source.context.snapshot.v1','project_id':pid,'sources':contexts}).encode())
    for row in rr:
        if row.get('source_id'):row['source_context_ref']={'blob':source_snapshot,'source_id':row['source_id']}
    manifest=db.rows("SELECT id,sha256,egress FROM files WHERE project_id=? AND role='rules' AND active=1",(pid,))
    with db.transaction() as c:
        c.execute('INSERT INTO rule_packages VALUES(?,?,?,?,?,?)',(rid,pid,version,db.dumps(rr),db.dumps(manifest),db.now()))
        c.execute('UPDATE projects SET rule_package_id=?,updated_at=? WHERE id=?',(rid,db.now(),pid))
        db.set_setting('rule_package_source_snapshot:'+pid+':'+rid,source_snapshot)
        c.execute("UPDATE sections SET stale=1,stale_reason='规则已更新' WHERE project_id=? AND current_revision_id IS NOT NULL",(pid,))
    from .writing_agent.impact import changed
    changed(pid,'rule_package',rid,'论文规则包已更新')
    db.audit(pid,'publish_rules',{'id':rid,'version':version});return {'id':rid,'version':version,'rule_count':len(rr)}
def applicable(package,section,operation,*,stage='compose',document_kind='graduation_thesis',output_profile=None):
    from .rule_application_plan import build
    result=build(package,section,operation,stage=stage,document_kind=document_kind,output_profile=output_profile)['applicable']
    from .rule_text_repair import affected_snapshot
    affected=affected_snapshot(package['project_id'],result)
    if affected:raise HTTPException(422,{'code':'RULE_TEXT_INCOMPLETE','message':'当前规则包含已撤回的残缺条款，请先更新规则包','rule_ids':affected})
    return result
