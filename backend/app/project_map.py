"""Persistent, snapshot-bound source map and full-text search."""
import re
from pathlib import PurePosixPath

from . import db, security
from .writing_agent.common import digest, owned, fail

VERSION = 'project_map.v2.3'
PROMPT_FILES = {'AGENTS.md', 'AI_AGENT_RULES.md', 'CODEX.md', 'CLAUDE.md', 'GEMINI.md'}


def _preview(text):
    lines = []
    for raw in text.splitlines()[:100]:
        line = raw.strip()
        line = re.sub(r'^(?:#|//|/\*+|\*|--|<!--)\s*', '', line)
        if line and line not in {'*/', '-->', '"""', "'''"}:
            lines.append(line[:300])
        if len(lines) >= 8:
            break
    return ' '.join(lines)[:1800]


def _title(path):
    stem = PurePosixPath(path).stem
    return re.sub(r'[_-]+', ' ', stem).strip() or path


def _category(path):
    from .project_grounding import categories
    return ','.join(categories(path)) or 'source'


def _allowed(path):
    from .project_grounding import DEPENDENCY
    from .source_scope import generated_path
    return not generated_path(path) and PurePosixPath(path).name not in PROMPT_FILES and not DEPENDENCY.search(path)


def _symbols(snapshot_id, path):
    rows = db.rows("SELECT kind,symbol,line_start,line_end FROM code_units "
                   "WHERE snapshot_id=? AND relative_path=? AND kind!='file' "
                   "ORDER BY line_start LIMIT 200", (snapshot_id, path))
    return [dict(row) for row in rows]


def index_snapshot(pid,snapshot_id):
    from .project_map_index import build
    return build(pid,snapshot_id)


def ensure_snapshot(pid, snapshot_id):
    snapshot = owned('snapshot', snapshot_id, pid)
    if snapshot['state'] != 'ready':
        fail('SNAPSHOT_UNSTABLE', '代码快照尚未就绪，不能读取项目地图', 409)
    row = db.one('SELECT status,map_version FROM project_map_snapshots WHERE snapshot_id=?',
                 (snapshot_id,))
    from .project_retrieval import config
    if row and row['status']=='ready' and config(pid)['mode']=='legacy':
        return {'snapshot_id':snapshot_id,'status':'ready','reused':True,'mode':'legacy'}
    if row and row['status'] == 'ready' and row['map_version'] == VERSION:
        from .project_retrieval import ensure
        if config(pid)['mode']!='legacy':ensure(pid,snapshot_id)
        return {'snapshot_id': snapshot_id, 'status': 'ready', 'reused': True}
    return index_snapshot(pid, snapshot_id)


def files(pid, snapshot_id, categories=None, limit=1000):
    ensure_snapshot(pid, snapshot_id)
    owned('snapshot', snapshot_id, pid)
    args = [snapshot_id]
    sql = 'SELECT * FROM project_map_files WHERE snapshot_id=?'
    if categories:
        values = list(dict.fromkeys(categories))
        sql += ''.join(" AND (','||category||',') LIKE ?" for _ in values)
        args.extend('%,' + value + ',%' for value in values)
    sql += ' ORDER BY category,relative_path LIMIT ?'
    args.append(max(1, min(int(limit), 5000)))
    return db.rows(sql, args)


def file_page(pid,snapshot_id,*,cursor='',limit=200):
    ensure_snapshot(pid,snapshot_id)
    limit=max(1,min(int(limit),1000))
    rows=db.rows('SELECT * FROM project_map_files WHERE snapshot_id=? AND relative_path>? '
                 'ORDER BY relative_path LIMIT ?',(snapshot_id,cursor,limit+1))
    more=len(rows)>limit;rows=rows[:limit]
    return {'items':rows,'has_more':more,'next_cursor':rows[-1]['relative_path'] if more else None,
            'total':db.one('SELECT COUNT(*) AS n FROM project_map_files WHERE snapshot_id=?',(snapshot_id,))['n']}


def iter_files(pid,snapshot_id):
    cursor=''
    while True:
        page=file_page(pid,snapshot_id,cursor=cursor,limit=1000)
        yield from page['items']
        if not page['has_more']:break
        cursor=page['next_cursor']


def _match_expression(query):
    from .project_retrieval import expression,plan
    return expression(plan(query)['terms'])


def matching_files(pid, snapshot_id, query, categories=None, limit=100):
    from .project_retrieval import matching_files as lookup,validate_query
    validate_query(query)
    ensure_snapshot(pid,snapshot_id)
    from .project_retrieval import config
    if config(pid)['mode']=='legacy':return _legacy_matching_files(pid,snapshot_id,query,categories,limit)
    return lookup(pid,snapshot_id,query,categories=categories,limit=limit)


