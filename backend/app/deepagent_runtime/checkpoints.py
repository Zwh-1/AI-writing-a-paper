import base64,sqlite3,tempfile,zlib,time
from contextlib import closing
from pathlib import Path
from .. import db,security
from . import journal
from .contracts import ResearchStop

MAGIC=b'DAZ1'

def decode_image(data,maximum):
    if data.startswith(b'{'):
        from .checkpoint_storage import load
        import hashlib
        return load(hashlib.sha256(data).hexdigest(),maximum)
    if data.startswith(MAGIC):
        stream=zlib.decompressobj()
        try:raw=stream.decompress(data[len(MAGIC):],maximum+1)
        except zlib.error as error:raise ResearchStop('failed','研究检查点压缩内容损坏') from error
        if len(raw)>maximum or stream.unconsumed_tail or not stream.eof or stream.unused_data:raise ResearchStop('limited','研究检查点解压大小或格式不合格')
        return raw
    return data

def validate_image(data,maximum):
    data=decode_image(data,maximum)
    if len(data)>maximum or not data.startswith(b'SQLite format 3\x00'):raise ResearchStop('limited','研究检查点大小或格式不合格')
    with tempfile.TemporaryDirectory(prefix='research-image-') as folder:
        path=Path(folder)/'image.sqlite3';path.write_bytes(data)
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as conn:
            conn.enable_load_extension(False)
            conn.execute('PRAGMA trusted_schema=OFF')
            if conn.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ResearchStop('failed','研究检查点损坏')
            schema=conn.execute("SELECT type,name,tbl_name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
            tables={r[1] for r in schema if r[0]=='table'}
            if not {'checkpoints','writes'}<=tables or tables-{'checkpoints','writes','checkpoint_migrations'} or any(r[0] in ('trigger','view') for r in schema):raise ResearchStop('failed','研究检查点结构与固定SDK不兼容')
            expected={'checkpoints':{'thread_id','checkpoint_ns','checkpoint_id','parent_checkpoint_id','type','checkpoint','metadata'},'writes':{'thread_id','checkpoint_ns','checkpoint_id','task_id','task_path','idx','channel','type','value'}}
            for table,columns in expected.items():
                if {r[1] for r in conn.execute('PRAGMA table_info('+table+')')}!=columns:raise ResearchStop('failed','研究检查点字段与固定SDK不兼容')

def commit(task,run,payload,policy):
    started=time.perf_counter();transport=base64.b64decode(payload['image'],validate=True)
    data=decode_image(transport,policy['checkpoint_snapshot_bytes']);validate_image(data,policy['checkpoint_snapshot_bytes'])
    from . import checkpoint_storage
    chunked=policy.get('version')=='research.policy.v3'
    if chunked:
        allowed={run.get(key) for key in ('source_manifest_blob','question_manifest_blob','policy_blob','result_blob') if run.get(key)}
        for table,column in (('deepagent_operations','result_blob'),('deepagent_artifacts','content_blob')):
            allowed.update(row[column] for row in db.rows('SELECT '+column+' FROM '+table+' WHERE run_id=?',(run['id'],)) if row[column])
        source_manifest=payload.get('_host_manifest') or {}
        for identity in source_manifest.get('evidence_versions',{}):
            row=db.one('SELECT payload_hash FROM evidence_items WHERE id=? AND project_id=?',(identity,task['project_id']))
            if row:allowed.add(row['payload_hash'])
        ref,chunk_manifest=checkpoint_storage.save(data,allowed)
        stored=security.read_blob(ref)
    else:stored=transport if transport.startswith(MAGIC) else MAGIC+zlib.compress(data,3)
    metrics=db.loads(db.one('SELECT metrics_json FROM deepagent_runs WHERE id=?',(run['id'],))['metrics_json'],{})
    metrics.update(checkpoint_raw_bytes=len(data),checkpoint_transport_bytes=len(transport),checkpoint_stored_bytes=len(stored),checkpoint_validation_seconds=time.perf_counter()-started,
        checkpoint_snapshot_seconds=payload.get('snapshot_seconds'),checkpoint_encoding='sqlite.chunks.v1' if chunked else 'sqlite.zlib.v1',
        checkpoint_capacity_fraction=round(len(data)/policy['checkpoint_snapshot_bytes'],4),
        checkpoint_capacity_warning=len(data)>policy['checkpoint_snapshot_bytes']*.75)
    with db.transaction():
        current=journal.fence(task,run)
        if payload['previous_sequence']!=current['checkpoint_sequence']:raise ResearchStop('stale','检查点顺序冲突')
        if db.one("SELECT id FROM deepagent_operations WHERE run_id=? AND state IN ('sending','running','outcome_unknown','awaiting_input')",(run['id'],)):raise ResearchStop('outcome_unknown','外部操作尚未完成，不能提交检查点')
        if not chunked:ref=security.put_blob(stored)
        sequence=current['checkpoint_sequence']+1;segment=current['resume_segment']+1
        manifest=journal.blob(payload['_host_manifest']) if '_host_manifest' in payload else current['source_manifest_blob']
        db.execute('UPDATE deepagent_runs SET checkpoint_blob=?,checkpoint_id=?,checkpoint_sequence=?,resume_segment=?,source_manifest_blob=?,metrics_json=?,updated_at=? WHERE id=?',
            (ref,payload['checkpoint_id'],sequence,segment,manifest,db.dumps(metrics),db.now(),run['id']))
    run.update(checkpoint_blob=ref,checkpoint_sequence=sequence,resume_segment=segment,source_manifest_blob=manifest)
    return {'sequence':sequence,'resume_segment':segment}
