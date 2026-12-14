"""Deterministic, structured manuscript counts. Never an estimate of provider tokens."""
import hashlib
import json
import re
from fastapi import HTTPException

ALGORITHM = 'manuscript.blocks.v1'
DEFAULT_SCOPE = dict(body=True, abstract=True, abstract_en=False, figure_caption=False,
                     table_caption=False, table=True, formula=False, footnote=False,
                     references=False, appendix=False, code=False, included_kinds=['abstract','introduction','literature','methodology','methods','requirements','system_design','implementation','testing','results','discussion','conclusion','body'], exclude_node_types=['citation'])
DEFAULT_RULE = dict(id='internal.manuscript-count.v1',scope=DEFAULT_SCOPE, unit='mixed', algorithm_version=ALGORITHM,
                    normalization='结构化节点，忽略标点、空白及引用标识。公式按表达式统计，代码按文本统计。',
                    school_requirement_status='pending', source='',
                    note='内部统计可能与 Word 或学校口径不同，请核对终稿。')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def category(kind):
    return {'bibliography':'references','reference':'references','abstract_zh':'abstract'}.get(
        kind, kind if kind in ('abstract','abstract_en','appendix','references') else 'body')


def count(document, kind, rule, revision=None):
    if rule['algorithm_version'] not in (ALGORITHM,'paper-count.v1'):
        raise HTTPException(409, '计数算法版本不同，请保留原记录并按新口径重算')
    scope = {**DEFAULT_SCOPE,**{k:v for k,v in rule['scope'].items() if k in ('body','abstract','abstract_en','figure_caption','table_caption','table','formula','footnote','references','appendix','code')}}
    def render(node):
        name = node.get('type')
        attrs = node.get('attrs') or {}
        if name == 'text':
            if not scope['code'] and any(m.get('type')=='code' for m in node.get('marks',[])):
                return ' '
            return node.get('text','')
        if name == 'figure':return attrs.get('caption','') if scope['figure_caption'] else ' '
        if name == 'footnote':return attrs.get('noteText','') if scope['footnote'] else ' '
        if name in ('formula','inlineFormula'):
            return (attrs.get('latex') or attrs.get('expression','')) if scope['formula'] else ' '
        if name in ('citation','crossReference','hardBreak'):return ' '
        if name == 'codeBlock' and not scope['code']:return ' '
        if name in ('tableCaption','figureCaption') and not scope['table_caption' if name=='tableCaption' else 'figure_caption']:return ''
        divider = '' if name in ('paragraph','heading') else '\n'
        if name == 'table':
            title = (attrs.get('caption') or attrs.get('title') or '') if scope['table_caption'] else ''
            cells = [render(c) for c in node.get('content',[])] if scope['table'] else []
            return '\n'.join(filter(None,[title,*cells]))
        return divider.join(render(c) for c in node.get('content',[]))
    text = render(document or {})
    zh = len(re.findall(r'[\u3400-\u9fff]',text))
    en = len(re.findall(r"[a-zA-Z]+(?:[-'’][a-zA-Z]+)*",text))
    units = {'mixed':zh+en,'chinese':zh,'english':en,'characters':len(re.sub(r'\s','',text))}
    included = scope.get(category(kind),True)
    raw = units[rule['unit']]
    return dict(chinese=zh, english=en, characters=len(text), internal_total=zh+en,
                software_count=None, included=included, actual_count=raw,
                counted=raw if included else 0, count_revision_id=digest([revision,document,kind,rule]),
                draft_revision_id=revision, algorithm_version=ALGORITHM)


def diagnose(row, document, rule, revision=None):
    counts=count(document,row['kind'],rule,revision)
    value=counts['actual_count']
    status='below' if value<row['min'] else 'above' if value>row['max'] else 'within'
    gap=row.get('material_status') in ('missing','partial')
    messages=[]
    if gap:messages.append((row.get('evidence_summary') or {}).get('evidence_summary') or '补充可核验材料，避免扩写无依据的结论')
    if status=='above':messages.append('核对重复背景和超出职责的内容，优先局部压缩，保留引用与限定条件')
    if status=='below':messages.append('核对必需论点，依据不足时先补材料，覆盖充分时可申请转出余量')
    seen=set();duplicates=[]
    for node in (document or {}).get('content',[]):
        if node.get('type')!='paragraph':continue
        text=''.join(n.get('text','') for n in node.get('content',[])).strip()
        if len(text)>=15 and text in seen:duplicates.append(node.get('attrs',{}).get('nodeId'))
        seen.add(text)
    if duplicates:messages.append('逐段核对重复内容，确认是否可合并')
    return {**counts,'delta':value-row['target'],'range_status':status,'in_range':status=='within',
            'has_material_gap':gap,'suggest_transfer':status!='within' and not row['locked'],
            'duplicate_nodes':duplicates,'actions':messages}


