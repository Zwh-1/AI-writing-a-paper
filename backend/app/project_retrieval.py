"""One snapshot-bound retrieval backend for UI, tools and chapter preparation."""
import re
import math
import base64
import json
import time
from collections import defaultdict
from pathlib import PurePosixPath

from . import db, security
from .writing_agent.common import digest, owned, fail

VERSION = 'project.retrieval.v2.3'
CONTENT_VERSION = 'project.retrieval.v2'
STOP = {'the', 'and', 'for', 'with', 'from', 'this', 'that', 'chapter', 'section',
        '本章', '本节', '章节', '论文', '相关', '研究', '内容', '进行', '说明', '分析', '项目'}
DEFAULTS={'max_read_rounds':3,'max_read_bytes':48000,'max_observations':24,
          'max_followup_bytes':72000,'graph_expansion':True,'expand_common_terms':True,'mode':'v2'}
COMMON_CODE_TERMS={
    '创建':'create register','删除':'delete remove','更新':'update','查询':'query get',
    '列表':'list','提交':'submit commit','回滚':'rollback transaction','事务':'transaction',
    '权限':'permission access authorization','角色':'role','授权':'authorize authorization grant',
    '撤销':'revoke revocation','撤回':'revoke','审批':'approve approval review','审核':'review',
    '验证':'verify validation','校验':'validate verify','核验':'verify verification',
    '签名':'signature sign','登录':'login authentication','随机数':'nonce random',
    '防重放':'replay nonce','一次性':'single use','过期':'expire expires expiry',
    '清理':'cleanup prune','持久化':'persistent storage','存储':'store storage',
    '数据库':'database db','连接池':'connection pool',
    '唯一':'unique uniqueness','并发':'concurrent atomic','环境变量':'environment env',
    '配置':'configuration config','哈希':'hash','状态':'state status','申请':'application request',
    '锁定':'lock locked','转移':'transfer','铸造':'mint',
    '升级':'upgrade','材料':'material','回执':'receipt','身份':'identity authority',
    '审核者':'reviewer','允许':'allowed allow','要求':'required require','用户':'user','记录':'record',
    '有效期':'expires expiry','使用者':'user','消费':'consume','入口':'entry bootstrap','加载':'load',
    '禁止':'forbidden disallow','约束':'constraint guard','授权键':'authorization key',
}


def config(pid):
    value=db.setting('project_retrieval:'+pid,{})
    return {**DEFAULTS,**(value if isinstance(value,dict) else {})}


def aliases(pid):
    value=dict(COMMON_CODE_TERMS) if config(pid)['expand_common_terms'] else {}
    value.update({row['zh']:row['en'] for row in db.rows('SELECT zh,en FROM terms WHERE project_id=?',(pid,))})
    saved=db.setting('project_retrieval_aliases:'+pid,{})
    if isinstance(saved,dict):value.update(saved)
    return value


def tokens(text, *, query=False):
    value = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', str(text))
    value = re.sub(r'([A-Z])([A-Z][a-z])', r'\1 \2', value).casefold()
    result = [word.casefold() for word in re.findall(r'[A-Za-z][A-Za-z0-9_]*',str(text)) if re.search(r'[A-Z_]',word)]
    for word in re.findall(r'[a-z0-9]+|[\u3400-\u9fff]+', value):
        if re.fullmatch(r'[\u3400-\u9fff]+', word):
            if len(word) <= 32:
                result.append(word)
            result.extend(word[i:i + 2] for i in range(len(word) - 1))
        else:
            result.append(word)
    if query:
        return list(dict.fromkeys(word for word in result if word not in STOP))
    return result


def expression(words):
    return ' OR '.join('"' + word.replace('"', '""') + '"' for word in words) or None


