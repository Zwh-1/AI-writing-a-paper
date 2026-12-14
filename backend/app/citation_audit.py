"""Reconcile immutable citation choices with the actual editor nodes."""
import re
from fastapi import HTTPException
from . import db, documents, security
from .citation_sources import digest, head, require, text, version
from .citation_plans import assess, record, risk_issues, working


def current(pid,w=None):
    h=head(pid)
    if not h['revision_id']:return None
    w=w or working(pid);snap=version(pid,h['revision_id'])
    approved,gaps=assess(pid,{**snap,'books':w['books']})
    return snap,approved,gaps,w


def paragraphs(doc):
    for block in documents.nodes(doc):
        if block['type'] not in ('paragraph','heading'):continue
        content=''
        for child in block.get('content',[]):
            if child['type']=='citation':
                yield child['attrs'], ''.join(documents.plain(n) for n in block['content'] if n['type']!='citation'),len(content)
            else:content+=documents.plain(child)


def adjacent_sentence(paragraph,offset):
    prefix=paragraph[:offset].rstrip()
    body=prefix.rstrip('。！？!?；.')
    start=0
    for match in re.finditer(r'[。！？!?；\n]|(?<!\d)\.(?=\s)',body):start=match.end()
    value=prefix[start:].strip()
    return value,len(prefix)-len(value)


def occurrences(pid):
    rows=db.rows('''SELECT c.*,s.title,s.id section_id FROM sections s JOIN citations c ON s.current_revision_id=c.revision_id
      WHERE s.project_id=? ORDER BY s.position,c.rowid''',(pid,))
    indexed={(r['revision_id'],r['node_id']):r for r in rows};result=[]
    for rev in db.rows('''SELECT r.id,r.document,s.id sid FROM sections s JOIN revisions r ON s.current_revision_id=r.id
                         WHERE s.project_id=? ORDER BY s.position,s.id''',(pid,)):
        for attrs,paragraph,offset in paragraphs(db.loads(rev['document'],{})):
            row=indexed.pop((rev['id'],attrs['nodeId']),None)
            if not row or row['reference_id']!=attrs['citationId']:
                result.append({'id':None,'section_id':rev['sid'],'node_id':attrs['nodeId'],'reference_id':attrs['citationId'],'broken':True});continue
            row.pop('reference_snapshot');row['source_ids']=db.loads(row['source_ids'],[])
            row['units']=db.rows('''SELECT l.unit_id,u.parse_id,l.unit_hash,u.content_hash=l.unit_hash hash_ok,h.parse_id=u.parse_id is_current,
                json_extract(u.locator,'$.page') page FROM citation_knowledge_links l JOIN knowledge_units u ON u.id=l.unit_id
                JOIN knowledge_parses p ON p.id=u.parse_id LEFT JOIN knowledge_heads h ON h.file_id=p.file_id WHERE l.citation_id=?''',(row['id'],))
            row['paragraph']=paragraph;row['offset']=offset;row['anchor']=digest([row['reference_id'],row['node_id'],paragraph,offset])
            row['suggested_text'],row['suggested_start']=adjacent_sentence(paragraph,offset)
            result.append(row)
    return result+[{**r,'broken':True} for r in indexed.values()]


def carry(pid,sid,rid,base,doc,proposals):
    h=head(pid);plan=h.get('revision_id')
    if not plan:return
    snap=version(pid,plan);by_node={p.get('node_id'):p for p in proposals}
    for attrs,paragraph,offset in paragraphs(doc):
        nid=attrs['nodeId'];ref=attrs['citationId'];anchor=digest([ref,nid,paragraph,offset])
        cid=db.one('SELECT id FROM citations WHERE revision_id=? AND node_id=?',(rid,nid))['id']
        prop=by_node.get(nid,{});detail=prop.get('claim_mapping') or {}
        if detail.get('assignment_id'):
            a=snap['assignments'].get(detail['assignment_id'])
            require(a and a['section_id']==sid and a['reference_id']==ref and a['claim_id']==detail.get('plan_claim_id') and plan==detail.get('citation_plan_revision_id'),'引用计划与候选不符，请重新核对',409)
            value={'anchor':anchor,'text':detail['text'],'start':detail['start_cp'],'end':detail['end_cp'],'decision':'pending','binding':digest(a)}
            db.execute('INSERT INTO citation_occurrence_links VALUES(?,?,?,?,?)',(cid,plan,a['id'],db.dumps(value),db.now()))
        elif base and not prop:
            old=db.rows('''SELECT l.* FROM citation_occurrence_links l JOIN citations c ON c.id=l.citation_id
                WHERE c.revision_id=? AND c.node_id=? AND l.plan_id=?''',(base,nid,plan))
            for item in old:
                if db.loads(item['content'],{}).get('anchor')==anchor:
                    db.execute('INSERT INTO citation_occurrence_links VALUES(?,?,?,?,?)',(cid,plan,item['assignment_id'],item['content'],db.now()))


