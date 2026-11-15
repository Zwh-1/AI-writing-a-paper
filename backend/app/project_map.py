"""Persistent, snapshot-bound source map and full-text search."""
import re
from pathlib import PurePosixPath

from . import db, security
from .writing_agent.common import digest, owned, fail

VERSION = 'project_map.v1'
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
    return PurePosixPath(path).name not in PROMPT_FILES and not DEPENDENCY.search(path)


def _symbols(snapshot_id, path):
    rows = db.rows("SELECT kind,symbol,line_start,line_end FROM code_units "
                   "WHERE snapshot_id=? AND relative_path=? AND kind!='file' "
                   "ORDER BY line_start LIMIT 200", (snapshot_id, path))
    return [dict(row) for row in rows]


def index_snapshot(pid, snapshot_id):
    """Build once per immutable snapshot; content hashes reuse prior FTS rows."""
    snapshot = owned('snapshot', snapshot_id, pid)
    if snapshot['state'] != 'ready':
        fail('SNAPSHOT_UNSTABLE', '代码快照尚未就绪，不能生成项目地图', 409)
    old = db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?', (snapshot_id,))
    if old and old['map_version'] == VERSION and old['status'] == 'ready':
        return {'snapshot_id': snapshot_id, 'status': 'ready', 'reused': True,
                'files': old['file_count'], 'indexed_contents': old['indexed_content_count']}

    files = db.rows('SELECT relative_path,blob_sha256,encoding FROM repository_snapshot_files '
                    'WHERE snapshot_id=? ORDER BY relative_path', (snapshot_id,))
    indexed = []
    content_count = 0
    fingerprint = digest([(row['relative_path'], row['blob_sha256']) for row in files])
    with db.transaction():
        db.execute('DELETE FROM project_map_files WHERE snapshot_id=?', (snapshot_id,))
        db.execute('DELETE FROM project_map_snapshots WHERE snapshot_id=?', (snapshot_id,))
        db.execute('INSERT INTO project_map_snapshots VALUES(?,?,?,?,?,?,?,?,?)',
                   (snapshot_id, pid, snapshot['binding_id'], VERSION, 'failed', fingerprint,
                    0, 0, db.now()))
        for row in files:
            path = row['relative_path']
            if not _allowed(path):
                continue
            content = db.one('SELECT id,preview,line_count FROM project_map_contents WHERE sha256=?',
                             (row['blob_sha256'],))
            if content:
                content_id = content['id']
                preview = content['preview']
                line_count = content['line_count']
            else:
                raw = security.safe_object(row['blob_sha256']).read_bytes()
                text = raw.decode(row['encoding'])
                preview = _preview(text)
                line_count = len(text.splitlines())
                db.execute('INSERT INTO project_map_contents(sha256,byte_count,line_count,preview,created_at) '
                           'VALUES(?,?,?,?,?)',
                           (row['blob_sha256'], len(raw), line_count, preview, db.now()))
                content_id = db.one('SELECT id FROM project_map_contents WHERE sha256=?',
                                    (row['blob_sha256'],))['id']
                db.execute('INSERT INTO project_map_fts(rowid,body) VALUES(?,?)',
                           (content_id, text))
                content_count += 1
            symbols = _symbols(snapshot_id, path)
            indexed.append((snapshot_id, path, content_id, _category(path), _title(path),
                            preview, db.dumps(symbols), line_count))
        for entry in indexed:
            db.execute('INSERT INTO project_map_files VALUES(?,?,?,?,?,?,?,?)', entry)
        db.execute("UPDATE project_map_snapshots SET status='ready',file_count=?,indexed_content_count=? "
                   'WHERE snapshot_id=?', (len(indexed), content_count, snapshot_id))
    return {'snapshot_id': snapshot_id, 'status': 'ready', 'reused': False,
            'files': len(indexed), 'indexed_contents': content_count}


def ensure_snapshot(pid, snapshot_id):
    snapshot = owned('snapshot', snapshot_id, pid)
    if snapshot['state'] != 'ready':
        fail('SNAPSHOT_UNSTABLE', '代码快照尚未就绪，不能读取项目地图', 409)
    row = db.one('SELECT status,map_version FROM project_map_snapshots WHERE snapshot_id=?',
                 (snapshot_id,))
    if row and row['status'] == 'ready' and row['map_version'] == VERSION:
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


def _match_expression(query):
    tokens = re.findall(r'[A-Za-z0-9_\u3400-\u9fff]+', query.casefold())
    tokens = list(dict.fromkeys(tokens))
    if not tokens:
        return None
    return ' OR '.join('"' + token.replace('"', '""') + '"' for token in tokens[:16])


def matching_files(pid, snapshot_id, query, categories=None, limit=100):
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
    return {'snapshot_id': snapshot_id, 'status': state['status'], 'version': state['map_version'],
            'fingerprint': state['fingerprint'], 'file_count': state['file_count'],
            'indexed_content_count': state['indexed_content_count'], 'created_at': state['created_at'],
            'categories': categories}


def snapshot_view(pid, snapshot_id, query='', limit=120):
    state = overview(pid, snapshot_id)
    rows = (matching_files(pid, snapshot_id, query, limit=limit) if query.strip()
            else files(pid, snapshot_id, limit=limit))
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
                        'WHERE e.snapshot_id=? AND (source.relative_path IN (' + marks + ') '
                        'OR target.relative_path IN (' + marks + ')) LIMIT 1500',
                        [snapshot_id, *paths, *paths])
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
    return {**state, 'items': items, 'features': features[:160]}


def search(pid, snapshot_id, query, limit=15, remote=False):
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