def _legacy_matching_files(pid, snapshot_id, query, categories=None, limit=100):
    ensure_snapshot(pid, snapshot_id)
    owned('snapshot', snapshot_id, pid)
    expression = _match_expression(query or '')
    args = [snapshot_id]
    category_sql = ''
    if categories:
        values = list(dict.fromkeys(categories))
        category_sql = ''.join(" AND (','||f.category||',') LIKE ?" for _ in values)
        args.extend('%,' + value + ',%' for value in values)
    if expression:
        try:
            rows = db.rows('SELECT f.* FROM project_map_fts JOIN project_map_contents c '
                           'ON c.id=project_map_fts.rowid JOIN project_map_files f '
                           'ON f.content_id=c.id WHERE f.snapshot_id=? AND project_map_fts MATCH ?' +
                           category_sql + ' '
                           'ORDER BY bm25(project_map_fts),f.relative_path LIMIT ?',
                           [*args[:1], expression, *args[1:], max(1, min(int(limit), 1000))])
            if rows:
                return rows
        except Exception as error:
            if 'fts5' not in str(error).lower() and 'syntax' not in str(error).lower():
                raise
    like_terms = [token for token in re.findall(r'[\w\u3400-\u9fff]+', query or '') if token]
    if not like_terms:
        return []
    clauses = ['(relative_path LIKE ? OR title LIKE ? OR summary LIKE ? OR symbols_json LIKE ?)'
               for _ in like_terms[:8]]
    args = [snapshot_id]
    fallback_category_sql = ''
    if categories:
        values = list(dict.fromkeys(categories))
        fallback_category_sql = ''.join(" AND (','||category||',') LIKE ?" for _ in values)
        args.extend('%,' + value + ',%' for value in values)
    for token in like_terms[:8]:
        value = '%' + token + '%'
        args.extend([value] * 4)
    return db.rows('SELECT * FROM project_map_files WHERE snapshot_id=?' + fallback_category_sql +
                   ' AND (' + ' OR '.join(clauses) + ') ORDER BY relative_path LIMIT ?',
                   [*args, max(1, min(int(limit), 1000))])


def overview(pid, snapshot_id):
    ensure_snapshot(pid, snapshot_id)
    owned('snapshot', snapshot_id, pid)
    state = db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?', (snapshot_id,))
    categories = db.rows('SELECT category,COUNT(*) AS count FROM project_map_files '
                         'WHERE snapshot_id=? GROUP BY category ORDER BY category', (snapshot_id,))
    from .project_source_identity import get
    snapshot=owned('snapshot',snapshot_id,pid)
    retrieval=db.one('SELECT * FROM project_retrieval_indexes WHERE snapshot_id=?',(snapshot_id,))
    return {'snapshot_id': snapshot_id, 'status': state['status'], 'version': state['map_version'],
            'source_identity':get(pid,snapshot['binding_id'],snapshot),
            'retrieval_index':{key:value for key,value in (retrieval or {}).items() if key!='diagnostics_json'},
            'fingerprint': state['fingerprint'], 'file_count': state['file_count'],
            'indexed_content_count': state['indexed_content_count'], 'created_at': state['created_at'],
            'categories': categories}


