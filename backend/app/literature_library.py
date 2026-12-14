"""Opt-in, project-scoped literature candidates and compare-and-swap publication."""
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

from fastapi import HTTPException
from . import db, security, knowledge_units as units, material_policy
from . import literature_projection as projection

_PUBLISHING = ContextVar('literature_publishing', default=False)
_publish_prepared=ContextVar('literature_prepared',default=None)


def enabled(pid):
    try:
        return bool(db.one('SELECT project_id FROM literature_libraries WHERE project_id=? AND enabled=1', (pid,)))
    except sqlite3.OperationalError as exc:
        if 'no such table' in str(exc):
            return False
        raise


def managed(original):
    return bool(original and enabled(original['project_id']) and material_policy.is_research(original))


def reference_stamp(pid, fid):
    return projection.digest([{k:b[k] for k in ('id','revision','file_id')} for b in books_for(pid,fid)])


def books_for(pid,fid):
    return db.rows("SELECT * FROM bibliography WHERE project_id=? AND COALESCE(json_extract(metadata,'$._studio_deleted'),0)=0 AND (file_id=? OR id IN (SELECT reference_id FROM literature_file_versions WHERE file_id=? AND state='candidate')) ORDER BY id",(pid,fid,fid))


def require_enabled(pid):
    security.require_project(pid)
    row = db.one('SELECT * FROM literature_libraries WHERE project_id=? AND enabled=1', (pid,))
    if not row:
        raise HTTPException(409, '请先为本项目启用文献预处理')
    return row


@db.atomic
def enable(pid, paused=False):
    security.require_project(pid)
    if type(paused) is not bool:
        raise HTTPException(422, '暂停状态须为布尔值')
    db.execute('INSERT INTO literature_libraries(project_id,paused,created_at) VALUES(?,?,?) ON CONFLICT(project_id) DO UPDATE SET paused=excluded.paused', (pid, int(paused), db.now()))
    # Keep existing heads readable, but explicitly retain their unreviewed legacy status.
    for row in db.rows('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id JOIN files f ON f.id=p.file_id WHERE p.project_id=? AND ' + material_policy.research_sql(inventory=True), (pid,)):
        register_candidate(pid, row['id'], legacy=True)
    db.audit(pid, 'literature_library_enabled', {'paused': paused})
    return catalogue(pid)


def register_candidate(pid, identity, legacy=False):
    old = db.one('SELECT * FROM literature_parse_reviews WHERE parse_id=?', (identity,))
    if old:
        return old
    parse = db.one('SELECT * FROM knowledge_parses WHERE id=? AND project_id=?', (identity, pid))
    if not parse:
        raise HTTPException(404, '解析版本不存在')
    head = db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?', (parse['file_id'],))
    data = {'books': books_for(pid,parse['file_id']),
            'pages': db.rows('SELECT id,page_number,review_state,review_note,images FROM pages WHERE file_id=? ORDER BY page_number', (parse['file_id'],)),
            'machine_quality': db.setting('material_parse:' + parse['file_id'], {}),
            'legacy_unreviewed': legacy, 'acknowledgements': [], 'parser_settings': units.structure.native_contract()}
    db.execute('INSERT INTO literature_parse_reviews(parse_id,project_id,file_id,base_parse_id,base_input_hash,reference_revision,state,data_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
        (identity, pid, parse['file_id'], head['parse_id'] if head else None, parse['input_hash'], reference_stamp(pid, parse['file_id']),
         'published' if legacy else 'candidate', db.dumps(data), db.now(), db.now()))
    return db.one('SELECT * FROM literature_parse_reviews WHERE parse_id=?', (identity,))


def guard_activation(pid, identity):
    parse = db.one('SELECT p.*,f.role,f.extension,f.active FROM knowledge_parses p JOIN files f ON f.id=p.file_id WHERE p.id=? AND p.project_id=?', (identity, pid))
    if parse and enabled(pid) and material_policy.is_research({'id': parse['file_id'], 'role': parse['role'], 'extension': parse['extension']}):
        head = db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?', (parse['file_id'],))
        if not _PUBLISHING.get() and (not head or head['parse_id'] != identity):
            raise HTTPException(409, '候选版本须在文献预处理页完成复核并发布，当前版本保持可用')


