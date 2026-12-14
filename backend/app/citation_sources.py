"""Project-scoped bibliography, reading ranges and chapter demand. No external calls."""
import hashlib
import json
import re
import unicodedata
from fastapi import HTTPException
from . import db, security, material_policy, paper_plans
from .document_observations import current_source_sql


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def require(ok, message, code=422):
    if not ok:
        raise HTTPException(code, message)


def text(data, key, required=False, limit=5000):
    value = data.get(key, '')
    require(isinstance(value, str) and len(value) <= limit and (not required or value.strip()), '请核对字段 '+key)
    return value.strip()


def choose(value, choices):
    require(value in choices, '无效的选项')
    return value


def head(pid):
    return db.one('SELECT * FROM citation_plan_heads WHERE project_id=?', (pid,)) or {'generation': 0, 'revision_id': None, 'paused': 0}


def version(pid, rid):
    row = db.one('SELECT * FROM citation_plan_revisions WHERE project_id=? AND id=?', (pid, rid))
    require(row, '找不到本项目的引用计划', 404)
    return db.loads(row['snapshot'], {})


def identity_metadata(meta):
    # Formatting and display-only updates do not change the underlying work.
    def norm(value):
        if isinstance(value,list):return [norm(v) for v in value]
        return re.sub(r'\s+', '', unicodedata.normalize('NFKC',str(value or '')).casefold())
    return [norm(meta.get(k)) for k in ('title','authors','year','doi','scope','status','retracted','_studio_deleted')]


def catalogue(pid):
    sql = '''SELECT b.*,f.sha256,f.egress,f.name,h.parse_id,
        CASE WHEN f.active=1 AND '''+material_policy.research_sql()+''' THEN 1 ELSE 0 END eligible
        FROM bibliography b LEFT JOIN files f ON f.id=b.file_id AND f.project_id=b.project_id
        LEFT JOIN knowledge_heads h ON h.file_id=f.id WHERE b.project_id=? ORDER BY b.created_at,b.id'''
    books = {}
    for row in db.rows(sql, (pid,)):
        meta = db.loads(row.pop('metadata'), {})
        row['title'] = meta.get('title') or row['name'] or '题名待补'
        row['metadata'] = {k:meta.get(k) for k in ('title','authors','year','doi','type','scope','status','retracted')}
        row['issues'] = [k for k in ('title','authors','year') if not meta.get(k)]
        row['duplicates'] = []
        row['identity'] = digest([row['file_id'],row['sha256'],identity_metadata(meta)])
        if meta.get('_studio_deleted'):row['eligible']=0
        books[row['id']] = row
    def norm(value):
        return re.sub(r'\W+', '', unicodedata.normalize('NFKC', str(value or '')).casefold())
    groups = {}
    for key,row in books.items():
        for field in ('doi','title'):
            val = norm(row['metadata'][field])
            if val: groups.setdefault((field,val),[]).append(key)
    for (field,_), ids in groups.items():
        if len(ids)>1:
            for key in ids: books[key]['duplicates'].append({'by':field,'ids':[v for v in ids if v!=key]})
    return books


def basis(pid):
    project = security.require_project(pid)
    plan = paper_plans.current(pid) or {}
    sections = db.rows('''SELECT id,kind,title,goal,parent_id,position FROM sections WHERE project_id=?
        AND NOT EXISTS(SELECT 1 FROM section_archives a WHERE a.section_id=sections.id) ORDER BY position,id''',(pid,))
    return {'outline_revision': project['outline_revision'], 'paper_plan':plan.get('id'), 'state':plan.get('state'),
            'rule_package':project['rule_package_id'], 'sections':sections}, plan.get('content',{})