def normalize(rule):
    from . import db
    options=rule['scope'] if isinstance(rule['scope'],dict) else db.loads(rule['scope'],{})
    mask={**DEFAULT_SCOPE, **{k:v for k,v in options.items() if k in DEFAULT_SCOPE and type(v) is bool}}
    for key,category_name in [('table','table'),('figure','figure_caption'),('footnote','footnote'),('formula','formula'),('inlineFormula','formula'),('codeBlock','code')]:
        if key in options.get('exclude_node_types',[]):mask[category_name]=False
    unit=rule.get('unit','mixed')
    if unit=='chinese_characters_plus_english_words':unit='mixed'
    if unit not in ('chinese','english','mixed','characters'):raise HTTPException(422,'无法使用该计数单位，请选择已支持的计数规则')
    for node_type in options.get('exclude_node_types',[]):
        if node_type in ('citation','crossReference','hardBreak','table','figure','footnote','formula','inlineFormula','codeBlock'):continue
        raise HTTPException(422,'不支持的排除节点类型')
    return {**rule,'unit':unit,'scope':mask}


def measure(doc,kind,rule,rev=None):
    from . import db
    normalized=normalize(rule)
    opts=rule['scope'] if isinstance(rule['scope'],dict) else db.loads(rule['scope'],{})
    kinds=opts.get('included_kinds')
    if category(kind) in opts and type(opts[category(kind)]) is bool:
        normalized['scope'][category(kind)]=opts[category(kind)]
    elif kinds is not None:
        normalized['scope'][category(kind)]=kind in kinds or (category(kind)=='body' and 'body' in kinds)
    result=count(doc,kind,normalized,rev)
    return {**result,'total':result['counted'],'excluded':not result['included'],'counting_rule_id':rule.get('id')}


def snapshot_report(snapshot,rid=None,section_ids=None):
    from . import db
    pid=snapshot['project']['id']
    if not rid:return None
    b=db.one("SELECT * FROM paper_budgets WHERE project_id=? AND id=? AND status IN ('confirmed','superseded')",(pid,rid))
    if not b:raise HTTPException(409,'无法恢复导出使用的篇幅版本')
    rule=db.one('SELECT * FROM counting_rules WHERE id=? AND project_id=?',(b['counting_rule_id'],pid))
    if not rule:raise HTTPException(409,'无法恢复导出使用的计数口径')
    rows={r['section_id']:r for r in db.rows('SELECT * FROM paper_budget_sections WHERE budget_revision_id=?',(rid,))}
    result=[]
    for s in snapshot['sections']:
        sid=s['id']
        if section_ids and sid not in section_ids:continue
        row=rows.get(sid);rev=snapshot['revisions'].get(sid) or {};doc=rev.get('document') or {}
        if isinstance(doc,str):doc=db.loads(doc,{})
        stats=measure(doc,s['kind'],rule,rev.get('id'))
        stats.update(section_id=sid,title=s['title'],target=row['target_words'] if row else None)
        if row:stats.update(min=row['min_words'],max=row['max_words'],delta=stats['actual_count']-row['target_words'],in_range=row['min_words']<=stats['actual_count']<=row['max_words'])
        result.append(stats)
    total=sum(r['total'] for r in result)
    evidence=db.loads(rule.get('evidence_json'),{})
    calibration=db.loads(rule.get('calibration_json'),{})
    supported=(rule['school_requirement_status']=='confirmed' and bool(evidence.get('title'))
               and bool(evidence.get('source_ref')) and calibration.get('accepted') is True and bool(calibration.get('samples')))
    return dict(budget_revision_id=rid,counting_rule_id=rule['id'],algorithm_version=ALGORITHM,
                unit=rule['unit'],scope=db.loads(rule['scope'],{}),school_requirement_status=rule['school_requirement_status'],
                school_evidence=evidence,calibration=calibration,
                school_compliance_claim_supported=supported,
                calibration_deltas=[{'label':x['label'],'delta':x['delta']} for x in calibration.get('samples',[])],
                total_min=b['total_min'],total_target=b['total_target'],total_max=b['total_max'],reserve=b['reserve'],
                total_actual=total,partial=bool(section_ids),sections=result,
                in_range=None if section_ids or any(r['target'] is None for r in result) else b['total_min']<=total<=b['total_max'],
                note=('该结果仅按记录的规则和校准样例计算，不构成学校认证。' if supported else
                      '当前为内部统计；学校口径尚未完成来源记录与样例校准，不得据此声称符合学校要求。'))
