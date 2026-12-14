"""Literal, versioned research cards shared by summaries, reviews and writers.

Cards are navigation and extraction candidates. Only an independently resolved
original can support a claim; a model's labels never establish semantic support.
"""
from copy import deepcopy
import hashlib
from . import db, security

VERSION = 'research.cards.v2'
LOCATOR_VERSION = 'unique-whitespace-range-v1'
KINDS = ('question', 'method', 'dataset', 'result', 'limitation')
LABELS = dict(zip(KINDS, ('研究问题', '方法', '数据与样本', '结果', '局限与条件')))
DIMENSIONS = ('method', 'dataset', 'metric', 'value', 'unit', 'comparator')
PROMPT = '''
原文分组阶段另外返回 research_cards 数组（按独立事实保留，最多128项；没有适用内容可为空并说明缺口）：
{"kind":"question|method|dataset|result|limitation","page":1,"quote":"当前提供原页中的连续逐字引句，最多400字符","conditions":[{"page":1,"quote":"已提供范围中可独立定位的逐字条件或例外，允许跨页"}],"dimensions":{"method":"原文方法名","dataset":"原文样本或数据集名","metric":"原文指标名","value":"原文数值","unit":"原文单位","comparator":"原文比较对象"}}。
dimensions只填引句或conditions中逐字出现的内容，未提供的字段留空；不换算、不猜测。条件与否定必须保留，其他论文成果不能写成本项目成果。目录、参考文献清单和中间摘要不产生新卡片。卡片仅为待核对的原文定位。
'''


def literal_ranges(text, quote):
    """Resolve PDF line wrapping, retaining exact original text and offsets.

    Only whitespace may differ. Two matches remain ambiguous even when one
    spelling happens to use exactly the whitespace returned by the model.
    """
    positions = [i for i, char in enumerate(text) if not char.isspace()]
    folded = ''.join(text[i] for i in positions)
    requested = ''.join(char for char in quote if not char.isspace())
    if not requested:
        return []
    found = []; start = 0
    while len(found) < 2:
        at = folded.find(requested, start)
        if at < 0:
            break
        left, right = positions[at], positions[at + len(requested) - 1] + 1
        found.append((text[left:right], left))
        start = at + 1
    return found


def extract(value, segments):
    """Keep a valid original navigation span even if optional model fields fail."""
    cards,gaps=[],[];rows=value.get('research_cards',[])
    if not isinstance(rows,list) or len(rows)>128:return [],[{'reason':'研究卡片格式或数量无效'}]
    if not rows and segments:gaps.append({'reason':'当前范围未提取研究卡片，需按文献类型核查信息缺口','kind':'missing_extraction'})
    for row in rows:
        if not isinstance(row,dict):gaps.append({'reason':'研究卡片不是有效对象'});continue
        quote,page=row.get('quote'),row.get('page')
        if row.get('kind') not in KINDS or type(page) is not int or not isinstance(quote,str) or not 4<=len(quote)<=1200:
            gaps.append({'reason':'研究卡片类型、页码或引句无效'});continue
        matches=[(part,literal,at) for part in segments if part['page']==page for literal,at in literal_ranges(part['text'],quote)]
        if len(matches)!=1:gaps.append({'page':page,'reason':'研究卡片引句不能在本次原文范围唯一定位'});continue
        part,quote,at=matches[0];conditions=[];ranges=[];invalid=[]
        supplied=row.get('conditions',[])
        if not isinstance(supplied,list) or len(supplied)>30:invalid.append('conditions');supplied=[]
        for condition in supplied:
            cp=condition.get('page') if isinstance(condition,dict) else page
            cq=condition.get('quote') if isinstance(condition,dict) else condition
            if not isinstance(cq,str) or not 1<=len(cq)<=1200:invalid.append('conditions');continue
            found=[(seg,literal,pos) for seg in segments if seg['page']==cp for literal,pos in literal_ranges(seg['text'],cq)]
            if len(found)!=1:
                invalid.append('conditions');gaps.append({'page':cp,'reason':'条件未在已读取范围唯一定位，原句仅保留为导航'});continue
            seg,literal,pos=found[0];conditions.append(literal)
            ranges.append({'page':cp,'start_cp':seg.get('char_start',0)+pos,'text':literal,**({'unit_id':seg['unit_id']} if seg.get('unit_id') else {})})
        dimensions=row.get('dimensions',{});fields={k:'not_extracted' for k in DIMENSIONS};clean={}
        if not isinstance(dimensions,dict):invalid.append('dimensions');dimensions={}
        literals=[quote,*conditions]
        for key in DIMENSIONS:
            v=dimensions.get(key)
            if not v:continue
            values=[literal for text in literals for literal,_ in literal_ranges(text,v)] if isinstance(v,str) and len(v)<=400 else []
            if not values:
                fields[key]='invalid_original';invalid.append(key);gaps.append({'page':page,'field':key,'reason':'附加字段不在已定位引句中，已清空字段并保留原句导航'})
            else:clean[key]=values[0];fields[key]='extracted'
        start=part.get('char_start',0)+at
        card={'kind':row['kind'],'page':page,'quote':quote,'start_cp':start,'end_cp':start+len(quote),'conditions':conditions,'condition_ranges':ranges,
            'dimensions':clean,'field_states':fields,'invalid_fields':sorted(set(invalid)),'status':'context_incomplete' if 'conditions' in invalid else 'field_review_required' if invalid else 'extracted_requires_review',
            'semantic_support':'not_checked','human_review':'pending','read_scope':'extraction_candidate_requires_original_reading',
            **{k:part[k] for k in ('unit_id','unit_hash','origin','parse_id') if k in part}}
        if row.get('claim'):
            from .literature_evidence import assess
            card['claim']=str(row['claim'])[:6000];card['automated_check']=assess(card['claim'],quote,' '.join(conditions))
        card['id']=hashlib.sha256(db.dumps(card).encode()).hexdigest();cards.append(card)
    return list({c['id']:c for c in cards}.values()),gaps