def plan(query, *, aliases=None):
    words = tokens(query, query=True)
    expansions = []
    expanded_path_terms = []
    for term, value in (aliases or {}).items():
        if term.casefold() in query.casefold():
            translated = tokens(' '.join(value) if isinstance(value, list) else value, query=True)
            expansions.extend(translated)
            path_terms = list(dict.fromkeys(word for word in translated if re.fullmatch(r'[a-z][a-z0-9]*',word)))
            if 2 <= len(path_terms) <= 12 and path_terms not in expanded_path_terms:
                expanded_path_terms.append(path_terms)
    all_words = list(dict.fromkeys([*words, *expansions]))
    # Keep both ends and disclose overflow. A late business term cannot be
    # displaced by the first sixteen title/instruction words.
    selected = all_words if len(all_words) <= 256 else all_words[:128] + all_words[-128:]
    omitted = [word for word in all_words if word not in set(selected)]
    return {'schema': 'project.query.plan.v1', 'original_query': query,
            'terms': selected, 'expanded_terms': expansions, 'omitted_terms': omitted,
            'expanded_path_terms': expanded_path_terms[:32],
            'subqueries': [selected[i:i + 32] for i in range(0, len(selected), 32)],
            'strategy_version': VERSION,
            'gaps': [{'code': 'QUERY_TERM_LIMIT', 'reason': '查询词超过256项，已保留首尾实体词；其余词需拆为独立问题',
                      'terms': omitted}] if omitted else []}


def index_snapshot(pid,snapshot_id):
    from .project_search_index import build
    return build(pid,snapshot_id)


def ensure(pid, snapshot_id):
    snapshot=owned('snapshot',snapshot_id,pid)
    from . import project_map
    from .project_search_index import fingerprint
    from fastapi import HTTPException
    try:
        mapping=db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?',(snapshot_id,))
        if config(pid)['mode']!='legacy' and (not mapping or mapping['status']!='ready' or mapping['map_version']!=project_map.VERSION):
            if db.transaction_active():
                raise HTTPException(409,{'code':'INDEX_NOT_READY','snapshot_id':snapshot_id,
                    'message':'请先建立项目索引；原准备阶段与原文已保留。'})
            project_map.ensure_snapshot(pid,snapshot_id)
            mapping=db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?',(snapshot_id,))
        state=db.one('SELECT * FROM project_retrieval_indexes WHERE snapshot_id=?',(snapshot_id,))
        if state and mapping and state['status']=='ready' and state['index_version']==VERSION and state['fingerprint']==fingerprint(mapping,CONTENT_VERSION):
            return {**state,'reused':True}
        return index_snapshot(pid,snapshot_id)
    except HTTPException as error:
        if isinstance(error.detail,dict) and error.detail.get('code')=='SOURCE_HASH_MISMATCH':
            db.execute("UPDATE project_retrieval_indexes SET status='failed',diagnostics_json=?,updated_at=? WHERE snapshot_id=?",
                (db.dumps({'code':'SOURCE_HASH_MISMATCH','next_action':'核对冻结原文对象的完整性后继续，兼容模式不绕过完整性检查'}),db.now(),snapshot_id))
        raise
    except Exception as error:
        try:
            db.execute('INSERT INTO project_retrieval_indexes VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(snapshot_id) DO UPDATE SET '
                "status='failed',diagnostics_json=excluded.diagnostics_json,updated_at=excluded.updated_at",
                (snapshot_id,pid,VERSION,'failed',snapshot['manifest_hash'],0,0,0,
                 db.dumps({'error_type':type(error).__name__,'next_action':'重试建立索引，或切回兼容检索；原始快照继续保留'}),db.now()))
        except Exception:pass
        raise HTTPException(409,{'code':'INDEX_NOT_READY','snapshot_id':snapshot_id,
            'message':'增强检索索引未能就绪，原始快照与已建立内容继续保留。',
            'next_action':'重试建立索引，或在项目检索预检中切回兼容检索','error_type':type(error).__name__}) from error


