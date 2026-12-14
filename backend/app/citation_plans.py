"""Versioned planning. A confirmed plan is immutable, authoring overlays are independent."""
import re
from fastapi import HTTPException
from . import db, security, literature_evidence
from .citation_sources import basis, catalogue, choose, digest, head, ranges, require, seeds, text, version

PROJECT_KINDS={'code':'code_observation','test_definition':'test_definition','execution':'test_run','deployment':'deployment','data':'data_result','author':'author_statement','material':'material_observation'}
RELATIONS=('direct','partial','background','comparison','counterexample')
FIELDS=('question','object','method','dataset','metric','baseline','result','limitation','use','secondary')


def record(pid,target,value):
    db.execute('INSERT INTO citation_review_events VALUES(?,?,?,?,?)',(db.uid(),pid,target,db.dumps(value),db.now()))


def working(pid):
    upstream,plan=basis(pid);books=catalogue(pid);info=head(pid)
    for row in db.rows('SELECT * FROM reading_card_revisions WHERE project_id=? ORDER BY rowid',(pid,)):
        if row['reference_id'] in books:
            book=books[row['reference_id']];card=db.loads(row['content'],{})
            card['stale']=card['identity']!=book['identity'] or card['parse_id']!=book['parse_id']
            book['card']=card
    defaults={c['id']:c for c in seeds(pid,plan)}
    claims=dict(defaults)
    for row in db.rows('SELECT content FROM citation_claims WHERE project_id=? ORDER BY rowid',(pid,)):
        item=db.loads(row['content'],{});key=item['id']
        if item.get('origin_hash') and item['origin_hash']!=defaults.get(key,{}).get('origin_hash'):
            item['upstream_changed']=True
            item['replacement']=defaults.get(key)
        claims[key]=item
    assignments={row['id']:db.loads(row['content'],{}) for row in db.rows('SELECT * FROM citation_assignments WHERE project_id=? ORDER BY rowid',(pid,))}
    token=digest([upstream,info,[(k,b['identity'],b['revision'],b['eligible'],b['egress'],b['parse_id']) for k,b in books.items()],claims])
    return {'head':info,'token':token,'upstream':upstream,'books':books,'claims':claims,'assignments':assignments}


def check_edit(pid,body):
    require(not security.require_project(pid)['archived'],'归档项目只可查看',409)
    w=working(pid)
    require(body.get('token')==w['token'],'草稿、提纲或来源已变化，请刷新后对照',409)
    require(not w['head']['paused'],'引用计划已暂停写入',409)
    return w


def touch(pid,action,identity):
    db.execute('INSERT INTO citation_plan_heads(project_id,generation) VALUES(?,1) ON CONFLICT(project_id) DO UPDATE SET generation=generation+1',(pid,))
    db.audit(pid,'citation_planning_'+action,{'id':identity})
    return {'id':identity}


def store_claim(pid,c):
    db.execute('INSERT INTO citation_claims VALUES(?,?,?,?) ON CONFLICT(project_id,id) DO UPDATE SET section_id=excluded.section_id,content=excluded.content',(pid,c['id'],c['section_id'],db.dumps(c)))


def save_card(pid,rid,body):
    w=check_edit(pid,body);b=w['books'].get(rid);require(b,'书目不存在',404)
    fields=body.get('fields',{});require(isinstance(fields,dict),'阅读卡格式有误')
    state=choose(body.get('state'),('screened','read','excluded'))
    selected=ranges(pid,b,body);require(state!='read' or selected,'请先选择已阅读的原文范围')
    key=db.uid();note=text(body,'note',state=='excluded')
    risk=choose(body.get('risk','normal'),('normal','correction','retraction','distinct','duplicate'))
    require(risk=='normal' or note,'请记录更正、撤回或重复判断的依据')
    entry={'id':key,'identity':b['identity'],'parse_id':b['parse_id'],'file_id':b['file_id'],'revision':b['revision'],
        'fields':{k:text(fields,k) for k in FIELDS},'note':note,'risk':risk,'state':state,'ranges':selected,
        'expression':choose(body.get('expression','interpretation'),('quote','paraphrase','interpretation'))}
    if entry['expression']!='interpretation':require(selected,'摘录和转述必须关联原文')
    if entry['expression']=='quote':
        require(all(not v or any(v in r['quote'] for r in selected) for v in entry['fields'].values()),'摘录内容必须逐字来自所选原文')
    db.execute('INSERT INTO reading_card_revisions VALUES(?,?,?,?,?)',(key,pid,rid,db.dumps(entry),db.now()))
    return touch(pid,'card',key)