def envelope(cards, source_hash, *, gaps=(), parse_id=None, file_id=None):
    cards=[{**c,'id':hashlib.sha256(db.dumps([file_id,source_hash,c['id']]).encode()).hexdigest()} for c in cards]
    return {'schema': VERSION, 'source_hash': source_hash, 'parse_id': parse_id,
            'locator_version': LOCATOR_VERSION,
            'items': list({c['id']: c for c in cards}.values()), 'gaps': list(gaps),
            'semantic_support': 'not_checked'}


@db.read_session()
def current(pid,fid,*,remote=False):
    original=db.one('SELECT * FROM files WHERE id=? AND project_id=? AND active=1',(fid,pid))
    if not original or remote and not security.file_allows_remote(fid,pid):return None
    from .material_summary import source
    from . import knowledge_units as units
    head=db.one('SELECT p.* FROM knowledge_heads h JOIN knowledge_parses p ON p.id=h.parse_id WHERE h.file_id=?',(fid,))
    fingerprint=source(fid,refresh=False)[2];row=db.one('SELECT * FROM material_summaries WHERE file_id=?',(fid,))
    saved=db.loads((row or {}).get('data'),{}).get('research_cards',{})
    valid=bool(row and isinstance(saved,dict) and saved.get('schema')==VERSION and saved.get('source_hash')==fingerprint and row['input_hash']==fingerprint and (not saved.get('parse_id') or head and head['id']==saved['parse_id'] and units.parse_current(head,original)))
    native=db.setting('literature_evidence:'+fid,{})
    from .literature_evidence import VERSION as record_version,IMPLEMENTATION as record_implementation
    native_valid=bool(native.get('schema')==record_version and native.get('implementation')==record_implementation and head and units.parse_current(head,original) and native.get('parse_id')==head['id'] and native.get('file_hash')==original['sha256'] and native.get('source_hash')==fingerprint)
    if not valid and not native_valid:return None
    result=deepcopy(saved) if valid else {'schema':VERSION,'source_hash':fingerprint,'parse_id':head['id'],'items':[],'gaps':[],'semantic_support':'not_checked'}
    if native_valid:
        active={r['id'] for r in db.rows("SELECT id FROM knowledge_units WHERE parse_id=? AND review_state!='excluded'",(head['id'],))}
        existing={(c['kind'],c['page'],''.join(c['quote'].split())) for c in result['items']}
        result['items'].extend(c for c in native.get('cards',[]) if c.get('unit_id') in active and (c['kind'],c['page'],''.join(c['quote'].split())) not in existing)
        result.update(study_type_candidates=native.get('study_type_candidates',[]),table_observations=native.get('table_observations',[]),chart_observations=native.get('chart_observations',[]),conflicts=native.get('conflicts',[]),native_evidence_signature=native.get('signature'))
    excluded={r['page_number'] for r in db.rows("SELECT page_number FROM pages WHERE file_id=? AND review_state='not_applicable'",(fid,))}
    result['items']=[c for c in result['items'] if c['page'] not in excluded and not any(r.get('page',c['page']) in excluded for r in c.get('condition_ranges',[]))]
    return result


