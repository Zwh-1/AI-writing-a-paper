"""Build shared content independently; publish one complete map atomically."""
import time
from pathlib import Path
from fastapi import HTTPException
from filelock import FileLock,Timeout
from . import db,security
from .writing_agent.common import owned,digest


@db.read_session()
def build(pid,snapshot_id):
    from . import project_map as mapping
    from .project_retrieval import ensure,config
    snapshot=owned('snapshot',snapshot_id,pid)
    if snapshot['state']!='ready':raise HTTPException(409,{'code':'SNAPSHOT_UNSTABLE','message':'代码快照尚未就绪，不能建立项目地图'})
    old=db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?',(snapshot_id,))
    if db.transaction_active():
        if old and old['status']=='ready' and old['map_version']==mapping.VERSION:
            if config(pid)['mode']!='legacy':ensure(pid,snapshot_id)
            return {'snapshot_id':snapshot_id,'status':'ready','reused':True,'files':old['file_count'],'indexed_contents':old['indexed_content_count']}
        raise HTTPException(409,{'code':'INDEX_NOT_READY','snapshot_id':snapshot_id,
            'message':'请先在预览事务外建立项目地图，原始快照已保留。'})
    folder=Path(db.DB_PATH).resolve().parent/'tmp'/'project-index-locks';folder.mkdir(parents=True,exist_ok=True)
    try:
        with FileLock(str(folder/(snapshot_id+'.map.lock')),timeout=615):
            from .writing_agent.code_index import ensure_snapshot as navigation
            from .writing_agent.repository import snapshot_text
            navigation(pid,snapshot_id)
            old=db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?',(snapshot_id,))
            if old and old['status']=='ready' and old['map_version']==mapping.VERSION:
                if config(pid)['mode']!='legacy':ensure(pid,snapshot_id)
                return {'snapshot_id':snapshot_id,'status':'ready','reused':True,'files':old['file_count'],'indexed_contents':old['indexed_content_count']}
            started=time.perf_counter();content_count=0;indexed=[]
            files=db.rows('SELECT relative_path,blob_sha256,encoding FROM repository_snapshot_files WHERE snapshot_id=? ORDER BY relative_path',(snapshot_id,))
            for number,row in enumerate(files,1):
                path=row['relative_path']
                if not mapping._allowed(path):continue
                content=db.one('SELECT id,preview,line_count FROM project_map_contents WHERE sha256=?',(row['blob_sha256'],))
                if not content:
                    text=snapshot_text(row);preview=mapping._preview(text);line_count=len(text.splitlines())
                    with db.transaction() as connection:
                        content=db.one('SELECT id,preview,line_count FROM project_map_contents WHERE sha256=?',(row['blob_sha256'],))
                        if not content:
                            cursor=connection.execute('INSERT INTO project_map_contents(sha256,byte_count,line_count,preview,created_at) VALUES(?,?,?,?,?)',
                                (row['blob_sha256'],security.safe_object(row['blob_sha256']).stat().st_size,line_count,preview,db.now()))
                            content={'id':cursor.lastrowid,'preview':preview,'line_count':line_count}
                            connection.execute('INSERT INTO project_map_fts(rowid,body) VALUES(?,?)',(content['id'],text));content_count+=1
                indexed.append((snapshot_id,path,content['id'],mapping._category(path),mapping._title(path),
                    content['preview'],db.dumps(mapping._symbols(snapshot_id,path)),content['line_count']))
                if number%300==0:
                    from .project_navigation_index import progress_state
                    progress_state(pid,snapshot_id,'建立项目地图',number,len(files))
            prepared=time.perf_counter()
            fingerprint=digest([(row['relative_path'],row['blob_sha256']) for row in files])
            with db.transaction() as connection:
                connection.execute('DELETE FROM project_map_files WHERE snapshot_id=?',(snapshot_id,))
                connection.execute('DELETE FROM project_map_snapshots WHERE snapshot_id=?',(snapshot_id,))
                connection.execute('INSERT INTO project_map_snapshots VALUES(?,?,?,?,?,?,?,?,?)',
                    (snapshot_id,pid,snapshot['binding_id'],mapping.VERSION,'ready',fingerprint,len(indexed),content_count,db.now()))
                connection.executemany('INSERT INTO project_map_files VALUES(?,?,?,?,?,?,?,?)',indexed)
            profile={'prepare':round((prepared-started)*1000,3),'atomic_publish':round((time.perf_counter()-prepared)*1000,3)}
            if config(pid)['mode']!='legacy':ensure(pid,snapshot_id)
            return {'snapshot_id':snapshot_id,'status':'ready','reused':False,'files':len(indexed),
                'indexed_contents':content_count,'timings_ms':profile}
    except Timeout as error:
        raise HTTPException(409,{'code':'INDEX_NOT_READY','snapshot_id':snapshot_id,'message':'此快照的项目地图正在建立，完成后可继续'}) from error
