"""Project/subject grants and idempotent commands for external MCP clients."""
import base64
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from .. import db, security, tasks, resource_refs
from .contracts import fail, canonical, digest

PRINCIPAL = ContextVar('mcp_server_principal', default=None)
PERMISSIONS = {'tasks:create', 'tasks:cancel', 'manuscript:propose', 'exports:read', 'storage:write'}
SAFE_TASKS = {'M04', 'M05', 'M28', 'M29', 'M34', 'M38', 'M42', 'M43', 'M53'}


def create_grant(pid, body):
    security.require_project(pid)
    if set(body) - {'subject', 'permissions', 'expires_hours'}: fail('INVALID_GRANT', '授权字段无效')
    subject = body.get('subject'); permissions = body.get('permissions', [])
    if not isinstance(subject, str) or not 1 <= len(subject.strip()) <= 120 or not isinstance(permissions, list) or set(permissions) - PERMISSIONS: fail('INVALID_GRANT', '主体或权限范围无效')
    hours = body.get('expires_hours', 24)
    if type(hours) is not int or not 1 <= hours <= 720: fail('INVALID_GRANT', '授权时效为1至720小时')
    key = db.uid(); token = secrets.token_urlsafe(40)
    expires = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    db.execute('INSERT INTO mcp_server_grants VALUES(?,?,?,?,?,?,?,?)', (key, pid, subject.strip(), hashlib.sha256(token.encode()).hexdigest(), canonical(sorted(set(permissions))), expires, 0, db.now()))
    db.audit(pid, 'mcp_external_grant_created', {'id': key, 'subject': subject, 'permissions': permissions})
    return {'id': key, 'subject': subject, 'permissions': permissions, 'expires_at': expires, 'token': token, 'token_displayed_once': True}


def by_token(pid, token):
    row = db.one('SELECT * FROM mcp_server_grants WHERE token_hash=? AND project_id=?', (hashlib.sha256(token.encode()).hexdigest(), pid))
    if not row or row['revoked'] or row['expires_at'] <= db.now(): fail('AUTH_REQUIRED', '授权已过期或撤销', 401)
    return row


def require(pid, permission):
    current = PRINCIPAL.get()
    if not current or current.get('project_id') != pid: fail('SERVER_SCOPE_DENIED', '此连接未获得当前项目写入/导出权限', 403)
    row = db.one('SELECT * FROM mcp_server_grants WHERE id=? AND project_id=?', (current['id'], pid))
    if not row or row['revoked'] or row['expires_at'] <= db.now() or permission not in db.loads(row['permissions_json'], []): fail('SERVER_SCOPE_DENIED', '授权不含此操作或已撤销', 403)
    return row


def command(pid, permission, key, body, action):
    if not isinstance(key, str) or not 1 <= len(key) <= 160: fail('INVALID_REQUEST_KEY', '操作需要稳定幂等键')
    with db.transaction():
        grant = require(pid, permission); stamp = digest([permission, body])
        prior = db.one('SELECT * FROM mcp_server_requests WHERE project_id=? AND grant_id=? AND logical_key=?', (pid, grant['id'], key))
        if prior:
            if prior['request_hash'] != stamp: fail('IDEMPOTENCY_CONFLICT', '同键不能改变命令参数', 409)
            return db.loads(prior['result_json'], {})
        value = action()
        db.execute('INSERT INTO mcp_server_requests VALUES(?,?,?,?,?,?,?)', (db.uid(), pid, grant['id'], key, stamp, canonical(value), db.now()))
        db.audit(pid, 'mcp_external_command', {'subject': grant['subject'], 'permission': permission, 'request_key': key})
        return value