def review_occurrence(pid,cid,body):
    from .citation_plans import check_edit
    w=check_edit(pid,body);state=current(pid,w);require(state,'请先确认引用计划',409)
    snap,approved,_,_=state
    row=next((r for r in occurrences(pid) if r['id']==cid and not r.get('broken')),None)
    require(row and row['revision_id']==body.get('revision_id') and row['anchor']==body.get('anchor') and body.get('plan_id')==snap['id'],'正文、锚点或计划已变化，请刷新',409)
    aid=text(body,'assignment_id',True);a=next((x for x in approved if x['id']==aid),None)
    require(a and a['reference_id']==row['reference_id'] and a['section_id']==row['section_id'],'当前章节尚无该文献已核查的计划关联',409)
    value=text(body,'text',True,20000);start=body.get('start');end=start+len(value) if type(start) is int else -1
    require(type(start) is int and 0<=start<end<=len(row['paragraph']) and row['paragraph'][start:end]==value,'所选论点与正文不符')
    require(start==row['suggested_start'] and value==row['suggested_text'],'请核对紧邻该引用的完整原句，不能截去条件或否定词')
    require(body.get('quotes')==[r['quote'] for r in a['ranges']],'须逐项对照实际原文')
    issues=risk_issues(value,a['ranges'],a['conditions']);require(not issues,'需核对实际写法 '+', '.join(issues))
    if a['relation']=='counterexample':require(re.search('但|反例|相反|例外|然而|局限|差异|限制|撤回|撤稿|更正|未能|不支持|however|contrast',value,re.I),'正文需明确反例的用途')
    item={'text':value,'start':start,'end':end,'anchor':row['anchor'],'decision':'verified','binding':digest(a),
          'reviewer':text(body,'reviewer',True),'note':text(body,'note',True),'time':db.now()}
    old=db.one('SELECT content FROM citation_occurrence_links WHERE citation_id=? AND plan_id=? AND assignment_id=?',(cid,snap['id'],aid))
    require(body.get('previous')==(digest(old['content']) if old else None),'此处已有新核查记录',409)
    db.execute('INSERT OR REPLACE INTO citation_occurrence_links VALUES(?,?,?,?,?)',(cid,snap['id'],aid,db.dumps(item),item['time']))
    record(pid,cid,{**item,'assignment':aid,'plan':snap['id']})
    db.execute("UPDATE citations SET support='supported' WHERE id=?",(cid,))
    return {'id':cid}