@db.read_session()
def matrix(pid,*,remote=False,offset=0,limit=60):
    from itertools import combinations,zip_longest
    from .material_policy import research_sql
    security.require_project(pid)
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=200:raise ValueError('比较分页范围无效')
    items=[];missing=[]
    for original in db.rows('SELECT f.* FROM files f WHERE f.project_id=? AND f.active=1 AND '+research_sql()+' ORDER BY f.name,f.id',(pid,)):
        if remote and not security.file_allows_remote(original['id'],pid):continue
        data=current(pid,original['id'],remote=remote);cards=data['items'] if data else [];cells={k:[c for c in cards if c['kind']==k] for k in KINDS};gaps=[LABELS[k] for k,v in cells.items() if not v]
        items.append({'file_id':original['id'],'title':original['name'],'cells':cells,'missing_dimensions':gaps,'card_count':len(cards),'status':'extracted_requires_review' if cards else 'needs_extraction','source_hash':data['source_hash'] if data else None,'study_type_candidates':data.get('study_type_candidates',[]) if data else [],'table_observations':data.get('table_observations',[]) if data else [],'conflicts':data.get('conflicts',[]) if data else []})
        if gaps:missing.append({'file_id':original['id'],'dimensions':gaps,'state':'not_extracted_not_absent'})
    groups=[]
    def norm(value):
        import re,unicodedata
        text=re.sub(r'\s+','',unicodedata.normalize('NFKC',value or '')).casefold()
        return 'accuracy' if text in ('accuracy','准确率','acc') else 'execution_time' if text in ('time','times','latency','耗时','延时') else text
    for left,right in combinations(items,2):
        candidates=[]
        for ac in [c for c in left['cells']['result'] if c.get('dimensions',{}).get('metric')]:
            for bc in [c for c in right['cells']['result'] if c.get('dimensions',{}).get('metric')]:
                am,bm=norm(ac['dimensions'].get('metric')),norm(bc['dimensions'].get('metric'))
                if not am or not bm or am!=bm:continue
                ae,be=ac.get('experiment',{}),bc.get('experiment',{})
                if ae.get('task') not in (None,'unknown') and be.get('task') not in (None,'unknown') and ae['task']!=be['task']:continue
                if ae.get('operation') in ('generation','verification') and be.get('operation') in ('generation','verification') and ae['operation']!=be['operation']:continue
                required=('dataset','metric','unit','comparator');absent=[k for k in ('method',*required) if not ac['dimensions'].get(k) or not bc['dimensions'].get(k)]
                different=[k for k in required if norm(ac['dimensions'].get(k))!=norm(bc['dimensions'].get(k))]
                if ae.get('task')=='presentation_proof' and be.get('task')=='presentation_proof':
                    absent=[k for k in ('method','metric','unit') if not ac['dimensions'].get(k) or not bc['dimensions'].get(k)]
                    different=[]
                    for key in ('hardware','parameters'):
                        if not ae.get(key) or not be.get(key):absent.append(key)
                        elif ae[key]!=be[key]:different.append(key)
                    if ae.get('unit')!=be.get('unit'):different.append('unit')
                elif ac['conditions']!=bc['conditions']:different.append('conditions')
                candidates.append({'file_ids':[left['file_id'],right['file_id']],'card_ids':[ac['id'],bc['id']],'missing_dimensions':absent,'different_dimensions':different,'treatment_variables':['method'],'status':'not_directly_comparable' if absent or different else 'requires_original_comparability_review','automatic_ranking_allowed':False})
        if candidates:groups.append(candidates)
    fair=[row for batch in zip_longest(*groups) for row in batch if row is not None] if groups else []
    return {'schema':'research.matrix.v2','items':items,'gaps':missing,'comparisons':fair[offset:offset+limit],'comparison_total':len(fair),'comparison_offset':offset,'comparison_limit':limit,'next_offset':offset+limit if offset+limit<len(fair) else None,'comparison_limit_reached':offset+limit<len(fair),'external_requests':False,'policy':'缺失为未提取；按共同指标筛选、按文献对公平分页；不同方法可作为处理变量，控制条件仍需核对。'}


