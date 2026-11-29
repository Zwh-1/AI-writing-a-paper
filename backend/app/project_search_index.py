"""Resumable content indexing with short per-file write transactions."""
import time
from pathlib import Path

from fastapi import HTTPException
from filelock import FileLock,Timeout

from . import db
from .source_ranges import chunks
from .writing_agent.common import owned,digest


def fingerprint(map_state,content_version):
    return digest([map_state['fingerprint'],map_state['map_version'],content_version])


@db.read_session()
def build(pid,snapshot_id):
    from .project_retrieval import VERSION,CONTENT_VERSION,tokens
    snapshot=owned('snapshot',snapshot_id,pid)
    if snapshot['state']!='ready':raise HTTPException(409,{'code':'SNAPSHOT_UNSTABLE','message':'代码快照尚未就绪'})
    if db.transaction_active():
        raise HTTPException(409,{'code':'INDEX_NOT_READY','snapshot_id':snapshot_id,
            'message':'持久检索索引需要在预览事务外建立，原文已保留。',
            'next_action':'先建立或核对检索索引，再从原准备阶段继续'})
    folder=Path(db.DB_PATH).resolve().parent/'tmp'/'project-index-locks';folder.mkdir(parents=True,exist_ok=True)
    try:
        with FileLock(str(folder/(snapshot_id+'.search.lock')),timeout=615):
            map_state=db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?',(snapshot_id,))
            if not map_state or map_state['status']!='ready':
                raise HTTPException(409,{'code':'INDEX_NOT_READY','message':'请先建立此快照的项目地图','snapshot_id':snapshot_id})
            expected=fingerprint(map_state,CONTENT_VERSION)
            current=db.one('SELECT * FROM project_retrieval_indexes WHERE snapshot_id=?',(snapshot_id,))
            if current and current['status']=='ready' and current['index_version']==VERSION and current['fingerprint']==expected:
                return {**current,'reused':True}
            files=db.rows('SELECT f.*,m.category,m.title,m.summary FROM repository_snapshot_files f '
                'JOIN project_map_files m ON m.snapshot_id=f.snapshot_id AND m.relative_path=f.relative_path '
                'WHERE f.snapshot_id=? ORDER BY f.relative_path',(snapshot_id,))
            begin=time.perf_counter();new_contents=0;unit_count=0;diagnostics=[];max_write_ms=0
            db.execute('INSERT INTO project_retrieval_indexes VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(snapshot_id) DO UPDATE SET '
                'status=excluded.status,index_version=excluded.index_version,fingerprint=excluded.fingerprint,'
                'diagnostics_json=excluded.diagnostics_json,updated_at=excluded.updated_at',
                (snapshot_id,pid,VERSION,'building',expected,0,0,0,
                 db.dumps({'phase':'建立持久全文索引','current':0,'total':len(files)}),db.now()))
            for position,row in enumerate(files,1):
                content=db.one('SELECT * FROM project_search_contents WHERE sha256=? AND index_version=?',
                    (row['blob_sha256'],CONTENT_VERSION))
                prepared=[];text=None
                if not content:
                    from .writing_agent.repository import snapshot_text
                    text=snapshot_text(row)
                    prepared=[(span,' '.join(tokens(text[span['char_start']:span['char_end']]))) for span in chunks(text)]
                symbols=db.rows("SELECT symbol FROM code_units WHERE snapshot_id=? AND relative_path=? AND kind!='file' ORDER BY line_start",
                    (snapshot_id,row['relative_path']))
                metadata=' '.join([row['relative_path'],row['title'],row['category'],*[unit['symbol'] for unit in symbols]])
                metadata_hash=digest(metadata);metadata_terms=' '.join(tokens(metadata))
                started=time.perf_counter()
                with db.transaction() as connection:
                    # Another snapshot may have published the same content
                    # while tokenization ran without holding a write lock.
                    content=db.one('SELECT * FROM project_search_contents WHERE sha256=? AND index_version=?',
                        (row['blob_sha256'],CONTENT_VERSION))
                    if not content:
                        cursor=connection.execute('INSERT INTO project_search_contents(sha256,index_version,line_count,character_count) VALUES(?,?,?,?)',
                            (row['blob_sha256'],CONTENT_VERSION,len(text.splitlines()),len(text)))
                        content={'id':cursor.lastrowid}
                        for span,terms in prepared:
                            cursor=connection.execute('INSERT INTO project_search_units(content_id,line_start,line_end,char_start,char_end,byte_count,complete_lines) '
                                'VALUES(?,?,?,?,?,?,?)',(content['id'],span['line_start'],span['line_end'],span['char_start'],
                                    span['char_end'],span['byte_count'],int(span['complete_lines'])))
                            connection.execute('INSERT INTO project_search_fts(rowid,terms) VALUES(?,?)',(cursor.lastrowid,terms))
                        new_contents+=1
                    count=connection.execute('SELECT COUNT(*) FROM project_search_units WHERE content_id=?',(content['id'],)).fetchone()[0]
                    unit_count+=count
                    old=db.one('SELECT * FROM project_search_files WHERE snapshot_id=? AND relative_path=?',(snapshot_id,row['relative_path']))
                    if old and (old['metadata_hash']!=metadata_hash or old['content_id']!=content['id']):
                        connection.execute('DELETE FROM project_search_files WHERE id=?',(old['id'],));old=None
                    if not old:
                        cursor=connection.execute('INSERT INTO project_search_files(snapshot_id,relative_path,content_id,category,metadata_hash) VALUES(?,?,?,?,?)',
                            (snapshot_id,row['relative_path'],content['id'],row['category'],metadata_hash))
                        connection.execute('INSERT INTO project_search_paths_fts(rowid,terms) VALUES(?,?)',(cursor.lastrowid,metadata_terms))
                    if position%25==0:
                        connection.execute('UPDATE project_retrieval_indexes SET file_count=?,unit_count=?,new_content_count=?,diagnostics_json=?,updated_at=? WHERE snapshot_id=?',
                            (position,unit_count,new_contents,db.dumps({'phase':'建立持久全文索引','current':position,'total':len(files)}),db.now(),snapshot_id))
                max_write_ms=max(max_write_ms,(time.perf_counter()-started)*1000)
                if row['parse_state'] not in {'syntax_indexed','ast_indexed'}:
                    diagnostics.append({'path':row['relative_path'],'code':'STRUCTURE_PARTIAL','parse_state':row['parse_state'],
                        'reason':'词法检索可用；静态关系能力有限'})
            current_map=db.one('SELECT * FROM project_map_snapshots WHERE snapshot_id=?',(snapshot_id,))
            if fingerprint(current_map,CONTENT_VERSION)!=expected:
                raise HTTPException(409,{'code':'INDEX_NOT_READY','message':'项目地图版本在建立期间变化，原始内容与已建立索引继续保留，请继续核对'})
            summary={'gaps':diagnostics,'timings_ms':{'content_index_total':round((time.perf_counter()-begin)*1000,3),
                'max_file_write_transaction':round(max_write_ms,3)}}
            db.execute("UPDATE project_retrieval_indexes SET status='ready',file_count=?,unit_count=?,new_content_count=?,diagnostics_json=?,updated_at=? WHERE snapshot_id=?",
                (len(files),unit_count,new_contents,db.dumps(summary),db.now(),snapshot_id))
            return {**db.one('SELECT * FROM project_retrieval_indexes WHERE snapshot_id=?',(snapshot_id,)),'reused':False}
    except Timeout as error:
        raise HTTPException(409,{'code':'INDEX_NOT_READY','message':'相同快照的索引正在建立，原始内容已保留；完成后可继续'}) from error