def save_claim(pid,key,body):
    w=check_edit(pid,body);old=w['claims'].get(key,{})
    require(old or key=='new','论点不属于本项目',404)
    sid=text(body,'section_id',True);require(any(s['id']==sid for s in w['upstream']['sections']),'请选择本项目有效章节')
    if old.get('upstream_changed'):
        require(body.get('resolve') is True,'请先核对任务变化',409)
        old=old.get('replacement') or {}
    kind=choose(body.get('evidence_type'),['literature',*PROJECT_KINDS]);required=body.get('required',True)
    require(type(required) is bool,'请选择是否必需')
    status=choose(body.get('status','open'),('open','omit','needs_reading'))
    note=text(body,'note',status=='omit' or not required or bool(old and (sid!=old['section_id'] or kind!=old['evidence_type'] or old['claim_text']!=body.get('claim_text'))))
    if old.get('origin_hash'):require((old.get('unassigned') or sid==old['section_id']) and kind==old['evidence_type'],'请在提纲中调整任务所属章节或证据类型')
    if key=='new':key=db.uid()
    if status=='omit':require(not any(a['claim_id']==key and a['locked'] for a in w['assignments'].values()),'请先处理锁定的关联')
    c={**old,'id':key,'section_id':sid,'claim_text':text(body,'claim_text',True),'evidence_type':kind,'status':status,
        'priority':choose(body.get('priority','normal'),('high','normal','low')),'required':required,'note':note,'project_evidence':[]}
    ids=body.get('evidence_ids',[]);require(isinstance(ids,list) and len(ids)<=40,'项目依据数量无效')
    for eid in ids:
        require(isinstance(eid,str) and kind in PROJECT_KINDS,'项目证据类型无效')
        from .writing_agent.evidence import get
        e=get(pid,eid);require(e['kind']==PROJECT_KINDS[kind] and e['version_current'] and e['validity']=='current','证据类型或版本不符合当前论点')
        c['project_evidence'].append([eid,e['payload_hash']])
    if old.get('unassigned'):c['unassigned']=False
    if ids:c['reviewer']=text(body,'reviewer',True);require(note,'请记录项目证据核对说明')
    store_claim(pid,c);record(pid,key,{'before':old,'after':c})
    return touch(pid,'claim',key)


def risk_issues(value,selected,conditions=''):
    quote='\n'.join(r['quote'] for r in selected)
    issues=literature_evidence.assess(value,quote)['issues']
    issues=[x for x in issues if x!='literal_quotation_located_attribution_requires_check']
    if re.search('相关|correlat|associat',quote,re.I) and re.search('导致|引起|cause[s]?\\b',value,re.I) and not re.search('因果|导致|caus',quote,re.I):issues.append('相关性不能推为因果')
    if re.search('所有场景|无条件|普遍适用|任何情形|universally',value,re.I) and not re.search('所有场景|普遍适用|universally',quote,re.I):issues.append('适用范围扩大')
    if re.search('二手|转引|引自|as cited in',quote,re.I) and not re.search('二手|转引|引自|as cited in',value,re.I):issues.append('须标明二手转引')
    for limitation in re.findall(r'(?:未能|并未|没有|不支持|不能|无法|未)([\u3400-\u9fff]{2,10})',quote):
        if limitation in value and not re.search(r'(?:未能|并未|没有|不支持|不能|无法|未)'+re.escape(limitation),value):issues.append('原文否定或限制被删除')
    if conditions and conditions not in value:issues.append('正文须保留限定语「'+conditions+'」')
    return issues


def binding(claim,book):
    return digest([claim,book['identity'],book['parse_id'],book['egress'],book.get('card',{}).get('id'),book['duplicates']])


def store_assignment(pid,a):
    args=(pid,a['id'])
    db.execute('INSERT INTO citation_assignments VALUES(?,?,?,?,?) ON CONFLICT(project_id,id) DO UPDATE SET claim_id=excluded.claim_id,reference_id=excluded.reference_id,content=excluded.content',(*args,a['claim_id'],a['reference_id'],db.dumps(a)))
    db.execute('DELETE FROM citation_assignment_ranges WHERE project_id=? AND assignment_id=?',args)
    for r in a['ranges']:db.execute('INSERT INTO citation_assignment_ranges VALUES(?,?,?,?)',(*args,r['id'],db.dumps(r)))


