"""Explicit repository provenance; unknown legacy bindings stay unknown."""
from . import db
from .writing_agent.common import owned, fail

KINDS = {'unknown', 'working_directory', 'git_commit', 'frozen_copy', 'imported_package'}


def get(pid, binding_id, snapshot=None):
    binding = owned('repository', binding_id, pid)
    row = db.one('SELECT * FROM project_source_metadata WHERE binding_id=? AND project_id=?', (binding_id, pid))
    value = dict(row) if row else {'binding_id': binding_id, 'project_id': pid,
        'source_kind': 'unknown', 'origin_root': '', 'copied_from': '', 'copied_at': None}
    value['bound_root'] = binding['root_path_local']
    value['scope_revision'] = binding['scope_revision']
    value['egress_policy'] = binding['egress_policy']
    if snapshot:
        value.update(snapshot_id=snapshot['id'], captured_at=snapshot['created_at'],
                     capture_mode=snapshot['mode'], head_commit=snapshot.get('head_commit'))
        if value['source_kind']=='git_commit' and snapshot['mode']!='git_commit':
            value['declared_source_kind']='git_commit';value['source_kind']='unknown'
            value['provenance_notice']='本快照按工作目录采集；来源声明为Git提交。请填写提交引用并创建新的提交快照。'
        elif value['source_kind']=='unknown' and snapshot['mode']=='git_commit':
            value['source_kind']='git_commit'
    value['requires_source_confirmation'] = value['source_kind'] == 'unknown'
    return value


@db.atomic
def set_identity(pid, binding_id, body, *, initial=False):
    binding = owned('repository', binding_id, pid)
    allowed = {'source_kind', 'origin_root', 'copied_from', 'copied_at'}
    if set(body) - allowed or body.get('source_kind') not in KINDS:
        fail('INVALID_SOURCE_IDENTITY', '来源类型或字段无效')
    for key in ('origin_root', 'copied_from', 'copied_at'):
        if body.get(key) is not None and (not isinstance(body[key], str) or len(body[key]) > 2000):
            fail('INVALID_SOURCE_IDENTITY', '来源说明过长或类型无效')
    previous=db.one('SELECT * FROM project_source_metadata WHERE binding_id=? AND project_id=?',(binding_id,pid))
    next_values={'source_kind':body['source_kind'],'origin_root':body.get('origin_root') or binding['root_path_local'],
                 'copied_from':body.get('copied_from') or '','copied_at':body.get('copied_at')}
    changed=not initial and (not previous or any(previous[key]!=value for key,value in next_values.items()))
    if changed:
        db.execute('UPDATE repository_bindings SET scope_revision=scope_revision+1 WHERE id=? AND project_id=?',(binding_id,pid))
    db.execute('INSERT INTO project_source_metadata VALUES(?,?,?,?,?,?,?) ON CONFLICT(binding_id) DO UPDATE SET '
               'source_kind=excluded.source_kind,origin_root=excluded.origin_root,copied_from=excluded.copied_from,'
               'copied_at=excluded.copied_at,updated_at=excluded.updated_at',
               (binding_id,pid,next_values['source_kind'],next_values['origin_root'],
                next_values['copied_from'],next_values['copied_at'],db.now()))
    if changed:
        from .writing_agent.impact import changed as invalidate
        invalidate(pid,'repository',binding_id,'项目来源声明已变化，请核对来源身份与引用范围')
    return get(pid, binding_id)