def register(server, pid):
    from mcp.types import ToolAnnotations
    writing = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
    reading = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

    @server.tool(annotations=writing)
    def create_backend_task(business_id: str, arguments: dict, request_key: str) -> dict[str, object]:
        """S06：以明确免费能力和参数创建后台任务，返回稳定任务ID；不启动付费模型。"""
        if business_id not in SAFE_TASKS: fail('TASK_KIND_DENIED', '只允许登记的免费解析、计算、渲染和验证任务', 403)
        from .providers import profile
        if profile(pid, business_id)['mode'] != 'free': fail('DEMO_TASK_DENIED', 'Demo不能充当真实计算任务', 403)
        from .adapters import CONTRACTS
        from .contracts import validate_arguments
        validate_arguments(CONTRACTS[business_id]['input_schema'], arguments)
        from .domains import collect_refs
        collect_refs(pid, arguments)
        return command(pid, 'tasks:create', request_key, [business_id, arguments], lambda: tasks.enqueue(pid, 'mcp_free_operation', {'business_id': business_id, 'arguments': arguments}, key='external-mcp:' + digest([require(pid, 'tasks:create')['id'], request_key])))

    @server.tool(annotations=writing)
    def propose_manuscript_edit(section_id: str, base_revision_id: str, operations: list[dict], request_key: str) -> dict[str, object]:
        """S07：保存带基础版本的正文编辑候选；采用在工作台进行并检查锁定段落。"""
        def propose():
            from ..assistant_context import section, proposed_document
            from ..research_records import save
            row, current, document, _, permission = section(pid, section_id, base_revision_id)
            proposed_document(document, operations)
            ref = resource_refs.make(pid, 'revision', base_revision_id)
            resource_refs.validate(pid, [ref], remote=True)
            result = save(pid, 'proposal', {'operations': operations, 'base_revision_id': base_revision_id, 'permission_stamp': permission, 'source_refs': [ref], 'origin': 'mcp_external'}, owner=section_id)
            return {'proposal_id': result['id'], 'revision': result['revision'], 'adopted': False}
        return command(pid, 'manuscript:propose', request_key, [section_id, base_revision_id, operations], propose)

    @server.tool(annotations=writing)
    def cancel_backend_task(task_id: str, request_key: str) -> dict[str, object]:
        """S08：取消本项目任务，保留发送后未知状态，不把取消请求当作远端已停止。"""
        def cancel():
            task = db.one('SELECT * FROM tasks WHERE id=? AND project_id=?', (task_id, pid))
            if not task: fail('NOT_FOUND', '任务不属于当前项目', 404)
            from .executor import cancel as cancel_call
            calls = db.rows('SELECT id FROM mcp_calls WHERE project_id=? AND task_id=?', (pid, task_id))
            for row in calls: cancel_call(pid, row['id'])
            db.execute('UPDATE tasks SET cancel_requested=1,updated_at=? WHERE id=?', (db.now(), task_id))
            return {'task_id': task_id, 'cancel_requested': True, 'status': task['status'], 'remote_effect': 'see_call_receipts'}
        return command(pid, 'tasks:cancel', request_key, [task_id], cancel)

    @server.tool(annotations=reading)
    def read_export_chunk(export_id: str, expected_sha256: str, offset: int = 0, length: int = 262144) -> dict[str, object]:
        """S08：读取当前项目就绪导出的有界文件块，每块复核授权和哈希。"""
        require(pid, 'exports:read')
        if type(offset) is not int or offset < 0 or type(length) is not int or not 1 <= length <= 262144: fail('INVALID_RANGE', '下载块范围无效')
        row = db.one("SELECT * FROM exports WHERE project_id=? AND id=? AND status='ready'", (pid, export_id))
        if not row: fail('EXPORT_NOT_READY', '导出文件尚未就绪', 409)
        manifest = db.loads(row['manifest'], {})
        resource_refs.validate(pid, manifest.get('source_refs', []), remote=True)
        from ..config import DATA
        path = (DATA/'exports'/row['filename']).resolve()
        if not path.is_relative_to((DATA/'exports').resolve()) or not path.is_file(): fail('EXPORT_NOT_READY', '导出文件不存在', 409)
        with path.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
            if sha != expected_sha256: fail('REVISION_CONFLICT', '导出哈希不匹配', 409)
            stream.seek(offset); raw = stream.read(length)
        return {'export_id': export_id, 'filename': path.name, 'sha256': sha, 'offset': offset, 'total_bytes': path.stat().st_size, 'content_base64': base64.b64encode(raw).decode(), 'eof': offset + len(raw) >= path.stat().st_size}
