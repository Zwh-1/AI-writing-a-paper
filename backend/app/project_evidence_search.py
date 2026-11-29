"""Incremental local evidence discovery; permission checks happen on finalists."""
from . import db
from .writing_agent.common import unblob
from .project_retrieval import tokens, expression, plan


def index_item(item):
    if item['kind'] in {'literature','guidance_observation'}:return
    old = db.one('SELECT * FROM project_evidence_search WHERE evidence_id=?', (item['id'],))
    if old and old['payload_hash'] == item['payload_hash']:
        return
    with db.transaction():
        old = db.one('SELECT * FROM project_evidence_search WHERE evidence_id=?', (item['id'],))
        if old and old['payload_hash'] == item['payload_hash']:
            return
        if old:
            db.execute('DELETE FROM project_evidence_search WHERE id=?', (old['id'],))
        payload = item.get('payload') or unblob(item['payload_hash'])
        text = ' '.join([item['kind'], item.get('origin_type', ''), db.dumps(payload)])
        db.execute('INSERT INTO project_evidence_search(evidence_id,project_id,payload_hash) VALUES(?,?,?)',
                   (item['id'], item['project_id'], item['payload_hash']))
        identity=db.one('SELECT last_insert_rowid() AS id')['id']
        db.execute('INSERT INTO project_evidence_search_fts(rowid,terms) VALUES(?,?)',
                   (identity, ' '.join(tokens(text))))


def ensure(pid):
    # Only new/changed immutable payloads are opened. Existing indexed evidence
    # is not re-read on each project search, regardless of collection size.
    missing = db.rows('SELECT e.* FROM evidence_items e LEFT JOIN project_evidence_search s ON s.evidence_id=e.id '
        "WHERE e.project_id=? AND e.kind NOT IN ('literature','guidance_observation') "
        'AND (s.id IS NULL OR s.payload_hash!=e.payload_hash) ORDER BY e.id', (pid,))
    for row in missing:
        index_item(row)


def search(pid, query, limit=30, snapshot_id=None):
    ensure(pid)
    query_plan = plan(query)
    scores = {}
    for subset in query_plan['subqueries']:
        rows = db.rows('SELECT e.id,bm25(project_evidence_search_fts) AS score FROM project_evidence_search_fts '
            'JOIN project_evidence_search s ON s.id=project_evidence_search_fts.rowid '
            'JOIN evidence_items e ON e.id=s.evidence_id '
            "WHERE e.project_id=? AND e.validity IN ('current','historical') "
            "AND e.kind NOT IN ('literature','guidance_observation') "
            "AND (? IS NULL OR e.origin_type!='code' OR e.origin_id=?) "
            'AND project_evidence_search_fts MATCH ? ORDER BY score,e.id LIMIT ?',
            (pid, snapshot_id, snapshot_id, expression(subset), max(30, min(limit * 4, 240))))
        for row in rows:
            scores[row['id']] = min(scores.get(row['id'], 0), row['score'])
    return [{'id': identity, 'score': score} for identity, score in sorted(scores.items(), key=lambda pair: (pair[1], pair[0]))[:limit]]