def for_bundle(bundle):
    """Bind navigation cards to originals actually present in this frozen bundle."""
    pid = bundle['project_id']; cards = []; seen = set(); loaded={}
    for entry in bundle['primary_evidence']:
        fid = entry.get('file_id')
        if not fid: continue
        if fid not in loaded:loaded[fid]=current(pid,fid,remote=bundle.get('remote',True))
        data = loaded[fid]
        if not data: continue
        for card in data['items']:
            # An identical phrase in another file or an omitted page is not a
            # reading. Conditions must survive alongside the cited sentence.
            if card.get('status')=='context_incomplete':continue
            if card.get('unit_id') and card['unit_id'] not in (entry.get('unit_id'),entry.get('knowledge_unit_id'),entry.get('source_ref',{}).get('id')):continue
            if card['id'] in seen or card['quote'] not in entry['text']:continue
            condition_refs=[];all_conditions=True
            for i,q in enumerate(card['conditions']):
                location=card.get('condition_ranges',[])[i] if i<len(card.get('condition_ranges',[])) else {}
                candidates=[e for e in bundle['primary_evidence'] if e.get('file_id')==fid and q in e['text'] and (not location.get('page') or e.get('locator',{}).get('page')==location['page'])]
                if not candidates:all_conditions=False;break
                condition_refs.append(deepcopy(candidates[0]['source_ref']))
            if not all_conditions:continue
            page = entry.get('locator', {}).get('page')
            if page is not None and page != card['page']: continue
            seen.add(card['id'])
            from .literature_evidence import assess
            check=assess(card.get('claim',card['quote']),card['quote'],' '.join(card['conditions']))
            cards.append({**card,'file_id':fid,'source_ref':deepcopy(entry['source_ref']),'condition_source_refs':condition_refs,'automated_check':check})
    observations=[];conflicts=[]
    for fid,data in loaded.items():
        if not data:continue
        entries=[e for e in bundle['primary_evidence'] if e.get('file_id')==fid]
        for observation in [*data.get('table_observations',[]),*data.get('chart_observations',[])]:
            quote=observation.get('provenance',{}).get('quote') or observation.get('value_raw','')
            uid=observation.get('provenance',{}).get('unit_id');sid=observation.get('source_id');page=observation.get('provenance',{}).get('page',observation.get('page'))
            def bound(e):
                loc=e.get('locator',{});ref=e.get('source_ref',{});identity=ref.get('id')
                if uid:return identity==uid or e.get('unit_id')==uid or e.get('knowledge_unit_id')==uid
                return bool(sid and (identity==sid or loc.get('source_id')==sid or sid in loc.get('source_ids',[]) or sid in loc.get('observation_locator',{}).get('source_ids',[])))
            matches=[e for e in entries if quote and quote in e['text'] and bound(e) and (page is None or e.get('locator',{}).get('page')==page)]
            if not matches:continue
            references=[deepcopy(e['source_ref']) for e in matches]
            read_units={e.get('source_ref',{}).get('id') for e in entries}|{e.get('unit_id') for e in entries}
            unread=[r['unit_id'] for r in observation.get('conditions',{}).get('context_evidence',[]) if r.get('unit_id') not in read_units]
            observations.append({**observation,'file_id':fid,'source_refs':references,'status':'needs_context_reading' if unread else 'original_located_requires_review','unread_context_units':unread,'can_support_claim':False,'automatic_ranking_allowed':False})
        for conflict in data.get('conflicts',[]):
            evidence=[v for v in conflict.get('evidence',[]) if any(v.get('quote') and v['quote'] in e['text'] and (e.get('source_ref',{}).get('id')==v.get('unit_id') or e.get('unit_id')==v.get('unit_id')) for e in entries)]
            conflicts.append({'field':conflict['field'],'file_id':fid,'state':conflict['state'],'evidence':evidence,'unread_evidence_units':[v['unit_id'] for v in conflict.get('evidence',[]) if v not in evidence and v.get('unit_id')],'status':'requires_original_scope_check','cannot_support_claim_without_reading_both_sides':True})
    section = security.require_section(bundle['section_id'])
    from collections import defaultdict
    groups=defaultdict(list);priority=[q['kind'] for q in chapter_questions(section)]
    for card in sorted(cards,key=lambda c:(c['kind'] not in priority,not bool(c.get('experiment')),c['page'],c['id'])):groups[(card['file_id'],card['kind'])].append(card)
    selected=[];position=0
    while len(selected)<40 and any(position<len(rows) for rows in groups.values()):
        for rows in groups.values():
            if position<len(rows):selected.append(rows[position])
            if len(selected)>=40:break
        position+=1
    kinds={c['kind'] for c in selected}
    questions = [{**q,'status': 'original_located_requires_review' if q['kind'] in kinds else 'needs_original_reading'} for q in chapter_questions(section)]
    return {'schema':'research.brief.v2','cards':selected,'questions':questions,'observations':observations,'conflicts':conflicts,
            'omitted_card_count':len(cards)-len(selected),'selection_policy':'question_kind_file_round_robin','claim_contract':{'all_conditions_must_be_read':True,'external_results_not_project_results':True,'requires_claim_specific_support':True},
            'policy': '仅使用本次已提供原文；卡片分类与对照维度仍需核验，文献结果不证明本项目成果。'}


def chapter_questions(section):
    wanted = {'literature_review': KINDS, 'methodology': ('method', 'dataset', 'limitation'),
              'testing': ('method', 'dataset', 'result', 'limitation'),
              'conclusion': ('result', 'limitation')}.get(section.get('kind'), ('question', 'method', 'limitation'))
    title=section.get('title','当前章节')
    return [{'id':'research:'+k,'kind':k,'question':f'围绕“{title}”，{LABELS[k]}有哪些原文依据？条件、归属和相反证据是什么？'} for k in wanted]