def save_assignment(pid,key,body):
    w=check_edit(pid,body);old=w['assignments'].get(key)
    require(old or key=='new','找不到关联',404)
    if old and old['locked']:
        require(body.get('unlock') is True,'请先解锁该关联',409)
        old['locked']=False;record(pid,key,{'unlock':text(body,'note',True)});store_assignment(pid,old)
        return touch(pid,'unlock',key)
    c=w['claims'].get(text(body,'claim_id',True));ref=text(body,'reference_id',True);b=w['books'].get(ref)
    require(c and c['evidence_type']=='literature' and c['status']!='omit' and b,'请选择有效的文献需求和项目书目')
    require(not c.get('upstream_changed'),'请核对变更后的任务',409)
    status=choose(body.get('status','candidate'),('candidate','needs_reading','rejected'))
    selected=ranges(pid,b,body) if status!='rejected' else []
    relation=choose(body.get('relation','direct'),RELATIONS)
    if key=='new':key=db.uid()
    a={'id':key,'claim_id':c['id'],'section_id':c['section_id'],'reference_id':ref,'relation':relation,
       'conditions':text(body,'conditions'),'limitations':text(body,'limitations'),'wording':text(body,'wording'),
       'note':text(body,'note',status=='rejected'),'locked':body.get('locked') is True and status!='rejected',
       'ranges':selected,'status':status,'binding':binding(c,b),'card_id':b.get('card',{}).get('id')}
    for other in w['assignments'].values():
        if other['id']!=key and 'rejected' not in (other['status'],status):
            require(any(a[f]!=other[f] for f in ('claim_id','reference_id','relation','ranges')),'相同的论点和证据已关联',409)
    store_claim(pid,c);store_assignment(pid,a);record(pid,key,{'before':old,'after':a})
    return touch(pid,'assignment',key)


def verify_ranges(pid,a,c,b):
    require(c and b and c['status']!='omit' and a['binding']==binding(c,b),'论点或来源已变化，请重选证据',409)
    card=b.get('card',{});meta=b['metadata']
    require(card.get('state')!='excluded' and not card.get('stale') and card.get('risk')!='duplicate','阅读卡已停用或需重新核对',409)
    require(not b['duplicates'] or card.get('risk') in ('distinct','correction','retraction'),'疑似重复书目，请在阅读卡记录核对结论')
    require(a['ranges'] and b['eligible'] and meta.get('scope') not in ('abstract','abstract_only','metadata_only'),'只有摘要或缺少可用原文，须补读')
    require(ranges(pid,b,a)==a['ranges'],'原文已变化，请重新定位',409)
    if a.get('evidence_ids'):
        from .writing_agent.evidence import get
        require(len(a['ranges'])==len(a['evidence_ids']),'证据范围不完整',409)
        for r,eid in zip(a['ranges'],a['evidence_ids']):
            e=get(pid,eid)
            require(e['version_current'] and e['validity']=='current' and e['origin_id']==r['id'] and e['kind']=='literature','引文证据失效，请重新核对',409)
    if card.get('risk') in ('retraction','correction') or meta.get('retracted') or meta.get('status') in ('retracted','corrected'):
        require(a['relation'] in ('background','counterexample') and re.search('撤回|撤稿|更正',a['wording']),'撤回或更正资料只能明确说明该事件')


def review_assignment(pid,key,body):
    w=check_edit(pid,body);a=w['assignments'].get(key);require(a,'未找到计划关联',404)
    decision=choose(body.get('decision'),('verified','rejected','needs_reading'))
    if decision=='verified':
        verify_ranges(pid,a,w['claims'][a['claim_id']],w['books'][a['reference_id']])
        require(a['wording'] and (a['relation']!='partial' or a['conditions']),'请填写计划写法，部分支持需注明在正文保留的限定语')
        require(body.get('quotes')==[r['quote'] for r in a['ranges']],'请逐条核对全部引句')
        issues=risk_issues(a['wording'],a['ranges'],a['conditions']);require(not issues,'请先修正计划写法 '+', '.join(issues))
        if not a.get('evidence_ids'):
            from .writing_agent.evidence import create
            a['evidence_ids']=[]
            for r in a['ranges']:
                src=r['origin']=='source';loc={'char_start':r['start'],'char_end':r['end']} if src else {'start':r['start'],'end':r['end'],'before':0,'after':0,'max_chars':max(16000,len(r['quote']))}
                e=create(pid,{'kind':'literature','origin_type':'source' if src else 'knowledge_unit','origin_id':r['id'],'locator':loc})
                a['evidence_ids'].append(e['id'])
    else:require(not a['locked'] or decision!='rejected','请先解锁')
    a.update(status=decision,reviewer=text(body,'reviewer',True),review_note=text(body,'note',True),reviewed_at=db.now())
    store_assignment(pid,a);record(pid,key,a)
    return touch(pid,'review',key)