def _category_sql(categories, alias='f'):
    values = list(dict.fromkeys(categories or []))
    if not values:
        return '', []
    return ' AND (' + ' OR '.join("(','||" + alias + ".category||',') LIKE ?" for _ in values) + ')', ['%,' + value + ',%' for value in values]


def validate_query(query):
    if not isinstance(query,str) or not query.strip() or len(query)>10000:
        fail('INVALID_QUERY','请输入非空且不超过10000字的检索问题')


@db.read_session()
def matching_files(pid, snapshot_id, query, *, categories=None, limit=100, graph=True):
    validate_query(query)
    ensure(pid, snapshot_id)
    limit = max(1, min(int(limit), 1000))
    query_plan = plan(query, aliases=aliases(pid))
    words = query_plan['terms']
    if not words:
        return []
    category_sql, category_args = _category_sql(categories)
    pools = defaultdict(list)
    pool_seen=defaultdict(set)
    spans = defaultdict(list)
    file_categories={};exact_quality={}
    pool_limit = min(2000, max(320, limit * 4))
    exact_path=db.rows('SELECT f.relative_path,f.category FROM project_map_files f WHERE f.snapshot_id=? AND lower(f.relative_path)=?'+category_sql,
        [snapshot_id,query.strip().replace('\\','/').casefold(),*category_args])
    pools['exact_path']=[row['relative_path'] for row in exact_path]
    file_categories.update({row['relative_path']:row['category'] for row in exact_path})
    symbols=[word.casefold() for word in re.findall(r'[A-Za-z_][A-Za-z0-9_]{2,}',query) if word.casefold() not in STOP]
    if symbols:
        unique=list(dict.fromkeys(symbols))[:256];marks=','.join('?' for _ in unique)
        exact=db.rows('SELECT f.relative_path,f.category,COUNT(DISTINCT lower(u.symbol)) AS matched_names,'
            "MAX(CASE WHEN u.kind IN ('function','class','contract','table') THEN 1.0 ELSE 0.35 END) AS definition_quality "
            'FROM code_units u JOIN project_map_files f '
            'ON f.snapshot_id=u.snapshot_id AND f.relative_path=u.relative_path '
            'WHERE u.snapshot_id=? AND lower(u.symbol) IN ('+marks+')'+category_sql+
            ' GROUP BY f.relative_path,f.category ORDER BY matched_names*definition_quality DESC,f.relative_path LIMIT ?',
            [snapshot_id,*unique,*category_args,pool_limit])
        pools['exact_symbol']=[row['relative_path'] for row in exact]
        file_categories.update({row['relative_path']:row['category'] for row in exact})
        exact_quality={row['relative_path']:row['matched_names']*row['definition_quality'] for row in exact}
        # A module name is meaningful even when the file only re-exports its
        # implementation. Require every literal path term, rather than letting
        # a generic body hit suppress a precise module-path combination.
        path_terms=unique[:64]
        if path_terms:
            matches=db.rows('SELECT f.relative_path,f.category FROM project_map_files f WHERE f.snapshot_id=?'+category_sql+
                ''.join(' AND instr(lower(f.relative_path),?)>0' for _ in path_terms)+' ORDER BY f.relative_path LIMIT ?',
                [snapshot_id,*category_args,*path_terms,pool_limit])
            if not matches and len(unique)>2:
                anchors=unique if len(unique)<=64 else [*unique[:32],*unique[-32:]]
                pairs=list(zip(anchors,anchors[1:]))
                matches=db.rows('SELECT f.relative_path,f.category FROM project_map_files f WHERE f.snapshot_id=?'+category_sql+
                    ' AND ('+' OR '.join('(instr(lower(f.relative_path),?)>0 AND instr(lower(f.relative_path),?)>0)' for _ in pairs)+') '
                    'ORDER BY f.relative_path LIMIT ?',
                    [snapshot_id,*category_args,*[word for pair in pairs for word in pair],pool_limit])
            pools['path_coverage']=[row['relative_path'] for row in matches]
            file_categories.update({row['relative_path']:row['category'] for row in matches})
    # A project's glossary may name an implementation through a translated
    # phrase. Keep each phrase together for path matching; flattening all
    # aliases into a broad OR query loses the business concept's specificity.
    translated_paths=query_plan['expanded_path_terms']
    if translated_paths:
        clauses=['('+' AND '.join('instr(lower(f.relative_path),?)>0' for _ in group)+')' for group in translated_paths]
        matches=db.rows('SELECT f.relative_path,f.category FROM project_map_files f WHERE f.snapshot_id=?'+category_sql+
            ' AND ('+' OR '.join(clauses)+') ORDER BY f.relative_path LIMIT ?',
            [snapshot_id,*category_args,*[word for group in translated_paths for word in group],pool_limit])
        pools['translated_path_coverage']=[row['relative_path'] for row in matches]
        file_categories.update({row['relative_path']:row['category'] for row in matches})
    for subset in query_plan['subqueries']:
        expr = expression(subset)
        body = db.rows('SELECT f.relative_path,f.category,u.line_start,u.line_end,u.char_start,u.char_end,u.complete_lines,'
            'bm25(project_search_fts) AS score FROM project_search_fts '
            'JOIN project_search_units u ON u.id=project_search_fts.rowid '
            'JOIN project_search_files f ON f.content_id=u.content_id '
            'WHERE f.snapshot_id=? AND project_search_fts MATCH ?' + category_sql +
            ' ORDER BY score,f.relative_path,u.char_start LIMIT ?', [snapshot_id, expr, *category_args, pool_limit])
        metadata = db.rows('SELECT f.relative_path,f.category,bm25(project_search_paths_fts) AS score '
            'FROM project_search_paths_fts JOIN project_search_files f ON f.id=project_search_paths_fts.rowid '
            'WHERE f.snapshot_id=? AND project_search_paths_fts MATCH ?' + category_sql +
            ' ORDER BY score,f.relative_path LIMIT ?', [snapshot_id, expr, *category_args, pool_limit])
        for channel, rows in (('original_text', body), ('path_and_symbol', metadata)):
            for row in rows:
                path = row['relative_path']
                file_categories[path]=row['category']
                if path not in pool_seen[channel]:
                    pools[channel].append(path)
                    pool_seen[channel].add(path)
                if channel == 'original_text':
                    entry = {key: row[key] for key in ('line_start', 'line_end', 'char_start', 'char_end', 'complete_lines')}
                    entry['score'] = row['score']
                    if entry not in spans[path]:
                        spans[path].append(entry)
    ranks = defaultdict(dict)
    for channel, paths in pools.items():
        for index, path in enumerate(paths, 1):
            ranks[path][channel] = index
    peak_exact=max(exact_quality.values(),default=1) or 1
    peak_body=max((-min((span['score'] for span in rows),default=0) for rows in spans.values()),default=1) or 1
    weights={'static_import_navigation':0.2,'exact_symbol':0,'exact_path':5,'path_coverage':4,'translated_path_coverage':4}
    def relevance(path):
        channels=ranks[path]
        rrf=sum(weights.get(channel,1)/(60+rank) for channel,rank in channels.items())
        body=-min((span['score'] for span in spans[path]),default=0)/peak_body
        metadata=1/math.sqrt(channels['path_and_symbol']) if 'path_and_symbol' in channels else 0
        definition=exact_quality.get(path,0)/peak_exact
        translated=1.0 if 'translated_path_coverage' in channels else 0.0
        suffix=PurePosixPath(path).suffix.lower()
        # This is a code-investigation endpoint. Documents and tests remain
        # discoverable navigation, while an exact path always honors the user.
        document_path=bool(re.search(r'(?:^|/)(?:docs?|documentation|mockups?)/',path,re.I))
        priority=1 if 'exact_path' in channels else .45 if document_path or suffix in {'.md','.txt','.rst'} else .7 if 'tests' in file_categories.get(path,'').split(',') else .7 if suffix in {'.json','.yml','.yaml','.toml'} else 1
        score=(rrf+.03*max(body,metadata)+.015*(body+metadata)+.055*definition)*priority
        return score,{'rrf':rrf,'body_strength':body,'metadata_strength':metadata,
            'exact_definition_strength':definition,'translated_path_strength':translated,'source_priority':priority}
    # Graph expansion is bounded and remains explicitly a navigation hint.
    if graph and config(pid)['graph_expansion'] and ranks:
        seeds = sorted(ranks,key=lambda path:(-relevance(path)[0],path))[:8]
        marks = ','.join('?' for _ in seeds)
        relations = db.rows('SELECT DISTINCT target.relative_path FROM code_edges e '
            'JOIN code_units source ON source.id=e.from_unit_id JOIN code_units target ON target.id=e.to_unit_id '
            "WHERE e.snapshot_id=? AND e.relation='imports' AND source.relative_path IN (" + marks + ') '
            'ORDER BY target.relative_path LIMIT 80', [snapshot_id, *seeds])
        for index, edge in enumerate(relations, 1):
            path = edge['relative_path']
            row = db.one('SELECT category FROM project_search_files WHERE snapshot_id=? AND relative_path=?', (snapshot_id, path))
            if row and (not categories or set(categories) & set(row['category'].split(','))):
                ranks[path]['static_import_navigation'] = index
                file_categories[path]=row['category']
    ordered=sorted(ranks,key=lambda path:(-relevance(path)[0],path))[:limit]
    result = []
    for path in ordered:
        row = db.one('SELECT * FROM project_map_files WHERE snapshot_id=? AND relative_path=?', (snapshot_id, path))
        if not row:
            continue
        score,components=relevance(path)
        if path in exact_quality:
            definitions=db.rows("SELECT line_start,line_end FROM code_units WHERE snapshot_id=? AND relative_path=? "
                "AND lower(symbol) IN ("+','.join('?' for _ in unique)+") "
                "AND kind IN ('function','class','contract','table','variable') ORDER BY "
                "CASE WHEN kind='function' THEN 0 WHEN kind='variable' THEN 1 ELSE 2 END,line_start LIMIT 3",
                [snapshot_id,path,*unique])
            from .writing_agent import repository
            for definition_rank,definition in enumerate(definitions):
                parts=repository.read_chunks(pid,snapshot_id,path,definition['line_start'],min(definition['line_end'],definition['line_start']+109))
                if parts:
                    span={key:parts[0][key] for key in ('line_start','line_end','char_start','char_end','complete_lines')}
                    spans[path].append({**span,'exact_definition':True,'definition_rank':definition_rank,'score':0})
        result.append({**row,'retrieval_score':score,'relevance_components':components,'channel_ranks': ranks[path],
            'matched_ranges': sorted(spans[path], key=lambda span: (not span.get('exact_definition',False),span.get('definition_rank',0),span['score'], span['char_start']))[:4],
            'selected_by': 'reciprocal_rank', 'query_plan': query_plan})
    return result


