"""Recover saved observations for identical originals without transferring approval."""
import hashlib
from fastapi import HTTPException
from . import db, security

METHODS = {'windows_ocr', 'visual_transcription', 'assistant_visual_excerpt', 'unverified_image_transcript', 'pdf_tagged_table', 'embedded_native'}


def signature(page, source):
    locator = db.loads(source['locator'], {})
    return (page, source['method'], source['text'], locator.get('asset_sha256') or locator.get('evidence_asset_sha256'))


@db.atomic
def recover(target_file_id, donor_file_id):
    target = db.one('SELECT * FROM files WHERE id=? AND active=1', (target_file_id,))
    donor = db.one('SELECT * FROM files WHERE id=? AND active=1', (donor_file_id,))
    if not target or not donor:raise HTTPException(404, '原件不存在或已停用')
    security.require_project(target['project_id']);security.require_project(donor['project_id'])
    if target_file_id == donor_file_id or target['sha256'] != donor['sha256']:
        raise HTTPException(422, '只能恢复另一个相同哈希原件的观察记录')
    with security.safe_object(target['sha256']).open('rb') as content:
        if hashlib.file_digest(content, 'sha256').hexdigest() != target['sha256']:
            raise HTTPException(409, '原件哈希校验失败')
    pages = {r['page_number']: r for r in db.rows('SELECT * FROM pages WHERE file_id=?', (target_file_id,))}
    superseded = db.setting('document_observation_supersessions', {})
    known = {signature(r['page_number'], r) for r in db.rows('SELECT s.*,p.page_number FROM sources s JOIN pages p ON p.id=s.page_id WHERE s.file_id=?', (target_file_id,))}
    added = []
    from .parsers import tokens
    rows = db.rows('SELECT s.*,p.page_number FROM sources s JOIN pages p ON p.id=s.page_id WHERE s.file_id=? ORDER BY p.page_number,s.id', (donor_file_id,))
    for source in rows:
        page = pages.get(source['page_number'])
        if (not page or page['review_state'] == 'not_applicable' or source['method'] not in METHODS
                or source['id'] in superseded or not source['text'].strip()):continue
        sig = signature(source['page_number'], source)
        if sig in known:continue
        identity = db.uid();locator = db.loads(source['locator'], {})
        locator.update(page=source['page_number'], reused_observation={
            'source_project_id': donor['project_id'], 'source_file_id': donor_file_id,
            'source_id': source['id'], 'file_sha256': target['sha256'],
            'approval_transferred': False, 'external_requests': 0})
        # Original method/scope remain intact; source verification and page reviews do not migrate.
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)', (identity,target_file_id,page['id'],db.dumps(locator),
                   source['text'],source['normalized'],source['kind'],source['method'],0))
        db.execute('INSERT INTO source_fts VALUES(?,?)', (identity,tokens(source['text'])))
        known.add(sig);added.append({'id':identity,'source_id':source['id'],'page':source['page_number'],'method':source['method']})
    result = {'file_id':target_file_id,'donor_file_id':donor_file_id,'added':len(added),
              'observations':added,'external_requests':0,'approval_transferred':False}
    db.audit(target['project_id'], 'identical_original_observations_recovered', result)
    return result