def audit(pid,w=None):
    state=current(pid,w);rows=occurrences(pid);issues=[];used=set();linked=set();located=0
    if state:
        snap,approved,gaps,w=state;issues=list(gaps)
        if snap['upstream']!=w['upstream']:issues.append({'reason':'提纲、规则或全文方案已变化，请重新确认引用计划','blocking':True})
        if w['head']['generation']!=snap['generation']:issues.append({'reason':'有待确认的引用规划修改','blocking':True})
        allowed={a['id']:a for a in approved}
    else:
        snap={'id':None,'claims':{},'assignments':{}};allowed={}
    for row in rows:
        row['links']=[];row['verified']=False
        if not row.get('broken'):
            for link in db.rows('SELECT * FROM citation_occurrence_links WHERE citation_id=? ORDER BY rowid DESC',(row['id'],)):
                aid=link['assignment_id'];v=db.loads(link['content'],{});a=allowed.get(aid)
                if any(x['assignment_id']==aid for x in row['links']):continue
                ok=bool(a and v['decision']=='verified' and a['section_id']==row['section_id'] and a['reference_id']==row['reference_id'] and v['binding']==digest(a) and v['anchor']==row['anchor'])
                row['links'].append({**v,'assignment_id':aid,'valid':ok,'previous':digest(link['content']) if link['plan_id']==snap['id'] else None})
                if ok:
                    linked.add(aid)
                    if a['relation']!='counterexample':used.add(a['claim_id'])
            row['verified']=bool(row['links']) and all(x['valid'] for x in row['links'] if x['assignment_id'] in allowed) and any(x['valid'] for x in row['links'])
            if state:
                b=w['books'].get(row['reference_id'])
                if not b or not b['eligible'] or not b['metadata'].get('title'):
                    issues.append({'section_id':row['section_id'],'citation_id':row['id'],'reason':'书目题名或研究原件缺失','blocking':True})
            can_open=db.one('''SELECT 1 FROM sources s JOIN bibliography b ON b.file_id=s.file_id JOIN files f ON f.id=s.file_id
                        WHERE b.project_id=? AND b.id=? AND f.active=1 AND s.id IN (SELECT value FROM json_each(?)) LIMIT 1''',(pid,row['reference_id'],db.dumps(row['source_ids'])))
            located+=int(bool(can_open or row['verified'] or any(u['hash_ok'] for u in row['units'])))
        if not row['verified']:
            issues.append({'section_id':row['section_id'],'node_id':row['node_id'],'citation_id':row['id'],'reason':'引用节点或书目断裂' if row.get('broken') else '实际表述尚未核查或与计划不符','blocking':True})
    required={c['id'] for c in snap['claims'].values() if c['required'] and c['status']!='omit' and c['evidence_type']=='literature'}
    for aid,a in allowed.items():
        if aid not in linked:issues.append({'claim_id':a['claim_id'],'section_id':a['section_id'],'assignment_id':aid,'reason':'计划关联未在正文核查','blocking':a['locked'] or a['relation']=='counterexample'})
    for key in sorted(required-used):issues.append({'claim_id':key,'section_id':snap['claims'][key]['section_id'],'reason':'必需论点未落实到正文','blocking':True})
    if state:
        for section in db.rows('SELECT s.id,r.text FROM sections s JOIN revisions r ON r.id=s.current_revision_id WHERE s.project_id=?',(pid,)):
            if re.search(r'待核查|待补证据|待补读|\bTODO\b|\bTBD\b',section['text']):issues.append({'section_id':section['id'],'reason':'正文含待核查标记','blocking':True})
    return {'plan_id':snap['id'],'occurrences':rows,'issues':issues,'blocked':any(x['blocking'] for x in issues),
            'stats':{'total':len(rows),'located':located,'verified':sum(r['verified'] for r in rows),'required':len(required),'covered':len(required&used),
                     'ratio':len(required&used)/len(required) if required else None,'missing_by_type':{kind:len({r['claim_id'] for r in issues if r.get('claim_id') and r['blocking'] and snap['claims'][r['claim_id']]['required'] and (snap['claims'][r['claim_id']]['evidence_type']=='literature')==(kind=='literature')}) for kind in ('literature','project')},'missing_claims':len({r['claim_id'] for r in issues if r.get('claim_id') and r['blocking']})},
            'assignments':{aid:{k:a[k] for k in ('claim_id','section_id','reference_id','relation','conditions','wording','reviewer','reviewed_at')} | {'ranges':[{k:v for k,v in r.items() if k!='quote'} for r in a['ranges']]} for aid,a in allowed.items()}}


def freeze(pid,strict=False):
    if not head(pid)['revision_id']:return None
    report=audit(pid)
    if strict and report['blocked']:raise HTTPException(409,{'code':'CITATION_REVIEW_REQUIRED','message':'请先完成引用规划与正文核查','issues':report['issues']})
    return report


def validate_frozen(pid,frozen):
    report=freeze(pid,True)
    require(report==frozen.get('citation_audit'),'引用依据或审阅记录已变化，请重新导出',409)