@contextmanager
def publication():
    token = _PUBLISHING.set(True)
    try:
        yield
    finally:
        _PUBLISHING.reset(token)


def authorize_original_download(pid, fid):
    security.require_project(pid)
    original=units.file_record(pid,fid)
    if managed(original):
        if not original['active']:
            raise HTTPException(410,'文献已停用；请在工作区使用保留的书目与引用历史')
        published_parse(pid,fid)
    return original


def published_parse(pid, fid):
    row = db.one('SELECT p.* FROM knowledge_heads h JOIN knowledge_parses p ON p.id=h.parse_id WHERE h.file_id=? AND p.project_id=?', (fid, pid))
    if not row:
        raise HTTPException(409, '文献尚未发布，请先在文献预处理页核对候选版本')
    original = units.file_record(pid, fid)
    if not material_policy.source_context(original)['allowed_for_intent']:
        raise HTTPException(409, '该文献已被替换或未发布')
    if not units.parse_current(row, original):
        raise HTTPException(409, '已发布版本的原始输入已变化，请创建候选复核；旧版仍可在历史中回查')
    return row


def candidate(pid, identity, expected_revision=None):
    require_enabled(pid)
    row = db.one('SELECT * FROM literature_parse_reviews WHERE parse_id=? AND project_id=?', (identity, pid))
    if not row or row['state'] != 'candidate':
        raise HTTPException(409, '请创建待复核候选版本，已发布版本保留原样')
    if expected_revision is None or type(expected_revision) is not int or row['revision'] != expected_revision:
        raise HTTPException(409, '候选或复核状态已变化，请重新读取')
    units.file_record(pid, row['file_id'])
    return row


def create_candidate(pid, fid, body=None):
    require_enabled(pid)
    body = body or {}
    original = units.file_record(pid, fid)
    if original['status'] != 'ready':
        raise HTTPException(409, '请先完成原件导入与基础解析')
    if not body.get('reparse'):
        pending=db.one("""SELECT r.* FROM literature_parse_reviews r LEFT JOIN knowledge_heads h ON h.file_id=r.file_id
            WHERE r.project_id=? AND r.file_id=? AND r.state='candidate' AND r.base_parse_id IS h.parse_id
            AND r.reference_revision=? ORDER BY r.created_at DESC, r.rowid DESC LIMIT 1""",(pid,fid,reference_stamp(pid,fid)))
        if pending and pending['base_input_hash']==units.input_stamp(original):
            return detail(pid,pending['parse_id'])
    parsed = units.build(pid, fid, activate=False)
    parse_id = parsed.get('id') or parsed.get('parse_id')
    if not parse_id:
        raise HTTPException(500, '解析服务未返回解析版本编号')
    return _register_built(pid, fid, body, parse_id)


@db.atomic
def _register_built(pid, fid, body, parse_id):
    original=units.file_record(pid,fid)
    row = register_candidate(pid, parse_id)
    head = db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?',(fid,))
    if row['state'] != 'candidate' or row['reference_revision'] != reference_stamp(pid,fid) or row['base_parse_id'] != (head or {}).get('parse_id'):
        if head and not body.get('reparse'):
            current=db.one('SELECT * FROM knowledge_parses WHERE id=?',(head['parse_id'],))
            if units.parse_current(current,original):parse_id=current['id']
        return clone(pid, parse_id, {'reason': body.get('reason', '建立复核候选'), 'reviewer': body.get('reviewer', '当前用户')})
    return detail(pid, parse_id)


def identity_note(body):
    reason, reviewer = body.get('reason', ''), body.get('reviewer', '')
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 3000 or not isinstance(reviewer, str) or not 1 <= len(reviewer.strip()) <= 100:
        raise HTTPException(422, '请填写复核人和修改原因')
    return reason.strip(), reviewer.strip()