def assess(pid,w):
    issues=[];approved=[];ready=set();valid_sections={s['id'] for s in w['upstream']['sections']}
    def gap(c,reason,aid=None,block=True):
        issues.append({'claim_id':c['id'],'section_id':c['section_id'],'assignment_id':aid,'reason':reason,'blocking':block})
    for a in w['assignments'].values():
        c=w['claims'][a['claim_id']]
        if a['status']=='rejected' or c['status']=='omit':continue
        if a['status']!='verified':
            gap(c,'关联待补读或核查',a['id'],a['locked'] or a['relation']=='counterexample');continue
        try:verify_ranges(pid,a,c,w['books'].get(a['reference_id']))
        except HTTPException as e:
            gap(c,str(e.detail),a['id']);continue
        approved.append(a)
        if a['relation']!='counterexample':ready.add(c['id'])
    for c in w['claims'].values():
        if c['status']=='omit':continue
        if c.get('upstream_changed') or c['section_id'] not in valid_sections:gap(c,'章节或任务已变更，请调整归属')
        if c['evidence_type']!='literature' and c.get('project_evidence'):
            from .writing_agent.evidence import get
            try:
                for eid,sha in c['project_evidence']:
                    e=get(pid,eid);require(e['version_current'] and e['validity']=='current' and sha==e['payload_hash'],'项目依据已失效')
                ready.add(c['id'])
            except HTTPException:gap(c,'项目证据已变化')
        if c['id'] not in ready or c['status']=='needs_reading':gap(c,'缺少已核查的'+('文献原文' if c['evidence_type']=='literature' else '项目依据'),block=c['required'])
    return approved,issues


def confirm(pid,body):
    nonce=text(body,'request_key',True,128);signature=digest(body)
    old=db.one('SELECT id,request_hash FROM citation_plan_revisions WHERE project_id=? AND request_key=?',(pid,nonce))
    if old:
        require(old['request_hash']==signature,'确认请求标识已用于其他内容',409);return {'id':old['id']}
    w=check_edit(pid,body);u=w['upstream'];approved,gaps=assess(pid,w)
    require(u['sections'] and (not u['paper_plan'] or u['state']=='accepted'),'请先建立章节并确认当前全文方案',409)
    require(body.get('gaps_hash')==digest(gaps),'请核对当前证据缺口后确认',409)
    require(body.get('empty_sections')==empty_sections(w),'请逐章核对无需外部文献的章节',409)
    require(not any(c.get('upstream_changed') or c['section_id'] not in {s['id'] for s in u['sections']} for c in w['claims'].values() if c['status']!='omit'),'请先处理失去归属或已变更的任务',409)
    rid=db.uid();reviewer=text(body,'reviewer',True);now=db.now();parent=w['head']['revision_id']
    snap={'id':rid,'upstream':u,'claims':w['claims'],'assignments':w['assignments'],'gaps':gaps,'policy':'claim.v1',
          'empty_sections':body['empty_sections'],'reviewer':reviewer,'created_at':now,'parent_id':parent,
          'generation':w['head']['generation']+1,'reason':text(body,'note',bool(gaps) or bool(body['empty_sections']))}
    db.execute('INSERT INTO citation_plan_revisions VALUES(?,?,?,?,?,?,?,?)',(rid,pid,parent,db.dumps(snap),reviewer,now,nonce,signature))
    touch(pid,'confirm',rid);db.execute('UPDATE citation_plan_heads SET revision_id=? WHERE project_id=?',(rid,pid))
    return {'id':rid}


def empty_sections(w):
    used={c['section_id'] for c in w['claims'].values() if c['status']!='omit' and c['evidence_type']=='literature'}
    return [s['id'] for s in w['upstream']['sections'] if s['id'] not in used]