def seeds(pid, plan):
    sections = {n['id']:n['section_id'] for n in plan.get('nodes',[])}
    requirements = {r['id']:r for r in plan.get('requirements',[])}
    result = []
    for task in plan.get('tasks',[]):
        sid = sections.get(task['node_id'])
        if not sid: continue
        for key in task.get('evidence_requirement_ids',[]):
            req = requirements.get(key)
            if not req: continue
            for kind in req['source_types']:
                ident = digest([sid,task['id'],key,kind])[:32]
                entries = []
                for eid in req.get('evidence_ids',[]):
                    row = db.one('''SELECT e.id,e.origin_id,e.origin_type,e.kind,e.validity,b.id reference_id
                      FROM evidence_items e LEFT JOIN sources s ON e.origin_type='source' AND s.id=e.origin_id
                      LEFT JOIN bibliography b ON b.project_id=e.project_id AND b.file_id=s.file_id
                      WHERE e.project_id=? AND e.id=?''',(pid,eid))
                    if row: entries.append(row)
                result.append({'id':ident,'section_id':sid,'task_id':task['id'],'requirement_id':key,
                    'question':task['question'],'points':task.get('required_points',[]),'claim_text':req['question'],
                    'evidence_type':kind,'required':req.get('required',True),'priority':'normal','candidates':entries,
                    'origin_hash':digest([req,task['question'],task.get('required_points')]),'status':'open'})
    assigned={c['requirement_id'] for c in result}
    for key,req in requirements.items():
        if key in assigned:continue
        for kind in req['source_types']:
            result.append({'id':digest(['unassigned',key,kind])[:32],'section_id':'','task_id':None,'requirement_id':key,
                'claim_text':req['question'],'evidence_type':kind,'required':req.get('required',True),'priority':'normal',
                'candidates':[],'origin_hash':digest(req),'status':'open','unassigned':True})
    return result


def source(pid, book, origin, uid, historical=False):
    require(book and book['eligible'], '请先关联可用的研究原件并检查用途与发布状态',409)
    if origin=='source':
        sql='''SELECT s.text,s.locator,p.page_number page,s.file_id FROM sources s LEFT JOIN pages p ON p.id=s.page_id
            WHERE s.id=? AND s.file_id=?'''
        if not historical: sql+=' AND '+current_source_sql()
    else:
        require(origin=='unit','原文类型无效')
        sql='''SELECT u.text,u.locator,u.content_hash unit_hash,u.parse_id,p.file_id FROM knowledge_units u
               JOIN knowledge_parses p ON p.id=u.parse_id WHERE u.id=? AND p.file_id=? AND p.project_id=?'''
        if not historical:
            sql+=" AND u.parse_id=? AND u.review_state!='excluded' AND NOT EXISTS(SELECT 1 FROM knowledge_disputes d WHERE d.unit_id=u.id AND d.state='open')"
    args = (uid,book['file_id']) if origin=='source' else (uid,book['file_id'],pid)+(() if historical else (book['parse_id'],))
    row=db.one(sql,args)
    require(row,'原文已变更、被排除或与书目不符，请重新选择',409)
    loc=db.loads(row['locator'],{})
    if not isinstance(loc,dict):loc={}
    return {'origin':origin,'id':uid,'file_id':book['file_id'],'file_hash':book['sha256'], 'text':row['text'],
            'hash':digest(row['text']),'parse_id':row.get('parse_id') or book['parse_id'],'unit_hash':row.get('unit_hash'),
            'page':row.get('page') or loc.get('page'),'block_id':loc.get('block_id'),'paragraph':loc.get('paragraph')}


def resolve(pid, book, raw):
    require(isinstance(raw,dict), '缺少原文范围')
    item=source(pid,book,raw.get('origin'),text(raw,'id',True,128))
    require(book['sha256'] and security.safe_object(book['sha256']).is_file(),'原件文件缺失，请恢复后复核',409)
    if item['origin']=='source':
        from .knowledge_service import source_is_excluded
        require(not source_is_excluded(pid,item['id']),'原文已被排除或替换',409)
    require(raw.get('hash')==item['hash'] and raw.get('parse_id')==item['parse_id'], '原文版本已变化，请重新查看',409)
    original=item.pop('text');quote=raw.get('quote')
    require(isinstance(quote,str) and quote.strip() and len(quote)<=20000, '请选取可定位的原文引句')
    start=raw.get('start')
    if start is None:
        start=original.find(quote)
        require(original.find(quote,start+1)<0,'引句重复，请选择具体范围')
    require(type(start) is int and start>=0 and original[start:start+len(quote)]==quote,'引句与所选原文不一致')
    return {**item,'start':start,'end':start+len(quote),'quote':quote}


