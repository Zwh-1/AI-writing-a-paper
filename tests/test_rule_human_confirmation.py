"""Regression: a human check must be able to turn a kept-for-reference clause into an adopted rule."""
import json

from rule_api_client import patch as rule_api_patch
from test_workbench import client, project, file  # noqa: F401 (fixtures)
from app import db


def _rule_with_source(c, p):
    original = file(c, p, '6. 参考文献：不少于20篇，其中至少2篇外文文献。', role='rules')
    source = db.one('SELECT id FROM sources WHERE file_id=?', (original['id'],))
    response = c.post(f'/api/v1/projects/{p}/rules', json={
        'statement': '6. 参考文献：不少于20篇，其中至少2篇外文文献。',
        'source_id': source['id'], 'state': 'reference_only', 'modality': 'pending'})
    assert response.status_code == 200, response.text
    return response.json(), source['id'], original['id']


def _entry(c, p, rid):
    result = c.get(f'/api/v1/projects/{p}/rules')
    assert result.status_code == 200, result.text
    return next(r for r in result.json()['rules'] if r['id'] == rid)


def test_human_edit_reports_why_rule_is_not_adopted(client):
    p = project(client)
    rule, _, _ = _rule_with_source(client, p)
    response = rule_api_patch(client, '/api/v1/rules/' + rule['id'], json={'modality': 'mandatory'})
    assert response.status_code == 200, response.text
    entry = _entry(client, p, rule['id'])
    assert entry['state'] == 'reference_only'
    assert entry['adoption'] == {'publishable': False, 'state_ok': False, 'modality_ok': True}
    assert entry['human_review'] and entry['human_review']['stale'] is False


def test_confirming_after_human_check_makes_rule_publishable(client):
    p = project(client)
    rule, _, _ = _rule_with_source(client, p)
    assert rule_api_patch(client, '/api/v1/rules/' + rule['id'], json={'modality': 'mandatory'}).status_code == 200
    entry = _entry(client, p, rule['id'])
    response = rule_api_patch(client, '/api/v1/rules/' + rule['id'], json={
        'state': 'confirmed', 'edit_revision': entry['edit_revision']})
    assert response.status_code == 200, response.text
    confirmed = _entry(client, p, rule['id'])
    assert confirmed['state'] == 'confirmed'
    assert confirmed['adoption']['publishable'] is True


def test_verify_original_accepts_ocr_asset_locator(client):
    p = project(client)
    rule, sid, file_id = _rule_with_source(client, p)
    page = db.one('SELECT * FROM pages WHERE file_id=?', (file_id,))
    sha = 'e' * 64
    db.execute("UPDATE sources SET method='windows_ocr',page_id=?,locator=? WHERE id=?",
               (page['id'], json.dumps({'kind': 'windows_ocr', 'asset_sha256': sha}), sid))
    db.execute('UPDATE pages SET images=? WHERE id=?',
               (json.dumps([{'sha256': sha}]), page['id']))
    current = _entry(client, p, rule['id'])
    response = client.post(f'/api/v1/rules/{rule["id"]}/verify-original', json={
        'edit_revision': current['edit_revision'], 'image_sha256': sha,
        'quote': rule['statement'], 'original_compared': True,
        'reason': '对照原图逐字核对该句，与图像文字一致。'})
    assert response.status_code == 200, response.text
    assert response.json()['rule_state'] == 'reference_only'
    assert db.one('SELECT method FROM sources WHERE id=(SELECT source_id FROM rules WHERE id=?)', (rule['id'],))['method'] == 'manual'