@db.read_session()
def search(pid, snapshot_id, query, limit=15, remote=False):
    from .writing_agent import repository
    started = time.perf_counter()
    rows = matching_files(pid, snapshot_id, query, limit=max(1, min(limit, 40)))
    hits = []
    for row in rows:
        span = next(iter(row['matched_ranges']), None)
        if span is None:
            unit = db.one('SELECT u.* FROM project_search_units u JOIN project_search_files f ON f.content_id=u.content_id '
                          'WHERE f.snapshot_id=? AND f.relative_path=? ORDER BY u.char_start LIMIT 1', (snapshot_id, row['relative_path']))
            span = unit
        if not span:
            continue
        data = repository.read(pid, snapshot_id, row['relative_path'], span['line_start'], span['line_end'], remote,
                               char_start=span['char_start'], char_end=span['char_end'])
        hits.append({**data, 'category': row['category'], 'title': row['title'], 'summary': row['summary'],
                     'symbols': db.loads(row['symbols_json'], []), 'score': row['retrieval_score'],
                     'channel_ranks': row['channel_ranks'], 'matched_ranges': row['matched_ranges'],
                     'query_plan': row['query_plan'], 'selected_by': row['selected_by'],
                     'read_scope': 'search_preview_not_evidence', 'strategy_version': VERSION,
                     'timings_ms': {'search_and_read': round((time.perf_counter() - started) * 1000, 3)}})
    return hits