def ranges(pid,book,data):
    items=data.get('ranges',[])
    require(isinstance(items,list) and len(items)<=30,'原文范围数量无效')
    result=[resolve(pid,book,r) for r in items]
    require(len({digest(r) for r in result})==len(result),'重复的证据范围')
    return result


def excerpts(pid, book, query='', offset=0, limit=20, origin='source'):
    require(book and book['eligible'],'无可用的研究原件',409)
    if origin=='unit':
        sql="SELECT u.id FROM knowledge_units u WHERE u.parse_id=? AND u.review_state!='excluded' AND NOT EXISTS(SELECT 1 FROM knowledge_disputes d WHERE d.unit_id=u.id AND d.state='open') AND instr(lower(u.text),lower(?)) ORDER BY u.ordinal"
        key=book['parse_id']
    else:
        sql='SELECT s.id FROM sources s LEFT JOIN pages p ON s.page_id=p.id WHERE s.file_id=? AND '+current_source_sql()+' AND instr(lower(s.text),lower(?)) ORDER BY p.page_number,s.rowid'
        key=book['file_id']
    rows=db.rows(sql+' LIMIT ? OFFSET ?',(key,query,limit,offset))
    return [source(pid,book,origin,x['id']) for x in rows]


def suggestions(pid,claim,books,neural=False):
    from . import retrieval, model_install
    query=claim['claim_text']+' '+claim.get('question','')
    terms=set(re.findall(r'[a-z0-9]{2,}',query.lower()))
    for word in re.findall(r'[\u3400-\u9fff]+',query):
        terms.update(word[i:i+2] for i in range(len(word)-1))
    prior={e['reference_id']:e['origin_id'] for e in claim.get('candidates',[]) if e.get('reference_id')}
    results=[]
    for k,b in books.items():
        card=b.get('card',{});fields=card.get('fields',{})
        if card.get('state')=='excluded':continue
        title=b['title']+' '+' '.join(str(v) for v in fields.values())
        passage=''; uid=prior.get(k)
        if b['eligible']:
            # Retain an actual matching passage, never infer support from the title.
            rows=db.rows('SELECT s.id,s.text FROM sources s WHERE s.file_id=? AND '+current_source_sql()+' ORDER BY s.rowid',(b['file_id'],))
            if rows:
                best=max(rows,key=lambda r:(r['id']==uid,sum(t in r['text'].lower() for t in terms)))
                passage=best['text'][:2500];uid=best['id']
        hits=sorted(t for t in terms if t in (title+' '+passage).lower())
        if not hits and k not in prior and not neural:continue
        results.append({'reference_id':k,'name':b['title'],'text':passage or title,'source_id':uid,
            'matches':hits[:15],'missing_conditions': [key for key in ('method','dataset','limitation') if not fields.get(key)],
            'score':len(hits)+(10 if k in prior else 0),'from_plan':k in prior,'screening_only':not passage,
            'counterpoint':bool(re.search('未能|不支持|相反|并非|not |however',passage,re.I)),'status':'candidate'})
    results.sort(key=lambda r:-r['score'])
    for i,row in enumerate(results):row['fusion_rank']=i+1
    if neural and results:
        model=retrieval.config(pid)['cross_encoder']
        require(model_install.status(model).get('ready'),'本地重排模型尚未就绪，可先使用关键词匹配',409)
        results=retrieval.cross_encoder_rerank(query,results[:80],model)
    return {'items':results[:10],'method':'local_cross_encoder' if neural else 'local_keywords','external_requests':False}