def snapshot_view(pid, snapshot_id, query='', limit=120,cursor=''):
    state = overview(pid, snapshot_id)
    page=file_page(pid,snapshot_id,cursor=cursor,limit=limit) if not query.strip() else None
    rows=matching_files(pid,snapshot_id,query,limit=limit) if query.strip() else page['items']
    cached = db.rows('SELECT packet_json FROM project_understanding_cache '
                     'WHERE project_id=? AND snapshot_id=? ORDER BY updated_at DESC LIMIT 120',
                     (owned('snapshot', snapshot_id, pid)['project_id'], snapshot_id))
    features = []
    for entry in cached:
        packet = db.loads(entry['packet_json'], {})
        understanding = packet.get('understanding', {})
        section_id = packet.get('section_id')
        for observation in understanding.get('observations', []):
            if observation.get('status') in {'observed', 'partial'} and observation.get('evidence_ids'):
                features.append({'kind': 'observation', 'section_id': section_id,
                                 'question_id': observation.get('question_id'),
                                 'summary': observation.get('summary', ''),
                                 'evidence_ids': observation.get('evidence_ids', []),
                                 'limitations': observation.get('limitations', [])})
        for workflow in understanding.get('workflows', []):
            if all(step.get('evidence_ids') for step in workflow.get('steps', [])):
                features.append({'kind': 'workflow', 'section_id': section_id,
                                 'name': workflow.get('name'),
                                 'steps': workflow.get('steps', []),
                                 'evidence_ids': list(dict.fromkeys(
                                     identity for step in workflow.get('steps', [])
                                     for identity in step.get('evidence_ids', [])))})
    if query.strip():
        terms = [term.casefold() for term in re.findall(r'[\w\u3400-\u9fff]+', query)]
        features = [feature for feature in features if any(
            term in db.dumps(feature).casefold() for term in terms)]
    paths = list(dict.fromkeys(row['relative_path'] for row in rows))
    relations = {path: [] for path in paths}
    if paths:
        marks = ','.join('?' for _ in paths)
        edges = db.rows('SELECT source.relative_path AS source_path,target.relative_path AS target_path,'
                        'e.relation,e.resolution_state,e.evidence_json FROM code_edges e '
                        'JOIN code_units source ON source.id=e.from_unit_id '
                        'LEFT JOIN code_units target ON target.id=e.to_unit_id '
                        'WHERE e.snapshot_id=? AND e.id IN ('
                        'SELECT id FROM code_edges WHERE from_unit_id IN ('
                        'SELECT id FROM code_units WHERE snapshot_id=? AND relative_path IN (' + marks + ')) '
                        'UNION SELECT id FROM code_edges WHERE to_unit_id IN ('
                        'SELECT id FROM code_units WHERE snapshot_id=? AND relative_path IN (' + marks + '))) LIMIT 1500',
                        [snapshot_id, snapshot_id, *paths, snapshot_id, *paths])
        for edge in edges:
            value = {'relation': edge['relation'], 'resolution': edge['resolution_state'],
                     'evidence': db.loads(edge['evidence_json'], {})}
            if edge['source_path'] in relations:
                relations[edge['source_path']].append({**value, 'direction': 'outgoing',
                                                       'path': edge['target_path']})
            if edge['target_path'] in relations:
                relations[edge['target_path']].append({**value, 'direction': 'incoming',
                                                       'path': edge['source_path']})
    items = [{**row, 'symbols': db.loads(row['symbols_json'], []),
              'relations': relations[row['relative_path']]} for row in rows]
    return {**state,'items':items,'features':features[:160],
            'has_more':page['has_more'] if page else len(rows)>=limit,
            'next_cursor':page['next_cursor'] if page else None,
            'result_scope':'paged_snapshot_inventory' if page else 'bounded_ranked_search',
            'feature_count':len(features),'features_has_more':len(features)>160}


def search(pid, snapshot_id, query, limit=15, remote=False):
    from .project_retrieval import search as lookup
    ensure_snapshot(pid,snapshot_id)
    from .project_retrieval import config
    if config(pid)['mode']=='legacy':return _legacy_search(pid,snapshot_id,query,limit,remote)
    return lookup(pid,snapshot_id,query,limit,remote)


def _legacy_search(pid, snapshot_id, query, limit=15, remote=False):
    if not isinstance(query, str) or not query.strip() or len(query) > 1000:
        fail('INVALID_QUERY', '请输入检索问题')
    from .writing_agent import repository
    rows = matching_files(pid, snapshot_id, query, limit=max(1, min(limit * 2, 60)))
    terms = [token.casefold() for token in re.findall(r'[\w\u3400-\u9fff]+', query) if token]
    hits = []
    for row in rows:
        unit = db.one("SELECT line_start,line_end FROM code_units WHERE snapshot_id=? "
                      "AND relative_path=? AND kind='file' LIMIT 1",
                      (snapshot_id, row['relative_path']))
        total = unit['line_end'] if unit else row['line_count']
        start, end = 1, min(total, 35)
        symbols = db.rows('SELECT symbol,line_start,line_end FROM code_units WHERE snapshot_id=? '
                          'AND relative_path=? AND kind IN (\'function\',\'contract\',\'class\',\'variable\') '
                          'ORDER BY line_start LIMIT 200', (snapshot_id, row['relative_path']))
        exact = next((item for item in symbols if any(term in item['symbol'].casefold() for term in terms)), None)
        if exact:
            start = max(1, exact['line_start'] - 5)
            end = min(total, max(exact['line_end'], start + 30))
        elif row['line_count'] > 35:
            probe = repository.read(pid, snapshot_id, row['relative_path'], 1, 1, remote)
            source_file = db.one('SELECT encoding FROM repository_snapshot_files '
                                 'WHERE snapshot_id=? AND relative_path=?',
                                 (snapshot_id, row['relative_path']))
            lines = security.safe_object(probe['file_sha256']).read_bytes().decode(
                source_file['encoding']).splitlines()
            match = next((i for i, line in enumerate(lines)
                          if any(term in line.casefold() for term in terms)), None)
            if match is not None:
                start, end = max(1, match - 10), min(total, match + 25)
        data = repository.read(pid, snapshot_id, row['relative_path'], start, end, remote)
        data.update(category=row['category'], title=row['title'], summary=row['summary'],
                    symbols=db.loads(row['symbols_json'], []),
                    score=sum(term in (row['relative_path']+' '+row['summary']+' '+
                                       row['symbols_json']).casefold() for term in terms))
        hits.append(data)
        if len(hits) >= max(1, min(limit, 40)):
            break
    return hits
