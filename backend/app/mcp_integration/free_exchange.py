"""Free storage/team adapters with explicit versions and no silent writes."""
import hashlib
import json
import os
from .. import db, security, resource_refs, credential_service
from .contracts import fail, digest
from .free_sources import original, fetch
from .free_research import project_scope


def execute(pid, identity, args, config):
    if identity in ('M45', 'M47') or identity in ('M46', 'M48') and args.get('intent'):
        candidates = db.rows("SELECT i.*,c.request_json FROM mcp_write_intents i JOIN mcp_calls c ON c.intent_id=i.id WHERE i.project_id=? AND i.state='approved' AND i.expires_at>? AND c.state='sending'", (pid, db.now()))
        intent = next((r for r in candidates if db.loads(r['target_json'], {}).get('arguments') == args and db.loads(r['request_json'], {}).get('operation', {}).get('name') == 'free_' + identity.lower()), None)
        if not intent: fail('WRITE_APPROVAL_REQUIRED', '上传需要当前项目批准的精确写入意图', 403)
        target = db.loads(intent['target_json'], {})
        if target.get('arguments') != args: fail('INTENT_TARGET_MISMATCH', '上传参数与写入意图不匹配', 403)
    if identity in ('M45', 'M47'):
        url = config.get('url')
        if not url: fail('PROVIDER_CONFIG_REQUIRED', '请配置免费的WebDAV目标及访问凭据', 409)
        scope = args.get('target_scope', args.get('storage_scope'))
        if scope != config.get('storage_scope'): fail('SCOPE_DENIED', '存储目标未获批准', 403)
        if identity == 'M45':
            from .free_compute import export_bytes
            _, raw = export_bytes(pid, args['export_ref']); encrypted = False
        else:
            _, raw = original(pid, args['backup_bundle_ref'])
            key_name = f'mcp-storage-key:{pid}'
            key = credential_service.read_secret(key_name)
            if not key: fail('ENCRYPTION_KEY_REQUIRED', '先通过专用凭据接口保存32字节base64备份密钥', 409)
            import base64
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            try: secret = base64.b64decode(key, validate=True); assert len(secret) == 32
            except (ValueError, AssertionError): fail('INVALID_ENCRYPTION_KEY', '备份密钥须为32字节base64')
            nonce = os.urandom(12); aad = ('yantai-mcp-backup-v1:' + pid).encode()
            raw = b'YANTAI-MCP-BACKUP-1\0' + nonce + AESGCM(secret).encrypt(nonce, raw, aad); encrypted = True
        headers = {'If-Match': args.get('expected_remote_version', args.get('etag'))} if args.get('expected_remote_version', args.get('etag')) else {'If-None-Match': '*'}
        _, response = fetch(url, config, method='PUT', content=raw, headers=headers, secret_key=f'mcp-provider:{pid}:{identity}')
        receipt = {'provider': 'WebDAV', 'url': url, 'etag': response.get('etag'), 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), 'sent_at': db.now(), 'price': '0'}
        if identity == 'M45': return {'remote_id': url, 'url': url, 'version': response.get('etag', receipt['sha256']), 'sha256': receipt['sha256'], 'receipt': receipt}
        return {'remote_version': response.get('etag', receipt['sha256']), 'manifest': {'ciphertext_sha256': receipt['sha256'], 'format': 'YANTAI-MCP-BACKUP-1', 'origin_project_id': pid}, 'encrypted': encrypted, 'receipt': receipt}
    if identity == 'M46':
        project_scope(pid, args['discussion_scope'])
        if args.get('intent'):
            operation = args['intent']
            from .. import synchronization
            if not isinstance(operation, dict) or not operation.get('operation_id') or not operation.get('section_id'):
                fail('INVALID_CHANGE_CANDIDATE', '协作写入需要operation_id、section_id和正文版本')
            result = synchronization.apply_operation(pid, 'mcp-free', operation)
            return {'discussions': [], 'change_candidates': [{'operation_id': operation['operation_id'], 'applied': result.get('status_code') == 200, 'result': result}],
                    'identity_map': {'project_id': pid, 'actor': 'mcp-free'}, 'conflicts': [result] if result.get('status_code') == 409 else []}
        from ..research_records import list_records
        rows = list_records(pid, 'comment', limit=100)
        for row in rows: resource_refs.validate(pid, [resource_refs.make(pid, 'comment', row['id'])], remote=True)
        return {'discussions': rows, 'change_candidates': [], 'identity_map': {'project_id': pid}, 'conflicts': []}
    if identity == 'M48':
        project_scope(pid, args['external_board_scope'])
        if args.get('intent'):
            command = args['intent']
            if not isinstance(command, dict) or not isinstance(command.get('text'), str) or not command['text'].strip():
                fail('INVALID_TASK_CANDIDATE', '待办写入需要明确文本')
            task_id = db.uid(); section_id = command.get('section_id')
            if section_id and security.require_section(section_id)['project_id'] != pid: fail('SOURCE_PROJECT_MISMATCH', '章节不属于当前项目', 403)
            due = command.get('due_date', args.get('due_date', ''))
            if due:
                from datetime import date
                try: date.fromisoformat(due)
                except (ValueError, TypeError): fail('INVALID_DUE_DATE', '截止日期须为YYYY-MM-DD')
            if command.get('status', 'open') not in ('open', 'done'): fail('INVALID_TASK_STATUS', '待办状态须为open或done')
            external_id = 'yantai:' + pid + ':' + task_id
            with db.transaction():
                db.execute('INSERT INTO mentor_tasks VALUES(?,?,?,?,?,?,?)', (task_id, pid, section_id, command['text'][:20000], command.get('status', 'open'), '', db.now()))
                db.execute('INSERT INTO mcp_task_relations VALUES(?,?,?,?,?,?)', (db.uid(), pid, task_id, external_id, due, db.now()))
            return {'tasks': [{'id': task_id, 'project_id': pid, 'section_id': section_id, 'comment': command['text'], 'status': command.get('status', 'open'), 'due_date': due}],
                    'relations': [{'local_id': task_id, 'external_id': 'yantai:' + pid + ':' + task_id}], 'conflicts': []}
        rows = db.rows("SELECT t.*,COALESCE(r.due_date,'') due_date FROM mentor_tasks t LEFT JOIN mcp_task_relations r ON r.mentor_task_id=t.id AND r.project_id=t.project_id WHERE t.project_id=? ORDER BY t.created_at DESC LIMIT 100", (pid,))
        ref = args.get('mentor_task_ref', {})
        if ref.get('id'): rows = [r for r in rows if r['id'] == ref['id']]
        return {'tasks': rows, 'relations': [{'local_id': r['id'], 'external_id': 'yantai:' + pid + ':' + r['id']} for r in rows], 'conflicts': []}
    if identity == 'M49':
        reference = args['automation_task_ref']; tid = reference.get('id')
        task = db.one('SELECT * FROM tasks WHERE project_id=? AND id=?', (pid, tid))
        if not task: fail('NOT_FOUND', '自动流程任务不属于项目', 404)
        from .executor import get
        calls = [get(pid, r['id'], False) for r in db.rows('SELECT id FROM mcp_calls WHERE project_id=? AND task_id=?', (pid, tid))]
        return {'calls': calls, 'coverage': {'task_id': tid, 'observed_calls': len(calls), 'frozen_snapshot': bool(db.one('SELECT task_id FROM mcp_task_snapshots WHERE task_id=?', (tid,)))},
                'failures': [{'id': c['id'], 'code': c['error_code']} for c in calls if c['error_code']], 'unresolved': [c['id'] for c in calls if c['state'] not in ('completed', 'failed_known', 'cancelled_before_send')]}
    fail('PROVIDER_UNSUPPORTED', '免费互通业务未注册')


def decrypt_backup(pid, ref, origin_project_id=None):
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    _, ciphertext = original(pid, ref)
    header = b'YANTAI-MCP-BACKUP-1\0'
    if not ciphertext.startswith(header) or len(ciphertext) < len(header) + 28: fail('BACKUP_FORMAT_INVALID', '不是本接口的加密备份')
    key = credential_service.read_secret(f'mcp-storage-key:{pid}')
    if not key: fail('ENCRYPTION_KEY_REQUIRED', '先保存原备份密钥', 409)
    try:
        secret = base64.b64decode(key, validate=True)
        nonce = ciphertext[len(header):len(header)+12]
        aad = ('yantai-mcp-backup-v1:' + (origin_project_id or pid)).encode()
        return AESGCM(secret).decrypt(nonce, ciphertext[len(header)+12:], aad)
    except Exception: fail('BACKUP_DECRYPT_FAILED', '密钥、原项目ID或密文完整性不匹配；未恢复任何数据', 409)