@db.atomic
def observe(pid, snapshot_id, path, span, *, remote=True,existing=()):
    from .writing_agent import repository, evidence
    raw = repository.read(pid, snapshot_id, path, span['line_start'], span['line_end'], remote,
                          char_start=span.get('char_start'), char_end=span.get('char_end'))
    locator = {'path': path, 'line_start': raw['line_start'], 'line_end': raw['line_end']}
    if not raw['complete_lines']:
        locator.update(char_start=raw['char_start'], char_end=raw['char_end'])
    def same(item):
        payload=item.get('payload',{})
        if (item.get('validity')!='current' or not item.get('version_current') or
            payload.get('path')!=path or payload.get('file_sha256')!=raw['file_sha256'] or
            payload.get('line_start')!=raw['line_start'] or payload.get('line_end')!=raw['line_end'] or
            payload.get('text')!=raw['text'] or payload.get('truncated') or payload.get('requested_range_complete') is False):return False
        return raw['complete_lines'] or (payload.get('char_start')==raw['char_start'] and payload.get('char_end')==raw['char_end'])
    item=None
    for supplied in existing:
        if not supplied or supplied.get('origin_type')!='code' or supplied.get('origin_id')!=snapshot_id:continue
        value=evidence.get(pid,supplied['id'],remote=remote)
        if same(value):item=value;break
    prior = db.one("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='code' AND origin_id=? "
                   "AND locator_json=? AND validity='current' ORDER BY created_at DESC LIMIT 1", (pid, snapshot_id, db.dumps(locator)))
    if item is None and prior:
        value=evidence.get(pid,prior['id'],remote=remote)
        if same(value):item=value
    if item is None:
        # Legacy callers may have requested a line beyond EOF. Reuse the
        # identical actual reading, rather than generating a second evidence
        # ID merely because the requested and observed end lines differ.
        candidates=db.rows("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='code' AND origin_id=? AND validity='current' "
            "AND json_extract(CASE WHEN json_valid(locator_json) THEN locator_json ELSE '{}' END,'$.path')=? "
            "AND json_extract(CASE WHEN json_valid(locator_json) THEN locator_json ELSE '{}' END,'$.line_start')<=? "
            "AND json_extract(CASE WHEN json_valid(locator_json) THEN locator_json ELSE '{}' END,'$.line_end')>=? "
            'ORDER BY created_at DESC LIMIT 50',(pid,snapshot_id,path,raw['line_start'],raw['line_end']))
        for candidate in candidates:
            value=evidence.get(pid,candidate['id'],remote=remote)
            if same(value):item=value;break
    if item is None:
        from .project_grounding import categories
        item = evidence.create(pid, {'kind': 'test_definition' if 'tests' in categories(path) else 'code_observation',
            'origin_type': 'code', 'origin_id': snapshot_id, 'locator': locator,
            'conditions': ['仅证明所附快照的实际读取范围；静态源码与测试定义不证明运行、部署或业务验收结果。']})
    stamp = evidence.permission_stamp(pid, item['id'])
    identity = digest([pid, snapshot_id, path, raw['char_start'], raw['char_end'], stamp])
    db.execute('INSERT OR IGNORE INTO project_reading_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
               (identity, pid, snapshot_id, path, raw['file_sha256'], raw['char_start'], raw['char_end'],
                raw['line_start'], raw['line_end'], stamp, item['id'], db.now()))
    return item, {**locator, 'char_start': raw['char_start'], 'char_end': raw['char_end'],
                  'evidence_id': item['id'], 'file_sha256': raw['file_sha256'],
                  'reading_receipt_id': identity, 'complete_lines': raw['complete_lines'],
                  'offset_unit': 'decoded_unicode_codepoints', 'byte_count': len(raw['text'].encode('utf-8'))}


