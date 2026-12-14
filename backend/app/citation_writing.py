"""One citation policy for single sections, the writing agent, and whole manuscripts."""
import re
from . import db,security
from .citation_sources import head,version,require,digest,catalogue,basis
from .citation_plans import assess
from .writing_agent import evidence

INSTRUCTION='只引用 citation_plan 中适用于本任务且已核查的关联。逐句返回 claim_spans 和 citation_intents，每个 intent 同时给出 claim_id、plan_claim_id、assignment_id、reference_id 和该关联的 evidence_ids。保留限制和相反结论。缺少依据时写入 missing_materials，不凑引用数量，不把外部成果当成本项目结果。'


def prompt(system):
    return re.sub('references是完整书目[^。]*。|reference_plan.reference_ids 中的书目应逐篇覆盖[^。]*。','',system)+'\n'+INSTRUCTION


def packet(pid,sid,task_ids=None,remote=True,rid='current',operation='generate'):
    if rid=='current':rid=head(pid)['revision_id']
    if not rid:
        policy=db.setting('writing_evidence_policy',{})
        if policy.get('require_confirmed_citation_plan') and operation not in {'translate','polish'}:
            require(False,'当前工作区要求先确认本章节的引用/证据计划；如确实无需文献，也请确认空计划后再写作',409)
        return None
    snap=version(pid,rid);upstream,_=basis(pid)
    require(any(s['id']==sid for s in snap['upstream']['sections']),'新章节需先确认引用需求',409)
    require(snap['upstream']['paper_plan']==upstream['paper_plan'] and snap['upstream']['outline_revision']==upstream['outline_revision'],'提纲或全文方案已变化，请核对引用计划',409)
    claims={k:c for k,c in snap['claims'].items() if c['section_id']==sid and c['status']!='omit' and (not task_ids or not c.get('task_id') or c['task_id'] in task_ids)}
    links={k:a for k,a in snap['assignments'].items() if a['claim_id'] in claims}
    books=catalogue(pid)
    for r in db.rows('SELECT reference_id,content FROM reading_card_revisions WHERE project_id=? ORDER BY rowid',(pid,)):
        if r['reference_id'] in books:books[r['reference_id']]['card']=db.loads(r['content'],{})
    approved,gaps=assess(pid,{'claims':claims,'assignments':links,'books':books,'upstream':upstream})
    require(len(approved)==sum(a['status']=='verified' for a in links.values()),'已选引文依据变化，需重新确认',409)
    refs=list(dict.fromkeys(a['reference_id'] for a in approved));eids=[];assignments=[]
    for a in approved:
        b=books[a['reference_id']]
        if remote:require(security.file_allows_remote(b['file_id'],pid),'引用原件未授权外发',403)
        eids.extend(a['evidence_ids'])
        assignments.append({'assignment_id':a['id'],'plan_claim_id':a['claim_id'],**{k:a[k] for k in ('reference_id','wording','conditions','limitations','relation','evidence_ids','locked')},
            'ranges':[{k:r[k] for k in ('id','origin','start','end','hash','page','parse_id')} for r in a['ranges']]})
    for c in claims.values():eids.extend(eid for eid,_ in c.get('project_evidence',[]))
    result={'revision_id':rid,'section_id':sid,'task_ids':task_ids or [],'reference_ids':refs,'assignments':assignments,'evidence_ids':list(dict.fromkeys(eids)),
            'claims':[{k:c.get(k) for k in ('id','claim_text','evidence_type','task_id','required','priority')} for c in claims.values()],'gaps':gaps}
    result['hash']=digest([result,[(key,books[key]['identity'],books[key]['egress']) for key in refs]])
    return result