@db.atomic
def clone(pid, identity, body):
    require_enabled(pid)
    reason, reviewer = identity_note(body)
    view = projection.snapshot(pid, identity)
    units.file_record(pid,view['original']['id'])
    parse, original = view['parse'], view['original']
    with units.cache_inputs(fresh=True):
        if not units.parse_current(parse, original):
            raise HTTPException(409, '该版本输入已变化，请从当前原件重新建立候选')
    new_id = db.uid()
    db.execute('INSERT INTO knowledge_parses(id,project_id,file_id,file_hash,input_hash,engine,strategy,state,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (new_id, pid, original['id'], parse['file_hash'], parse['input_hash'], 'manual:literature-v1:' + new_id, parse['strategy'], 'ready', db.now()))
    from .parsers import tokens
    mapping = {}
    for unit in view['units']:
        uid = db.uid()
        mapping[unit['id']] = uid
        loc = deepcopy(unit['locator'])
        loc['previous_unit_id'] = unit['id']
        db.execute('INSERT INTO knowledge_units(id,parse_id,ordinal,kind,text,content_hash,locator,heading_path,origin,issues,review_state,parent_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (uid, new_id, unit['ordinal'], unit['kind'], unit['text'], unit['content_hash'], db.dumps(loc), db.dumps(unit['heading_path']), unit['origin'], db.dumps(unit['issues']), unit['review_state'], unit['id']))
        db.execute('INSERT INTO knowledge_unit_fts VALUES(?,?)', (uid, tokens(unit['text'])))
        units.index_chunks(uid, unit['text'])
        db.execute("""INSERT INTO knowledge_disputes(id,unit_id,kind,note,state,created_at)
            SELECT lower(hex(randomblob(16))),?,kind,note,state,created_at FROM knowledge_disputes
            WHERE unit_id=? AND state='open'""",(uid,unit['id']))
    register_candidate(pid, new_id)
    review = db.one('SELECT * FROM literature_parse_reviews WHERE parse_id=?', (new_id,))
    data = db.loads(review['data_json'], {})
    data.update(pages=view['pages'], machine_quality=view['machine_quality'], parent_parse_id=identity,
                corrections=[*view['review_data'].get('corrections',[]),{'reason': reason, 'reviewer': reviewer, 'created_at': db.now()}], unit_mapping=mapping)
    db.execute('UPDATE literature_parse_reviews SET data_json=? WHERE parse_id=?', (db.dumps(data), new_id))
    return detail(pid, new_id)


@db.atomic
def correct(pid, identity, body):
    review = candidate(pid, identity, body.get('expected_revision'))
    reason, reviewer = identity_note(body)
    result = clone(pid, identity, body)
    new_id = result['parse']['id']
    data = db.loads(db.one('SELECT data_json FROM literature_parse_reviews WHERE parse_id=?', (new_id,))['data_json'], {})
    source_id = body.get('unit_id')
    target_id = data['unit_mapping'].get(source_id)
    if not source_id and 'order' not in body and 'exclude_page' not in body:
        raise HTTPException(422,'请选择需要修改的单元或页面')
    if source_id and not target_id:
        raise HTTPException(404, '待修改单元不属于该版本')
    if target_id:
        old = db.one('SELECT * FROM knowledge_units WHERE id=?', (target_id,))
        if body.get('expected_hash') != old['content_hash']:
            raise HTTPException(409, '原文内容已变化，请重新读取')
        text = body.get('text', old['text'])
        if not isinstance(text, str) or not text.strip() or len(text) > 1000000:
            raise HTTPException(422, '转录文字格式无效或过长')
        state = body.get('review_state', 'pending')
        if state not in ('pending', 'reviewed', 'excluded'):
            raise HTTPException(422, '核对状态无效')
        if state == 'reviewed' and body.get('compared_original') is not True:
            raise HTTPException(422, '确认前须对照原件')
        issues = db.loads(old['issues'], [])
        resolved = body.get('resolved_issues', [])
        if not isinstance(resolved, list) or any(not isinstance(x, str) for x in resolved) or set(resolved) - set(issues):
            raise HTTPException(422, '待解决的问题不属于该单元')
        if resolved and body.get('compared_original') is not True:
            raise HTTPException(422, '解决解析缺口前须对照原件')
        issues = [i for i in issues if i not in resolved]
        if body.get('missing'):
            if body['missing'] not in ('missing_figure','missing_table','missing_formula','missing_asset'):
                raise HTTPException(422,'缺失类型无效')
            issues.append(body['missing'])
        if state=='reviewed' and (issues or db.one("SELECT id FROM knowledge_disputes WHERE unit_id=? AND state='open'",(source_id,))):
            raise HTTPException(422,'请对照原件逐项处理质量提示和争议')
        loc = db.loads(old['locator'], {})
        if 'printed_page_label' in body:
            value = body['printed_page_label']
            if value is not None and (not isinstance(value, str) or len(value) > 50):
                raise HTTPException(422, '印刷页码格式无效')
            loc.update(printed_page=value, printed_page_source={'reviewer': reviewer, 'reason': reason})
        db.execute('UPDATE knowledge_units SET text=?,content_hash=?,review_state=?,issues=?,locator=?,origin=? WHERE id=?',
            (text, units.digest(text), state, db.dumps(issues), db.dumps(loc), 'manual_correction' if text != old['text'] else old['origin'], target_id))
        from .parsers import tokens
        db.execute('DELETE FROM knowledge_unit_fts WHERE unit_id=?', (target_id,))
        db.execute('INSERT INTO knowledge_unit_fts VALUES(?,?)', (target_id, tokens(text)))
        db.execute('DELETE FROM knowledge_unit_chunks WHERE unit_id=?', (target_id,))
        units.index_chunks(target_id, text)
        db.execute('INSERT INTO knowledge_reviews VALUES(?,?,?,?,?,?,?)', (db.uid(), target_id, 'corrected', reason, reviewer, units.digest(text), db.now()))
    if 'order' in body:
        order = body['order']
        if not isinstance(order, list) or any(not isinstance(x,str) for x in order) or len(order) != len(data['unit_mapping']) or set(order) != set(data['unit_mapping']):
            raise HTTPException(422, '阅读顺序必须包含该版的全部单元且不重复')
        db.execute('UPDATE knowledge_units SET ordinal=-ordinal WHERE parse_id=?', (new_id,))
        for ordinal, uid in enumerate(order, 1):
            db.execute('UPDATE knowledge_units SET ordinal=? WHERE id=?', (ordinal, data['unit_mapping'][uid]))
    if 'exclude_page' in body:
        page = body['exclude_page']
        if type(page) is not int or page not in {p['page_number'] for p in data['pages']}:
            raise HTTPException(422, '排除页不属于该版本')
        for p in data['pages']:
            if p['page_number'] == page:
                p.update(review_state='not_applicable', review_note=reason)
        db.execute("UPDATE knowledge_units SET review_state='excluded' WHERE parse_id=? AND json_extract(locator,'$.page')=?", (new_id, page))
    data['corrections'][-1].update({'unit_id': source_id, 'target_id': target_id, 'exclude_page':body.get('exclude_page'), 'reordered':'order' in body, 'resolved_issues': body.get('resolved_issues', []), 'reason': reason, 'reviewer': reviewer, 'created_at': db.now()})
    db.execute('UPDATE literature_parse_reviews SET data_json=? WHERE parse_id=?', (db.dumps(data), new_id))
    # A correction replaces its candidate parent, never the published head.
    db.execute("UPDATE literature_parse_reviews SET state='superseded',revision=revision+1,updated_at=? WHERE parse_id=?", (db.now(), identity))
    return {**detail(pid, new_id), 'unit_id':target_id}


def detail(pid, identity):
    view = projection.snapshot(pid, identity)
    result = projection.build(view)
    return {'runs':db.rows('SELECT id,page_number,state,error,updated_at FROM literature_page_runs WHERE parse_id=? ORDER BY updated_at DESC',(identity,)), 'parse': view['parse'], 'review': {k:v for k,v in view['review'].items() if k!='data_json'} if view['review'] else None, 'changes':view['review_data'].get('corrections',[]), 'current_parse_id': view['current_parse_id'],
            'snapshot_hash': result['snapshot_hash'], 'quality': result['quality'], 'metadata': result['metadata'],
            'source_hash': view['parse']['file_hash'], 'reference_revision': reference_stamp(pid, view['original']['id'])}


def catalogue(pid):
    security.require_project(pid)
    library = db.one('SELECT * FROM literature_libraries WHERE project_id=?', (pid,))
    files = db.rows('SELECT f.* FROM files f WHERE f.project_id=? AND f.active=1 AND ' + material_policy.research_sql(inventory=True) + ' ORDER BY f.name,f.id', (pid,))
    entries = []
    for original in files:
        versions = db.rows('SELECT p.*,r.state AS publication_state,r.revision AS review_revision FROM knowledge_parses p LEFT JOIN literature_parse_reviews r ON r.parse_id=p.id WHERE p.file_id=? ORDER BY p.created_at DESC,p.id DESC', (original['id'],))
        head = db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?', (original['id'],))
        books = books_for(pid,original['id'])
        entries.append({'historical':not books and bool(db.one("SELECT id FROM literature_file_versions WHERE file_id=? AND state='historical'",(original['id'],))), 'file': original, 'versions': versions, 'current_parse_id': head['parse_id'] if head else None,
                        'references': [{**b, 'metadata': db.loads(b['metadata'], {})} for b in books],
                        'legacy_unreviewed': bool(head and not db.one("SELECT parse_id FROM literature_parse_reviews WHERE parse_id=? AND state='published' AND json_extract(data_json,'$.legacy_unreviewed')=0", (head['parse_id'],)))})
    return {'enabled': bool(library and library['enabled']), 'paused': bool(library and library['paused']), 'documents': entries,
            'external_requests': False, 'total': len(entries)}


def impact(pid, identity):
    view = projection.snapshot(pid, identity)
    fid = view['original']['id']
    rows = db.rows('SELECT DISTINCT ci.id,ci.revision_id,ci.reference_id,ci.source_ids,ci.reference_snapshot,ci.support,s.id AS current_section_id,s.title AS section_title,ck.unit_id,ck.unit_hash,u.parse_id,u.content_hash,u.locator FROM citations ci JOIN bibliography b ON b.id=ci.reference_id LEFT JOIN sections s ON s.current_revision_id=ci.revision_id LEFT JOIN citation_knowledge_links ck ON ck.citation_id=ci.id LEFT JOIN knowledge_units u ON u.id=ck.unit_id WHERE b.project_id=? AND (b.file_id=? OR EXISTS(SELECT 1 FROM literature_file_versions current_lv WHERE current_lv.reference_id=b.id AND current_lv.file_id=?) OR ci.reference_id IN (SELECT reference_id FROM literature_file_versions WHERE file_id=?) OR EXISTS(SELECT 1 FROM json_each(ci.source_ids) js JOIN sources so ON so.id=js.value WHERE so.file_id=?) OR ck.unit_id IN (SELECT u.id FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id WHERE p.file_id=?)) ORDER BY ci.id', (pid, fid, fid, fid, fid, fid))

    matches = {}
    for unit in view['units']:
        if unit['review_state']=='excluded':continue
        matches.setdefault(unit['content_hash'], []).append(unit['id'])
    for row in rows:
        row['locator'] = db.loads(row['locator'], {})
        row['candidate_units'] = matches.get(row.get('unit_hash'), [])
        row['mapping_status'] = 'same_content_needs_scope_check' if row['candidate_units'] else 'manual_review_required'
        row['history_available'] = bool(row['unit_id'] or db.loads(row['source_ids'], []))
    report={'parse_id': identity, 'file_id': fid, 'citations': rows, 'current_citations': len({r['id'] for r in rows if r['current_section_id']}),
            'historical_citations': len({r['id'] for r in rows if not r['current_section_id']}),
            'summary': bool(db.one('SELECT file_id FROM material_summaries WHERE file_id=?', (fid,))),
            'cards': bool(db.setting('literature_evidence:' + fid, {})), 'automatic_relink': False}

    return {**report,'impact_hash':projection.digest(report)}


@db.atomic
def deactivate(pid,identity,body):
    from .resource_mutations import patch_file
    require_enabled(pid)
    reason,reviewer=identity_note(body)
    report=impact(pid,identity)
    fid=report['file_id']
    head=db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?',(fid,))
    if not head or head['parse_id']!=identity or report['impact_hash']!=body.get('impact_hash'):
        raise HTTPException(409,'当前版本或引用范围有变化，请重新核对')
    if body.get('confirmed') is not True:raise HTTPException(422,'请先确认停用影响')
    from .resource_mutations import managed_deactivation
    with managed_deactivation(fid):
        patch_file(fid,{'active':False})
    db.audit(pid,'literature_deactivated',{'file_id':fid,'reviewer':reviewer,'reason':reason,'impact_hash':report['impact_hash']})
    return {'file_id':fid,'active':False,'retained_history':True}


def publish(pid, identity, body):
    candidate(pid,identity,body.get('expected_revision'))
    with units.cache_inputs(fresh=True):
        if units.input_stamp(units.file_record(pid,db.one('SELECT file_id FROM literature_parse_reviews WHERE parse_id=?',(identity,))['file_id'])) != db.one('SELECT base_input_hash FROM literature_parse_reviews WHERE parse_id=?',(identity,))['base_input_hash']:
            raise HTTPException(409,'候选原文指纹发生变化')
    view = projection.snapshot(pid, identity)
    result = projection.build(view)
    if body.get('snapshot_hash') != result['snapshot_hash']:
        raise HTTPException(409, '阅读版或核对状态已变化，请重新打开')
    if any(b['asset'] for b in result['blocks']):
        for b in result['blocks']:
            if b['asset']:
                try: projection.asset(view,b['unit_id'])
                except Exception as exc:raise HTTPException(422, '关键图表资产无法读取，请核对原件') from exc
    if not any(u['review_state']!='excluded' for u in view['units']):raise HTTPException(422,'不能发布无可用正文的文献')
    if not result['quality']['can_publish']:
        raise HTTPException(422, {'message': '存在未解决的缺页、定位或关键内容缺失', 'errors': result['quality']['errors']})
    if result['quality']['warnings'] and body.get('acknowledged_warnings') is not True:
        raise HTTPException(422, '请确认质量提示；发布不代表每个论断已获证据支持')
    if body.get('impact_reviewed') is not True:
        raise HTTPException(422, '请先查看引用和章节影响范围')
    prepared_token=_publish_prepared.set({'view':view,'result':result})
    try:return _commit_publication(pid, identity, body)
    finally:_publish_prepared.reset(prepared_token)


@db.atomic
def _commit_publication(pid, identity, body):
    from . import knowledge_lineage as lineage
    prepared=_publish_prepared.get()
    if not prepared:raise HTTPException(409,'发布检查未完成，请重新打开候选')
    view,result=prepared['view'],prepared['result']
    library = require_enabled(pid)
    if library['paused']:
        raise HTTPException(409, '项目已暂停新发布，原版仍可阅读')
    review = candidate(pid, identity, body.get('expected_revision'))
    reason, reviewer = identity_note(body)
    original = units.file_record(pid, review['file_id'])
    head = db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?', (original['id'],))
    current = head['parse_id'] if head else None
    if 'expected_head_id' not in body or current != body['expected_head_id'] or current != review['base_parse_id']:
        raise HTTPException(409, '正式版本已变化，请重新比较后建立候选')
    if body.get('reference_revision') != reference_stamp(pid, original['id']) or review['reference_revision'] != reference_stamp(pid, original['id']):
        raise HTTPException(409, '书目已修改，请基于最新书目建立候选')
    with units.cache_inputs(fresh=True):
        if units.input_stamp(original) != review['base_input_hash']:
            raise HTTPException(409, '原文或观察已变化，请重新解析')
    if body.get('impact_hash') and impact(pid,identity)['impact_hash']!=body['impact_hash']:
        raise HTTPException(409,'引用影响已变化，请重新查看')
    if review['base_input_hash']!=db.one('SELECT input_hash FROM knowledge_parses WHERE id=?',(identity,))['input_hash']:
        raise HTTPException(409,'候选输入指纹已变化')
    if projection.access_stamp(projection.snapshot(pid,identity))!=result['manifest']['access_stamp']:
        raise HTTPException(409,'原件权限已变化')
    with publication():
        activated = units.activate_parse(pid, identity)
    if current:
        db.execute("""UPDATE citations SET support='unknown' WHERE reference_id IN
            (SELECT id FROM bibliography WHERE project_id=? AND file_id=?)
            AND NOT EXISTS(SELECT 1 FROM citation_knowledge_links ck WHERE ck.citation_id=citations.id)""",(pid,original['id']))
        db.execute("UPDATE literature_parse_reviews SET state='superseded',updated_at=? WHERE parse_id=?", (db.now(), current))
    _publish_prepared.set(None)
    data = db.loads(review['data_json'], {})
    data.update(publication={'reason': reason, 'reviewer': reviewer, 'created_at': db.now(), 'snapshot_hash': result['snapshot_hash']}, legacy_unreviewed=False)
    db.execute("UPDATE literature_parse_reviews SET state='published',revision=revision+1,data_json=?,updated_at=? WHERE parse_id=?", (db.dumps(data), db.now(), identity))
    # A staged replacement becomes the current original only in this transaction.
    for binding in db.rows("SELECT * FROM literature_file_versions WHERE project_id=? AND file_id=? AND state='candidate'", (pid, original['id'])):
        from . import reference_service
        book = reference_service.get(pid, binding['reference_id'])
        if book['file_id']!=binding['previous_file_id']:raise HTTPException(409,'原书目已切换过版本，请重新核对')
        from .knowledge_lineage import changed
        changed(pid,'file',book['file_id'],'文献原件已更新，旧引用须复核')
        db.execute("UPDATE citations SET support='unknown' WHERE reference_id=?",(book['id'],))
        db.execute("UPDATE literature_file_versions SET state='historical' WHERE reference_id=? AND state='current'", (book['id'],))
        reference_service.save(pid, book['metadata'], original['id'], book['id'], 'unverified', book['revision'])
        db.execute("UPDATE literature_file_versions SET state='current' WHERE id=?", (binding['id'],))
    # Preserve unchanged local embeddings across new immutable IDs.
    db.execute('''INSERT OR IGNORE INTO knowledge_unit_vectors
        SELECT u.id,c.id,v.model,c.text_hash,v.dimension,v.vector FROM knowledge_units u
        JOIN knowledge_unit_chunks c ON c.unit_id=u.id JOIN knowledge_unit_chunks oc ON oc.unit_id=u.parent_id
        AND oc.char_start=c.char_start AND oc.text_hash=c.text_hash JOIN knowledge_unit_vectors v ON v.chunk_id=oc.id AND v.text_hash=oc.text_hash
        WHERE u.parse_id=?''',(identity,))
    db.audit(pid, 'literature_published', {'parse_id': identity, 'reviewer': reviewer, 'reason': reason})
    lineage_id='literature-publication:'+identity
    lineage.add_dependencies(pid,'artifact',lineage_id,projection.digest(result['manifest']),[lineage.ref(pid,'file',original['id'])])
    return {**activated, 'published': True, 'semantic_support': 'claim_specific_check_required'}