def save_trace(pid, snapshot_id, query, receipt, section_id=None):
    identity = db.uid()
    db.execute('INSERT INTO project_retrieval_runs VALUES(?,?,?,?,?,?,?,?)',
               (identity, pid, snapshot_id, section_id, query, VERSION, db.dumps(receipt), db.now()))
    # Bounded diagnostic history; original evidence and reading receipts remain.
    db.execute('DELETE FROM project_retrieval_runs WHERE project_id=? AND id NOT IN '
               '(SELECT id FROM project_retrieval_runs WHERE project_id=? ORDER BY created_at DESC LIMIT 200)', (pid, pid))
    return identity


def resolve_range(pid,identity,*,remote=False):
    if isinstance(identity,str) and identity.startswith('s:'):
        if len(identity)>16000:fail('INVALID_CODE_RANGE','源码范围句柄过长')
        try:
            data=base64.b64decode(identity[2:]+'='*(-len(identity[2:])%4),altchars=b'-_',validate=True)
            scope=json.loads(data)
            if not isinstance(scope,dict) or set(scope)!={'snapshot_id','path','line_start','line_end','char_start','char_end'}:
                raise ValueError('Invalid scope fields')
            if not isinstance(scope['snapshot_id'],str) or not isinstance(scope['path'],str):raise ValueError('Invalid source scope')
        except (ValueError,TypeError,UnicodeError) as error:
            fail('INVALID_CODE_RANGE','冻结源码范围句柄无效')
        from .writing_agent import repository
        raw=repository.read(pid,scope['snapshot_id'],scope['path'],scope['line_start'],scope['line_end'],remote,
            char_start=scope['char_start'],char_end=scope['char_end'])
        if len(raw['text'].encode('utf-8'))>6000:fail('INVALID_CODE_RANGE','源码句柄必须定位到6000字节内的明确范围')
        snapshot=owned('snapshot',scope['snapshot_id'],pid);binding=owned('repository',snapshot['binding_id'],pid)
        return {**raw,'relative_path':raw['path'],'sha256':raw['file_sha256'],'binding_id':binding['id'],
            'category':'source',
            'version':digest([snapshot['id'],snapshot['manifest_hash'],raw['file_sha256'],raw['path'],
                raw['char_start'],raw['char_end'],binding['scope_revision'],binding['egress_policy']])}
    match=re.fullmatch(r'(\d+):(\d+)',str(identity))
    if not match:fail('INVALID_CODE_RANGE','源码范围句柄无效')
    row=db.one('SELECT f.relative_path,f.snapshot_id,f.category,s.project_id,s.binding_id,s.manifest_hash,s.state,'
        'c.sha256,u.line_start,u.line_end,u.char_start,u.char_end,u.complete_lines '
        'FROM project_search_files f JOIN project_search_units u ON u.content_id=f.content_id '
        'JOIN project_search_contents c ON c.id=f.content_id JOIN repository_snapshots s ON s.id=f.snapshot_id '
        'WHERE f.id=? AND u.id=? AND s.project_id=?',(int(match[1]),int(match[2]),pid))
    if not row:fail('NOT_FOUND','源码范围不属于本项目或索引版本已变化',404)
    binding=owned('repository',row['binding_id'],pid)
    if row['state']!='ready':fail('SNAPSHOT_UNSTABLE','源码范围的快照尚未就绪',409)
    if remote and binding['egress_policy']!='selected_content':fail('SOURCE_ACCESS_REVOKED','代码来源禁止外发',403)
    return {**row,'version':digest([row['snapshot_id'],row['manifest_hash'],row['sha256'],
        row['relative_path'],row['char_start'],row['char_end'],binding['scope_revision'],binding['egress_policy']])}


