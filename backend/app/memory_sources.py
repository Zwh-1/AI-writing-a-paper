"""Compact per-call input catalogs; never classify declarations as actual reads."""
from . import db,security,resource_refs
from .memory_store import command_hash

VERSION='memory.sources.v1'


def record(task,manifest):
    from .memory_episodes import captures
    if not captures(task):return
    live=db.one('SELECT project_id,status FROM tasks WHERE id=?',(task['id'],))
    if not live or live['project_id']!=task['project_id'] or live['status']!='running':return
    pid=task['project_id'];refs={}
    for field in ('source_refs','resource_refs','knowledge_refs','product_refs'):
        for ref in manifest.get(field,[]) or []:
            if isinstance(ref,dict) and {'type','id','version'}<=set(ref):
                clean={key:ref[key] for key in ('type','id','version')};clean['project_id']=pid
                refs[(clean['type'],clean['id'])]=clean
    value={'schema':VERSION,'resource_refs':list(refs.values()),'scope':'declared_inputs_not_read_or_applied'}
    for field in ('file_ids','source_ids','evidence_versions','knowledge_unit_versions','reference_versions','related_revisions'):
        if field in manifest:value[field]=manifest[field]
    key='memory_source_protocol:'+task['id']
    with db.transaction():
        if db.setting(key,None) is None:
            legacy=[row['id'] for row in db.rows('SELECT id FROM generation_runs WHERE task_id=?',(task['id'],))]
            db.set_setting(key,{'schema':VERSION,'project_id':pid,'legacy_run_ids':legacy})
        from .context_receipts import save
        save(task,str(manifest.get('writing_stage') or manifest.get('stage') or task['kind']),'memory_source_inputs',value,scope_key=command_hash(value))


def inputs(task):
    protocol=db.setting('memory_source_protocol:'+task['id'],None)
    if not protocol or protocol.get('schema')!=VERSION or protocol.get('project_id')!=task['project_id']:return [],None
    manifests=[]
    for row in db.rows("SELECT result_blob FROM ai_context_receipts WHERE project_id=? AND task_id=? AND kind='memory_source_inputs' ORDER BY created_at,id",(task['project_id'],task['id'])):
        manifests.append(db.loads(security.read_blob(row['result_blob']).decode()))
    return manifests,protocol['legacy_run_ids']
