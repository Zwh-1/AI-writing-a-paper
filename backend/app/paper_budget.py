"""Versioned chapter-length budgets, counting rules and deterministic allocation."""
import json
import math
from collections import defaultdict
from fastapi import HTTPException
from . import db, security, documents
from .writing_agent.common import digest

ALGORITHM_VERSION = "paper-count.v1"
ALLOCATOR_VERSION = "paper-budget-allocator.v1"
DEFAULT_SCOPE = {"included_kinds": ["abstract", "introduction", "literature", "methodology", "methods", "requirements", "system_design", "implementation", "testing", "results", "discussion", "conclusion", "body"], "exclude_node_types": ["citation"]}
WEIGHTS = {"abstract": 0.3, "abstract_en": 0.0, "introduction": 0.8, "literature": 1.0, "literature_review": 1.0, "methodology": 1.1, "methods": 1.1, "requirements": 0.9, "system_design": 1.5, "implementation": 1.4, "testing": 1.2, "results": 1.2, "discussion": 1.1, "conclusion": 0.5, "body": 1.0}


def _project(pid):
    return security.require_project(pid)


def _int(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise HTTPException(422, f"{name}必须是大于等于{minimum}的整数")
    return value


def _rule(pid, value=None):
    if value:
        row = db.one("SELECT * FROM counting_rules WHERE id=? AND project_id=?", (value, pid))
        if not row:
            raise HTTPException(404, "计数规则不存在或不属于当前项目")
        return row
    row = db.one("SELECT * FROM counting_rules WHERE project_id=? ORDER BY created_at DESC LIMIT 1", (pid,))
    if row:
        return row
    rid = db.uid()
    db.execute("INSERT INTO counting_rules(id,project_id,scope,unit,algorithm_version,normalization,school_requirement_status,note,created_at) VALUES(?,?,?,?,?,?,?,?,?)", (rid, pid, db.dumps(DEFAULT_SCOPE), "chinese_characters_plus_english_words", ALGORITHM_VERSION, "统计中文字符和英文单词，保留原始字符数，不把Markdown标记计入内部总量", "pending", "内部统计口径，最终提交前需按学校或Word要求复核", db.now()))
    return db.one("SELECT * FROM counting_rules WHERE id=?", (rid,))


def _scope(rule):
    return db.loads(rule["scope"], DEFAULT_SCOPE) if isinstance(rule, dict) else DEFAULT_SCOPE


def _count(text):
    value = documents.counts(text or "")
    return {"chinese": value["chinese"], "english": value["english"], "characters": value["characters"], "total": value["total"]}


def count_section(section, rule):
    from .manuscript_counts import measure
    rev=documents.current(section) or {}
    return measure(db.loads(rev.get('document'),{}),section['kind'],rule,rev.get('id'))


def _sections(pid):
    return db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived' ORDER BY position,id", (pid,))


def _default_section(section, rule):
    target = int(section.get("target_words") or 0)
    minimum = max(0, math.floor(target * 0.6))
    maximum = max(target, math.ceil(target * 1.4))
    count = count_section(section, rule)
    return {"section_id": section["id"], "title": section["title"], "kind": section["kind"], "weight": WEIGHTS.get(section["kind"], 1.0), "rationale": "依据本章论证任务、实现复杂度和已有章节职责形成的初始建议，待作者确认。", "min": minimum, "target": target, "max": maximum, "locked": False, "scope_note": section.get("goal", ""), "material_status": "unknown", "evidence_summary": {"facts": 0, "sources": 0, "note": "尚未完成证据充分程度审阅"}, "actual_count": count["total"], "actual_breakdown": count, "count_revision_id": digest([rule["id"], rule["algorithm_version"], section["id"], section.get("current_revision_id")])[:24], "delta": count["total"] - target}


def _row(section, saved, rule):
    base = _default_section(section, rule)
    if saved:
        # Actual text is live state. Recompute it on every read while keeping
        # the author's budget inputs versioned in the snapshot.
        base.update({"weight": saved["weight"], "rationale": saved["rationale"], "min": saved["min_words"], "target": saved["target_words"], "max": saved["max_words"], "locked": bool(saved["locked"]), "scope_note": saved["scope_note"], "material_status": saved["material_status"], "evidence_summary": db.loads(saved["evidence_summary"], {})})
        base["delta"] = base["actual_count"] - base["target"]
    measured=base['actual_breakdown']
    base.update(actual_count=measured['actual_count'],delta=measured['actual_count']-base['target'],
                count_revision_id=measured['count_revision_id'],included=measured['included'],
                in_range=base['min']<=measured['actual_count']<=base['max'])
    if ('测试' in section['title'] or 'test' in section['kind']) and base['material_status']=='unknown':
        base['material_status']='missing'
        base['evidence_summary']={'note':'待核对真实执行记录或结果材料。证据不足时仅说明测试设计。'}
    return base


def validate_values(total_min, total_target, total_max, reserve, sections):
    sections=[r for r in sections if r.get('included',True)]
    errors = [] if sections else [{'code':'empty_scope','message':'当前没有计入范围的章节'}]
    if total_min > total_target: errors.append({"code": "total_min_gt_target", "message": "总量下限不能大于总目标", "values": {"total_min": total_min, "total_target": total_target}})
    if total_target > total_max: errors.append({"code": "total_target_gt_max", "message": "总目标不能大于总量上限", "values": {"total_target": total_target, "total_max": total_max}})
    if reserve < 0: errors.append({"code": "negative_reserve", "message": "修订余量不能为负数"})
    for item in sections:
        if item["min"] > item["target"] or item["target"] > item["max"]:
            errors.append({"code": "section_range_invalid", "section_id": item["section_id"], "message": "章节目标必须处于下限和上限之间", "values": {"min": item["min"], "target": item["target"], "max": item["max"]}})
    minimum_sum = sum(x["target"] if x["locked"] else x["min"] for x in sections) + reserve
    maximum_sum = sum(x["target"] if x["locked"] else x["max"] for x in sections) + reserve
    target_sum = sum(x["target"] for x in sections) + reserve
    if minimum_sum > total_max: errors.append({"code": "minimum_exceeds_total_max", "message": "章节下限加修订余量超过总量上限", "difference": minimum_sum - total_max, "minimum_sum": minimum_sum, "total_max": total_max})
    if maximum_sum < total_min: errors.append({"code": "maximum_below_total_min", "message": "章节上限加修订余量低于总量下限", "difference": total_min - maximum_sum, "maximum_sum": maximum_sum, "total_min": total_min})
    if not minimum_sum<=total_target<=maximum_sum:
        errors.append(dict(code='target_outside_capacity',message='锁定项与章节上下限无法满足总目标',difference=max(minimum_sum-total_target,total_target-maximum_sum)))
    if target_sum != total_target: errors.append({"code": "target_sum_mismatch", "message": "章节目标加修订余量必须等于总目标", "difference": target_sum - total_target, "target_sum": target_sum, "total_target": total_target})
    return {"feasible": not errors, "errors": errors, "sums": {"min": minimum_sum, "target": target_sum, "max": maximum_sum, "reserve": reserve}}


def _allocate(total, sections):
    from fractions import Fraction
    targets = {r['section_id']:r['target'] if r['locked'] else r['min'] for r in sections}
    remaining = total - sum(targets.values())
    active = {r['section_id']:r for r in sections if not r['locked'] and r['max']>r['min']}
    capacity = sum(r['max']-r['min'] for r in active.values())
    if remaining < 0 or remaining > capacity:
        raise HTTPException(409, {'code':'BUDGET_CAPACITY','message':'请调整锁定项、章节区间或修订余量',
                                  'difference':max(-remaining,remaining-capacity)})
    while remaining:
        weights = {k:Fraction(str(r['weight'])) for k,r in active.items()}
        if not sum(weights.values()):weights=dict.fromkeys(active,1)
        denom=sum(weights.values())
        shares={k:Fraction(remaining)*w/denom for k,w in weights.items()}
        capped=[k for k,v in shares.items() if v >= active[k]['max']-targets[k]]
        if capped:
            for k in capped:
                limit=active.pop(k)['max'];remaining-=limit-targets[k];targets[k]=limit
            continue
        for k,v in shares.items():targets[k]+=int(v);remaining-=int(v)
        for k in sorted(shares,key=lambda k:(int(shares[k])-shares[k],k))[:remaining]:targets[k]+=1
        break
    return targets


def _get_budget(pid, rid=None):
    project = _project(pid)
    rid = rid or project.get("current_budget_revision_id")
    row = db.one("SELECT * FROM paper_budgets WHERE id=? AND project_id=?", (rid, pid)) if rid else db.one("SELECT * FROM paper_budgets WHERE project_id=? ORDER BY created_at DESC LIMIT 1", (pid,))
    return row


def _serialize(pid, budget):
    if not budget: return None
    rule = db.one("SELECT * FROM counting_rules WHERE id=?", (budget["counting_rule_id"],))
    sections = _sections(pid)
    saved = {x["section_id"]: x for x in db.rows("SELECT * FROM paper_budget_sections WHERE budget_revision_id=?", (budget["id"],))}
    items = [_row(s, saved.get(s["id"]), rule) for s in sections]
    validation = validate_values(budget["total_min"], budget["total_target"], budget["total_max"], budget["reserve"], items)
    project = db.one('SELECT outline_revision FROM projects WHERE id=?', (pid,))
    head=(db.one('SELECT revision_id FROM paper_plan_heads WHERE project_id=?',(pid,)) or {}).get('revision_id')
    if head!=budget['paper_plan_revision_id']:
        validation['feasible']=False
        validation['errors'].append(dict(code='plan_changed',message='全文方案已变化，请按新版本创建草案'))
    if project and int(project['outline_revision']) != int(budget['outline_revision_id']):
        validation['feasible'] = False
        validation['errors'].append({'code': 'outline_changed', 'message': '提纲版本已变化，请基于当前提纲创建新的预算草案', 'budget_outline_revision': budget['outline_revision_id'], 'current_outline_revision': project['outline_revision']})
    for s,row in zip(sections,items):
        from .manuscript_counts import diagnose,normalize
        revision=documents.current(s) or {}
        row['diagnosis']=diagnose({**row,'kind':s['kind']},db.loads(revision.get('document'),{}),normalize(rule),revision.get('id'))
        if row['section_id'] in saved:
            persisted=saved[row['section_id']]
            row['recorded_count']={'count_revision_id':persisted['count_revision_id'],'actual_count':persisted['actual_count']}
    from .budget_outline import changes
    delta=changes(pid,budget['id'],items)
    revision_hash=digest([budget,rule,items,validation,delta])
    return {"outline_changes":delta,"revision_hash":revision_hash,"budget": {**budget, "status": budget["status"]}, "counting_rule": {**rule, "scope": _scope(rule), "evidence": db.loads(rule.get("evidence_json"), {}), "calibration": db.loads(rule.get("calibration_json"), {})}, "sections": items, "validation": validation, "allocator_version": ALLOCATOR_VERSION, "events": db.rows("SELECT * FROM paper_budget_events WHERE budget_revision_id=? ORDER BY created_at", (budget["id"],))}


def current(pid):
    return _serialize(pid, _get_budget(pid))


@db.atomic
def create_draft(pid, body=None):
    project = _project(pid); body = body or {}
    with db.transaction():
        source = _get_budget(pid)
        rule = _rule(pid, body.get("counting_rule_id") or (source or {}).get("counting_rule_id"))
        # Each draft owns a separate rule. Its settings can never mutate historical counts.
        if db.one('SELECT id FROM paper_budgets WHERE counting_rule_id=?',(rule['id'],)):
            new_id=db.uid()
            db.execute('INSERT INTO counting_rules(id,project_id,scope,unit,algorithm_version,normalization,school_requirement_status,note,confirmed_at,created_at,evidence_json,calibration_json) SELECT ?,project_id,scope,unit,algorithm_version,normalization,school_requirement_status,note,NULL,?,evidence_json,calibration_json FROM counting_rules WHERE id=?',(new_id,db.now(),rule['id']))
            rule=_rule(pid,new_id)
        sections = _sections(pid)
        total_target = _int(body.get("total_target", source["total_target"] if source else project["target_words"]), "总目标")
        total_min = _int(body.get("total_min", source["total_min"] if source else total_target), "总量下限")
        total_max = _int(body.get("total_max", source["total_max"] if source else total_target), "总量上限")
        reserve = _int(body.get("reserve", source["reserve"] if source else 0), "修订余量")
        rid = db.uid(); outline_revision = int(project["outline_revision"])
        plan = (db.one('SELECT revision_id FROM paper_plan_heads WHERE project_id=?',(pid,)) or {}).get('revision_id')
        if body.get('paper_plan_revision_id') and body['paper_plan_revision_id']!=plan:raise HTTPException(409,'全文方案版本已变化')
        from .budget_evidence import material
        evidence=material(pid,sections,plan)
        db.execute("INSERT INTO paper_budgets(id,project_id,outline_revision_id,paper_plan_revision_id,counting_rule_id,total_min,total_target,total_max,reserve,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (rid, pid, outline_revision, plan, rule["id"], total_min, total_target, total_max, reserve, "draft", db.now()))
        for section in sections:
            item = _default_section(section, rule)
            old = db.one("SELECT * FROM paper_budget_sections WHERE budget_revision_id=? AND section_id=?", (source["id"], section["id"])) if source else None
            if old: item = _row(section, old, rule)
            evidence_row=evidence[section['id']]
            item.update(material_status=evidence_row['material_status'],evidence_summary=evidence_row)
            if not old:item.update(rationale=evidence_row['suggestion']['rationale'],count_revision_id=item['actual_breakdown']['count_revision_id'])
            db.execute("INSERT INTO paper_budget_sections VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (rid, section["id"], item["weight"], item["rationale"], item["min"], item["target"], item["max"], int(item["locked"]), item["scope_note"], item["material_status"], db.dumps(item["evidence_summary"]), item["actual_count"], item["count_revision_id"], item["delta"]))
        db.execute("INSERT INTO paper_budget_events VALUES(?,?,?,?,?,?)", (db.uid(), pid, rid, "draft_created", db.dumps({"source_budget_revision_id": source["id"] if source else None}), db.now()))
    return _serialize(pid, db.one("SELECT * FROM paper_budgets WHERE id=?", (rid,)))


@db.atomic
def update_draft(pid, rid, body):
    _project(pid)
    budget = db.one("SELECT * FROM paper_budgets WHERE id=? AND project_id=?", (rid, pid))
    if not budget: raise HTTPException(404, "预算版本不存在")
    if budget["status"] != "draft": raise HTTPException(409, "已确认预算不可直接修改，请创建新草案")
    if body.get('expected_hash') and _serialize(pid,budget)['revision_hash']!=body['expected_hash']:raise HTTPException(409,'草案已变化，请重新加载')
    if 'counting_rule' in body:update_counting_rule(pid,budget['counting_rule_id'],body['counting_rule'])
    fields = {k: _int(body[k], k) for k in ("total_min", "total_target", "total_max", "reserve") if k in body}
    sections = body.get("sections")
    with db.transaction():
        if fields:
            db.execute("UPDATE paper_budgets SET " + ",".join(f"{k}=?" for k in fields) + " WHERE id=?", (*fields.values(), rid))
        if sections is not None:
            if not isinstance(sections, list): raise HTTPException(422, "章节预算必须是数组")
            valid = {s["id"]: s for s in _sections(pid)}
            for item in sections:
                if not isinstance(item,dict):raise HTTPException(422,'章节参数无效')
                sid = item.get("section_id")
                if sid not in valid: raise HTTPException(422, "章节不属于当前项目")
                saved=db.one('SELECT * FROM paper_budget_sections WHERE budget_revision_id=? AND section_id=?',(rid,sid))
                if not saved:raise HTTPException(409,'目录变化，请创建新草案')
                item={**saved,'min':saved['min_words'],'target':saved['target_words'],'max':saved['max_words'],'locked':bool(saved['locked']),**item}
                if type(item['locked']) is not bool or type(item['weight']) not in (int,float) or not math.isfinite(item['weight']):raise HTTPException(422,'权重或锁定值无效')
                if saved['locked'] and item['locked'] and any(item[k]!=saved[k+'_words'] for k in ('min','target','max')):raise HTTPException(409,'请先解锁，再修改章节区间')
                values = {"weight": float(item.get("weight", 1)), "rationale": str(item.get("rationale", "")), "min_words": _int(item.get("min", 0), "章节下限"), "target_words": _int(item.get("target", 0), "章节目标"), "max_words": _int(item.get("max", 0), "章节上限"), "locked": int(bool(item.get("locked", False))), "scope_note": str(item.get("scope_note", "")), "material_status": saved["material_status"]}
                if values["weight"] < 0: raise HTTPException(422, "章节权重不能为负数")
                db.execute("UPDATE paper_budget_sections SET weight=?,rationale=?,min_words=?,target_words=?,max_words=?,locked=?,scope_note=?,material_status=?,delta=actual_count-? WHERE budget_revision_id=? AND section_id=?", (values["weight"], values["rationale"], values["min_words"], values["target_words"], values["max_words"], values["locked"], values["scope_note"], values["material_status"], values["target_words"], rid, sid))
        db.execute("INSERT INTO paper_budget_events VALUES(?,?,?,?,?,?)", (db.uid(), pid, rid, "draft_updated", db.dumps(body), db.now()))
    return _serialize(pid, db.one("SELECT * FROM paper_budgets WHERE id=?", (rid,)))


def validate(pid, rid):
    value = _serialize(pid, db.one("SELECT * FROM paper_budgets WHERE id=? AND project_id=?", (rid, pid)))
    if not value: raise HTTPException(404, "预算版本不存在")
    return value["validation"]


def suggest(pid, rid, apply=False):
    value = _serialize(pid, db.one("SELECT * FROM paper_budgets WHERE id=? AND project_id=?", (rid, pid)))
    if not value: raise HTTPException(404, "预算版本不存在")
    items = [x for x in value["sections"] if x.get("included", True)]
    if any(e['code'] in ('outline_changed','plan_changed','empty_scope','section_range_invalid') for e in value['validation']['errors']):
        raise HTTPException(409,'请先核对提纲、全文方案和章节区间')
    proposed = _allocate(value["budget"]["total_target"] - value["budget"]["reserve"], items)
    rows = [{"section_id": x["section_id"], "title": x["title"], "target": proposed.get(x["section_id"], x["target"]), "reason": x["rationale"], "locked": x["locked"]} for x in items]
    if apply:
        existing = {x["section_id"]: x for x in items}
        update_draft(pid, rid, {"sections": [{**existing[x["section_id"]], "target": x["target"]} for x in rows]})
    return {"allocator_version": ALLOCATOR_VERSION, "suggestions": rows, "applied": bool(apply)}


@db.atomic
def confirm(pid, rid, expected_hash=None):
    _project(pid)
    state=db.one('SELECT status FROM paper_budgets WHERE id=? AND project_id=?',(rid,pid))
    if state and state['status']=='confirmed':return current(pid)
    if state and state['status']!='draft':raise HTTPException(409,'请从历史版本创建新草案后再确认')
    value = _serialize(pid, db.one("SELECT * FROM paper_budgets WHERE id=? AND project_id=?", (rid, pid)))
    if not value: raise HTTPException(404, "预算版本不存在")
    if expected_hash and expected_hash!=value['revision_hash']:raise HTTPException(409,'预算、正文或目录已经更新，请重新预览')
    if not value["validation"]["feasible"]: raise HTTPException(409, {"code": "BUDGET_NOT_FEASIBLE", "validation": value["validation"]})
    with db.transaction():
        db.execute("UPDATE paper_budgets SET status='superseded',superseded_at=? WHERE project_id=? AND status='confirmed'", (db.now(), pid))
        db.execute("UPDATE paper_budgets SET status='confirmed',confirmed_at=? WHERE id=?", (db.now(), rid))
        db.execute('UPDATE counting_rules SET confirmed_at=? WHERE id=?',(db.now(),value['counting_rule']['id']))
        for item in value['sections']:
            db.execute('UPDATE paper_budget_sections SET actual_count=?,count_revision_id=?,delta=? WHERE budget_revision_id=? AND section_id=?',(item['actual_count'],item['count_revision_id'],item['delta'],rid,item['section_id']))
            db.execute("UPDATE sections SET target_words=? WHERE id=? AND project_id=?", (item["target"], item["section_id"], pid))
        db.execute("UPDATE projects SET current_budget_revision_id=?,target_words=?,updated_at=? WHERE id=?", (rid, value["budget"]["total_target"], db.now(), pid))
        db.execute("INSERT INTO paper_budget_events VALUES(?,?,?,?,?,?)", (db.uid(), pid, rid, "confirmed", db.dumps({"outline_revision_id": value["budget"]["outline_revision_id"], "allocator_version": ALLOCATOR_VERSION}), db.now()))
    return _serialize(pid, db.one("SELECT * FROM paper_budgets WHERE id=?", (rid,)))



@db.atomic
def _validate_rule_record(kind, value):
    """Validate bounded user-attested school-rule and calibration metadata."""
    import re
    if kind == 'evidence':
        allowed = {'institution', 'title', 'source_ref', 'source_hash', 'locator', 'requirement', 'note'}
        if set(value) - allowed: raise HTTPException(422, '学校规则来源包含未知字段')
        result = {}
        for key in allowed:
            item = value.get(key, '')
            if not isinstance(item, str) or len(item) > 2000: raise HTTPException(422, f'学校规则来源字段无效：{key}')
            result[key] = item.strip()
        if result['source_hash'] and not re.fullmatch(r'[0-9a-fA-F]{64}', result['source_hash']):
            raise HTTPException(422, '来源文件哈希必须是 SHA-256')
        return result
    allowed = {'comparator', 'samples', 'accepted', 'verified_by', 'note'}
    if set(value) - allowed: raise HTTPException(422, '字数校准记录包含未知字段')
    samples = value.get('samples', [])
    if not isinstance(samples, list) or len(samples) > 30: raise HTTPException(422, '校准样例须为 0 至 30 项')
    checked = []
    for sample in samples:
        if not isinstance(sample, dict) or set(sample) - {'label', 'comparator_count', 'workbench_count', 'note', 'source_hash'}:
            raise HTTPException(422, '校准样例格式无效')
        label = sample.get('label', '')
        if not isinstance(label, str) or not label.strip() or len(label) > 200: raise HTTPException(422, '校准样例必须有名称')
        left, right = _int(sample.get('comparator_count'), '对照字数'), _int(sample.get('workbench_count'), '工作台字数')
        note, source_hash = sample.get('note', ''), sample.get('source_hash', '')
        if not isinstance(note, str) or len(note) > 2000 or not isinstance(source_hash, str): raise HTTPException(422, '校准样例说明无效')
        if source_hash and not re.fullmatch(r'[0-9a-fA-F]{64}', source_hash): raise HTTPException(422, '校准样例哈希必须是 SHA-256')
        checked.append({'label':label.strip(),'comparator_count':left,'workbench_count':right,'delta':right-left,'note':note.strip(),'source_hash':source_hash.lower()})
    accepted = value.get('accepted', False)
    if type(accepted) is not bool: raise HTTPException(422, '校准确认状态无效')
    comparator, verifier, note = value.get('comparator',''), value.get('verified_by',''), value.get('note','')
    if any(not isinstance(x,str) or len(x)>500 for x in (comparator,verifier,note)): raise HTTPException(422, '校准说明字段无效')
    return {'comparator':comparator.strip(),'samples':checked,'accepted':accepted,'verified_by':verifier.strip(),'note':note.strip(),'verified_at':db.now() if accepted else None}


def update_counting_rule(pid, rid, body):
    _project(pid)
    if not isinstance(body, dict):
        raise HTTPException(422, '计数规则输入无效')
    row = _rule(pid, rid)
    if db.one("SELECT id FROM paper_budgets WHERE counting_rule_id=? AND status!='draft'", (rid,)):
        raise HTTPException(409, '该计数规则已经冻结，请新建篇幅草案')
    allowed = {'scope', 'unit', 'normalization', 'school_requirement_status', 'note', 'evidence', 'calibration'}
    values = {key: body[key] for key in allowed if key in body}
    if 'scope' in values:
        if not isinstance(values['scope'], dict): raise HTTPException(422, '计数范围必须是对象')
        from .manuscript_counts import DEFAULT_SCOPE as keys
        for k,v in values['scope'].items():
            if k in keys and type(v) is bool:continue
            if k in ('included_kinds','exclude_node_types') and isinstance(v,list) and all(isinstance(n,str) for n in v):continue
            raise HTTPException(422,'统计范围字段或类型无效')
        values['scope'] = db.dumps(values['scope'])
    for key in ('evidence', 'calibration'):
        if key in values:
            if not isinstance(values[key], dict): raise HTTPException(422, f'{key}必须是对象')
            values[key + '_json'] = db.dumps(_validate_rule_record(key, values.pop(key)))
    if values.get('school_requirement_status', row['school_requirement_status']) not in ('pending', 'author_confirmed', 'not_applicable', 'confirmed'):
        raise HTTPException(422, '计数规则状态无效')
    if values.get('unit', row['unit']) not in ('mixed', 'chinese', 'english', 'characters', 'chinese_characters_plus_english_words'):
        raise HTTPException(422, '计数单位无效')
    for key in ('unit', 'normalization', 'school_requirement_status', 'note'):
        if key in values and not isinstance(values[key], str): raise HTTPException(422, f'{key}必须是字符串')
    if not values:
        return {**row, 'scope': _scope(row)}
    new_id = db.uid()
    record = {key: row[key] for key in ('project_id', 'scope', 'unit', 'algorithm_version', 'normalization', 'school_requirement_status', 'note', 'evidence_json', 'calibration_json')}
    record.update(values)
    evidence = db.loads(record['evidence_json'], {})
    calibration = db.loads(record['calibration_json'], {})
    status = record['school_requirement_status']
    if status == 'confirmed' and not (evidence.get('title') and evidence.get('source_ref') and calibration.get('accepted') is True and calibration.get('samples')):
        raise HTTPException(422, '确认学校口径前，须填写规则来源并至少完成一个样例校准')
    if status == 'not_applicable' and not record['note'].strip():
        raise HTTPException(422, '标记为不适用时，请说明原因')
    with db.transaction():
        confirmed_at = db.now() if status in ('author_confirmed', 'confirmed', 'not_applicable') else None
        db.execute('INSERT INTO counting_rules(id,project_id,scope,unit,algorithm_version,normalization,school_requirement_status,note,confirmed_at,created_at,evidence_json,calibration_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', (new_id, record['project_id'], record['scope'], record['unit'], record['algorithm_version'], record['normalization'], status, record['note'], confirmed_at, db.now(), record['evidence_json'], record['calibration_json']))
        db.execute("UPDATE paper_budgets SET counting_rule_id=? WHERE project_id=? AND counting_rule_id=? AND status='draft'",(new_id,pid,rid))
    updated = _rule(pid, new_id)
    return {**updated, 'scope': _scope(updated), 'evidence': db.loads(updated.get('evidence_json'), {}), 'calibration': db.loads(updated.get('calibration_json'), {}), 'supersedes': rid}


@db.atomic
def transfer(pid, rid, body):
    _project(pid)
    budget = db.one('SELECT * FROM paper_budgets WHERE id=? AND project_id=?', (rid, pid))
    if not budget: raise HTTPException(404, '预算版本不存在')
    if budget['status'] != 'draft': raise HTTPException(409, '已确认预算不可直接转移，请创建新草案')
    source_id, target_id = body.get('from_section_id'), body.get('to_section_id')
    amount = _int(body.get('amount'), '转移数量', 1)
    loaded=_serialize(pid,budget)
    if body.get('expected_hash') and loaded['revision_hash']!=body['expected_hash']:raise HTTPException(409,'草案已变化，请重新核对转移')
    included={r['section_id'] for r in loaded['sections'] if r['included']}
    if not {source_id,target_id}<=included|{'reserve'}:raise HTTPException(422,'转移章节未计入或不属于此项目')
    if 'reserve' in (source_id,target_id) and source_id!=target_id:
        sid=target_id if source_id=='reserve' else source_id
        delta=amount if source_id=='reserve' else -amount
        row=db.one('SELECT * FROM paper_budget_sections WHERE budget_revision_id=? AND section_id=?',(rid,sid))
        if not row:raise HTTPException(404,'目标章节不存在')
        if row['locked'] or budget['reserve']<delta or not row['min_words']<=row['target_words']+delta<=row['max_words']:
            raise HTTPException(409,'余量不足、目标已锁定或将突破章节上下限')
        db.execute('UPDATE paper_budgets SET reserve=reserve-? WHERE id=?',(delta,rid))
        db.execute('UPDATE paper_budget_sections SET target_words=target_words+?,delta=delta-? WHERE budget_revision_id=? AND section_id=?',(delta,delta,rid,sid))
        db.execute('INSERT INTO paper_budget_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,rid,'transfer',db.dumps(body),db.now()))
        return _serialize(pid,_get_budget(pid,rid))
    if not source_id or not target_id or source_id == target_id: raise HTTPException(422, '转出和转入章节必须不同')
    source = db.one('SELECT * FROM paper_budget_sections WHERE budget_revision_id=? AND section_id=?', (rid, source_id))
    target = db.one('SELECT * FROM paper_budget_sections WHERE budget_revision_id=? AND section_id=?', (rid, target_id))
    if not source or not target: raise HTTPException(404, '转移章节不属于预算版本')
    if source['locked'] or target['locked']: raise HTTPException(409, '锁定章节不能参与预算转移')
    if source['target_words'] - amount < source['min_words'] or target['target_words'] + amount > target['max_words']:
        raise HTTPException(409, '预算转移会突破章节上下限')
    with db.transaction():
        db.execute('UPDATE paper_budget_sections SET target_words=?,delta=actual_count-? WHERE budget_revision_id=? AND section_id=?', (source['target_words'] - amount, source['target_words'] - amount, rid, source_id))
        db.execute('UPDATE paper_budget_sections SET target_words=?,delta=actual_count-? WHERE budget_revision_id=? AND section_id=?', (target['target_words'] + amount, target['target_words'] + amount, rid, target_id))
        db.execute('INSERT INTO paper_budget_events VALUES(?,?,?,?,?,?)', (db.uid(), pid, rid, 'transfer', db.dumps({'from_section_id': source_id, 'to_section_id': target_id, 'amount': amount, 'reason': body.get('reason', '')}), db.now()))
    return _serialize(pid, budget)

def history(pid):
    _project(pid)
    return [_serialize(pid, row) for row in db.rows("SELECT * FROM paper_budgets WHERE project_id=? ORDER BY created_at DESC", (pid,))]


def section(pid, sid):
    _project(pid)
    s = db.one("SELECT * FROM sections WHERE id=? AND project_id=?", (sid, pid))
    if not s: raise HTTPException(404, "章节不存在")
    value = current(pid)
    return {"project_id": pid, "section_id": sid, "budget": next((x for x in (value or {}).get("sections", []) if x["section_id"] == sid), None), "budget_revision_id": (value or {}).get("budget", {}).get("id")}