def candidates(pid,snapshot_id,query,limit=30,*,remote=True):
    from . import resource_refs
    if config(pid)['mode']=='legacy':
        from .writing_agent import repository
        result=[]
        for hit in repository.search(pid,snapshot_id,query,limit=min(limit,30),remote=remote):
            pieces=repository.read_chunks(pid,snapshot_id,hit['path'],hit['line_start'],hit['line_end'],remote)
            if not pieces:continue
            raw=pieces[0]
            scope={'snapshot_id':snapshot_id,'path':raw['path'],**{key:raw[key] for key in ('line_start','line_end','char_start','char_end')}}
            identity='s:'+base64.urlsafe_b64encode(db.dumps(scope).encode('utf-8')).decode().rstrip('=')
            ref=resource_refs.make(pid,'code_range',identity)
            result.append({'id':identity,'source_ref':ref,'title':hit['path'],'kind':'code_range','channel':'project',
                'preview_text':raw['text'][:240],'read_scope':'search_preview_not_evidence','semantic_support':'not_checked',
                'locator':scope,'upstream':{'strategy_version':'project.retrieval.legacy','source_index_independent':True},
                'snapshot_id':snapshot_id,'_full_score':float(hit.get('score',0))})
        return result
    rows=matching_files(pid,snapshot_id,query,limit=limit)
    result=[]
    for row in rows:
        first=next(iter(row['matched_ranges']),None)
        unit=first or db.one('SELECT u.line_start,u.line_end,u.char_start,u.char_end '
            'FROM project_search_files f JOIN project_search_units u ON u.content_id=f.content_id '
            'WHERE f.snapshot_id=? AND f.relative_path=? ORDER BY u.char_start LIMIT 1',[snapshot_id,row['relative_path']])
        if not unit:continue
        from .writing_agent import repository
        raw=repository.read(pid,snapshot_id,row['relative_path'],unit['line_start'],unit['line_end'],remote,
            char_start=unit['char_start'],char_end=unit['char_end'])
        scope={'snapshot_id':snapshot_id,'path':row['relative_path'],**{key:raw[key] for key in ('line_start','line_end','char_start','char_end')}}
        identity='s:'+base64.urlsafe_b64encode(db.dumps(scope).encode('utf-8')).decode().rstrip('=')
        value=resolve_range(pid,identity,remote=remote)
        ref=resource_refs.make(pid,'code_range',identity)
        result.append({'id':identity,'source_ref':ref,'title':row['relative_path'],'kind':'code_range','channel':'project',
            'preview_text':_range_preview(raw['text'],query),'read_scope':'search_preview_not_evidence','semantic_support':'not_checked',
            'locator':{'path':row['relative_path'],**{key:unit[key] for key in ('line_start','line_end','char_start','char_end')}},
            'upstream':{'strategy_version':VERSION,'channel_ranks':row['channel_ranks'],'retrieval_score':row['retrieval_score']},
            'matched_chunks':row['matched_ranges'],'_full_score':row['retrieval_score'],
            'snapshot_id':value['snapshot_id']})
    return result


def _range_preview(text,query):
    words=sorted(tokens(query,query=True),key=len,reverse=True)
    match=next((found for word in words if (found:=re.search(re.escape(word),text,re.IGNORECASE))),None)
    position=match.start() if match else 0
    start=max(0,position-60)
    return ('…' if start else '')+text[start:start+240]+('…' if start+240<len(text) else '')