def apply(pid,sid,data,manifest,plan,remote=True,agent=False):
    if not plan:return
    target='evidence' if agent else 'project_evidence'
    permitted=set(plan['reference_ids'])
    bound=set(plan['evidence_ids'])
    upstream=data.get('paper_plan') or {}
    mandatory={eid for r in upstream.get('requirements',[]) for eid in r.get('evidence_ids',[])}
    # An earlier accepted plan may explicitly require other source evidence.
    # It cannot silently override the confirmed set of eligible references.
    literature_files={r['file_id'] for r in db.rows('SELECT file_id FROM bibliography WHERE project_id=? AND file_id IS NOT NULL',(pid,))}
    approved_files={r['file_id'] for r in db.rows('SELECT id,file_id FROM bibliography WHERE project_id=?',(pid,)) if r['id'] in permitted}
    def keep(row):
        fid=row.get('file_id') or (row.get('payload') or {}).get('file_id')
        if row.get('id') in bound:return True
        if row.get('kind')=='literature' or fid in literature_files:
            if row.get('id') in mandatory:
                require(fid in approved_files,'全文方案要求了当前引用规划未采用的文献，请对照两份计划',409)
                return True
            return False
        return True
    items={r['id']:r for r in data.get(target,[]) if keep(r)}
    for field in ('sources','knowledge_units','document_readings','literature_documents','document_candidates'):
        if isinstance(data.get(field),list):
            data[field]=[r for r in data[field] if isinstance(r,dict) and r.get('file_id') not in literature_files and (field not in ('literature_documents','document_candidates') or r.get('file_id') in approved_files)]
    files=set(manifest.get('file_ids',[]));refs=[]
    for key in plan['reference_ids']:
        ref=db.one('SELECT * FROM bibliography WHERE project_id=? AND id=?',(pid,key));files.add(ref['file_id'])
        associations=[a for a in plan['assignments'] if a['reference_id']==key]
        ref.update(metadata=db.loads(ref['metadata'],{}),in_reference_plan=True,evidence_level='claim_reviewed',document_reading_ids=[],
                   source_ids=[],knowledge_unit_ids=[])
        for a in associations:
            for r in a['ranges']:ref['source_ids' if r['origin']=='source' else 'knowledge_unit_ids'].append(r['id'])
        refs.append(ref)
    for eid in plan['evidence_ids']:
        e=evidence.get(pid,eid,remote=remote)
        require(e['version_current'] and e['validity']=='current','已核查证据发生变化',409)
        items[eid]={**evidence.for_model(e),'origin_type':e['origin_type'],'origin_id':e['origin_id'],'file_id':e['payload'].get('file_id'),'source_id':e['origin_id'] if e['origin_type']=='source' else None}
        manifest.setdefault('permission_stamps',{})[eid]=evidence.permission_stamp(pid,eid)
        manifest.setdefault('evidence_versions',{})[eid]=e['origin_version']
    data[target]=list(items.values());data['references']=refs;data['citation_plan']=plan
    data['reference_plan']={'section_id':sid,'reference_ids':plan['reference_ids'],'policy':'claim.v1'}
    if 'project_inputs' in data:data['project_inputs']['reference_ids']=plan['reference_ids']
    if 'automatic_project_evidence_ids' in data:data['automatic_project_evidence_ids']=[x for x in data['automatic_project_evidence_ids'] if x not in plan['evidence_ids']]
    manifest.update(section_id=sid,citation_plan_revision_id=plan['revision_id'],citation_plan_hash=plan['hash'],citation_task_ids=plan['task_ids'],
                    reference_plan_hash=plan['hash'],file_ids=sorted(files),pinned_evidence_ids=sorted(set(manifest.get('pinned_evidence_ids',[]))|set(plan['evidence_ids'])))
    for field in ('reference_versions','reference_metadata_hashes'):
        if field in manifest:manifest[field]={k:v for k,v in manifest[field].items() if k in permitted}
    for obj in [data.get('writing_brief',{}),data.get('section_contract',{})]:
        if isinstance(obj,dict):
            for k,v in obj.items():
                if isinstance(v,str) and '逐篇覆盖' in v:obj[k]=prompt(v)


def validate_request(data,agent=False):
    plan=data.get('citation_plan')
    if not plan:return
    ids={r['id'] for r in data.get('evidence' if agent else 'project_evidence',[])}
    refs={r['id'] for r in data.get('references',[])}
    require(set(plan['evidence_ids'])<=ids and set(plan['reference_ids'])==refs,'写作请求缺少已核查的原文或含计划外书目，请重新准备上下文',409)


def validate(pid,manifest):
    if manifest.get('citation_plan_revision_id'):
        require(head(pid)['revision_id']==manifest['citation_plan_revision_id'],'已确认引用计划已更新，请重新核对候选',409)
        plan=packet(pid,manifest['section_id'],manifest.get('citation_task_ids'),manifest.get('remote',True),manifest['citation_plan_revision_id'])
        require(plan['hash']==manifest.get('citation_plan_hash'),'写作采用的引用计划或依据发生变化',409)


def check_intent(plan,intent,records):
    a=next((a for a in plan['assignments'] if a['assignment_id']==intent.get('assignment_id')),None)
    if not a or a['plan_claim_id']!=intent.get('plan_claim_id') or a['reference_id']!=intent['reference_id']:
        raise ValueError('引用与当前章节的已确认论点不符')
    if {r['id'] for r in records if r['type']=='evidence'}!=set(a['evidence_ids']):raise ValueError('引用未对应计划实际原文范围')
    return {'plan_claim_id':a['plan_claim_id'],'assignment_id':a['assignment_id'],'citation_plan_revision_id':plan['revision_id']}
