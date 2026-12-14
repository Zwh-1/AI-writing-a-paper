"""Prepare navigation outside write transactions, then publish it atomically."""
import json
import re
import shutil
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from filelock import FileLock, Timeout
from fastapi import HTTPException

from . import db
from .project_syntax import python_syntax,brace_syntax,sql_syntax,resolve_import
from .writing_agent.common import owned,digest
from .source_scope import generated_path


def progress_state(pid,sid,phase,current,total,callback=None):
    from .project_retrieval import config,VERSION
    if callback:callback(f'{phase}（{current}/{total}）',current)
    if config(pid)['mode']=='legacy':return
    snapshot=owned('snapshot',sid,pid)
    from .task_transitions import active_owner
    owner=active_owner()
    if owner and owner.get('project_id')==pid:
        task=db.one('SELECT cancel_requested FROM tasks WHERE id=?',(owner['id'],))
        if task and task['cancel_requested']:raise InterruptedError('索引准备已取消，原始快照和已建立内容继续保留')
    packet={'phase':phase,'current':current,'total':total,'semantic_support':'not_granted'}
    db.execute('INSERT INTO project_retrieval_indexes VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(snapshot_id) DO UPDATE SET '
        "status='building',diagnostics_json=excluded.diagnostics_json,updated_at=excluded.updated_at",
        (sid,pid,VERSION,'building',snapshot['manifest_hash'],0,0,0,db.dumps(packet),db.now()))


@db.read_session()
def index_snapshot(pid,sid,progress=None):
    from .writing_agent.code_index import PARSER,PATTERNS
    owned('snapshot',sid,pid)
    from .writing_agent.repository import snapshot_text
    if db.transaction_active():
        previous=db.rows("SELECT parser_version FROM code_units WHERE snapshot_id=? AND kind='file'",(sid,))
        total=db.one('SELECT COUNT(*) AS n FROM repository_snapshot_files WHERE snapshot_id=?',(sid,))['n']
        if len(previous)==total and all(row['parser_version']==PARSER for row in previous):
            return {'files':0,'units':0,'unresolved':0,'reused':True}
        raise HTTPException(409,{'code':'INDEX_NOT_READY','snapshot_id':sid,
            'message':'需要先在预览事务外建立持久导航，原始快照已保留。','next_action':'建立或核对项目索引后继续原任务'})
    folder=Path(db.DB_PATH).resolve().parent/'tmp'/'project-index-locks';folder.mkdir(parents=True,exist_ok=True)
    try:
        with FileLock(str(folder/(sid+'.navigation.lock')),timeout=615):
            files=db.rows('SELECT * FROM repository_snapshot_files WHERE snapshot_id=? ORDER BY relative_path',(sid,))
            previous=db.rows("SELECT parser_version FROM code_units WHERE snapshot_id=? AND kind='file'",(sid,))
            if len(previous)==len(files) and all(row['parser_version']==PARSER for row in previous):
                return {'files':0,'units':0,'unresolved':0,'reused':True}
            started=time.perf_counter();syntax_by_path={};ast_version=''
            base=Path(__file__).resolve().parents[2]
            bundled=next((path for path in (base/'.runtime/browser/node.exe',base/'.runtime/writing-agent/node.exe') if path.is_file()),None)
            node=str(bundled) if bundled else shutil.which('node.exe') or shutil.which('node')
            helper=base/'scripts/writing-agent/parse-typescript.mjs'
            batches=[];batch=[];size=0;configs=[]
            for file in files:
                path=file['relative_path'];suffix=Path(path).suffix
                if generated_path(path):continue
                is_config=Path(path).name=='package.json' or re.search(r'(?:^|/)tsconfig[^/]*\.json$',path)
                if suffix not in {'.ts','.tsx','.js','.jsx','.mjs','.cjs'} and not is_config:continue
                text=snapshot_text(file)
                if is_config:configs.append({'path':path,'text':text})
                if suffix in {'.ts','.tsx','.js','.jsx','.mjs','.cjs'}:
                    length=len(text.encode())
                    if batch and size+length>4_000_000:batches.append(batch);batch=[];size=0
                    batch.append({'path':path,'text':text});size+=length
            if batch:batches.append(batch)
            if node and helper.is_file():
                for index,batch in enumerate(batches,1):
                    progress_state(pid,sid,'解析项目语法',index,len(batches),progress)
                    try:
                        result=subprocess.run([node,str(helper)],input=json.dumps({'files':batch,
                            'paths':[file['relative_path'] for file in files],'configs':configs}).encode(),
                            capture_output=True,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                        if result.returncode==0:
                            parsed=json.loads(result.stdout);ast_version=parsed['parser']
                            syntax_by_path.update({file['path']:file for file in parsed['files']})
                    except (OSError,subprocess.TimeoutExpired,ValueError):pass
            batches.clear();configs.clear()
            path_units={file['relative_path']:db.uid() for file in files}
            units=[];edges=[];states=[];pending=[];import_aliases={};symbols=defaultdict(list)
            for index,file in enumerate(files,1):
                path=file['relative_path']
                if generated_path(path):
                    # Historical raw snapshots stay readable. One file marker
                    # keeps completeness checks stable without parsing bundles.
                    units.append((path_units[path],pid,sid,path,'file',path,1,1,file['blob_sha256'],PARSER))
                    states.append(('generated_excluded',sid,path))
                    continue
                text=snapshot_text(file)
                lines=text.splitlines();syntax=syntax_by_path.pop(path,None)
                if path.endswith('.py'):syntax=python_syntax(text,path)
                elif path.endswith(('.sol','.circom')):syntax=brace_syntax(text,path)
                elif path.endswith('.sql'):syntax=sql_syntax(text,path)
                found=[]
                if not syntax:
                    for number,line in enumerate(lines):
                        for kind,pattern in PATTERNS:
                            match=re.search(pattern,line)
                            if match:found.append((number,kind,match[1]))
                definitions=syntax['definitions'] if syntax else [
                    {'start':number+1,'end':found[position+1][0] if position+1<len(found) else len(lines),
                     'kind':kind,'symbol':symbol} for position,(number,kind,symbol) in enumerate(found)]
                file_id=path_units[path]
                units.append((file_id,pid,sid,path,'file',path,1,max(1,len(lines)),digest(text),PARSER))
                for definition in definitions:
                    start=definition['start'];end=max(start,definition.get('end') or start)
                    kind=definition['kind'];symbol=definition['symbol'];identity=db.uid()
                    units.append((identity,pid,sid,path,kind,symbol,start,end,
                        digest('\n'.join(lines[start-1:end])),syntax.get('parser',ast_version) if syntax else PARSER))
                    if kind in {'function','variable'}:symbols[(path,symbol)].append(identity)
                    if kind=='import':edges.append((db.uid(),sid,identity,None,'imports','unresolved',
                        db.dumps({'target':symbol,'reason':'lexical_import_requires_resolution'})))
                if syntax:
                    for entry in syntax['imports']:
                        pending.append((file_id,path,'imports',entry['target'],entry['start'],entry.get('resolved_path')))
                        for binding in entry.get('bindings',[]):
                            import_aliases[(path,binding['local'])]=(entry.get('resolved_path') or entry['target'],binding['imported'])
                    pending.extend((file_id,path,'references_symbol',entry['target'],entry['start'],None) for entry in syntax['calls'])
                state='syntax_with_gaps' if syntax and (syntax['truncated'] or syntax['diagnostics']) else 'structural_only' if not syntax or syntax.get('structural_only') else 'syntax_indexed'
                states.append((state,sid,path))
                if index%300==0:progress_state(pid,sid,'整理静态导航',index,len(files),progress)
            for source,path,relation,target,line,resolved in pending:
                target_id=None;resolution='unresolved'
                if relation=='imports':
                    target_path=resolved if resolved in path_units else resolve_import(path,target,path_units)
                    if target_path:target_id=path_units[target_path];resolution='resolved_import_path'
                elif re.fullmatch(r'\w+',target):
                    matches=symbols.get((path,target),[])
                    if len(matches)==1:target_id=matches[0];resolution='candidate_static'
                    elif not matches and (path,target) in import_aliases:
                        target_path,exported=import_aliases[(path,target)]
                        candidate=target_path if target_path in path_units else resolve_import(path,target_path,path_units)
                        matches=symbols.get((candidate,exported),[]) if candidate else []
                        if len(matches)==1:target_id=matches[0];resolution='candidate_import_alias'
                edges.append((db.uid(),sid,source,target_id,relation,resolution,
                    db.dumps({'target':target,'line':line,'runtime_call_graph':False})))
            prepared=time.perf_counter()
            progress_state(pid,sid,'发布静态导航',len(files),len(files),progress)
            with db.transaction() as connection:
                connection.execute('DELETE FROM code_edges WHERE snapshot_id=?',(sid,))
                connection.execute('DELETE FROM code_units WHERE snapshot_id=?',(sid,))
                connection.executemany('INSERT INTO code_units VALUES(?,?,?,?,?,?,?,?,?,?)',units)
                connection.executemany('INSERT INTO code_edges VALUES(?,?,?,?,?,?,?)',edges)
                connection.executemany('UPDATE repository_snapshot_files SET parse_state=? WHERE snapshot_id=? AND relative_path=?',states)
            return {'files':len(files),'units':len(units),'unresolved':sum(edge[5]=='unresolved' for edge in edges),
                'reused':False,'timings_ms':{'prepare':round((prepared-started)*1000,3),
                    'atomic_publish':round((time.perf_counter()-prepared)*1000,3)}}
    except Timeout as error:
        raise HTTPException(409,{'code':'INDEX_NOT_READY','message':'此快照的导航正在由另一任务建立，原文已保留；完成后可继续。'}) from error
    except Exception as error:
        try:
            db.execute("UPDATE project_retrieval_indexes SET status='failed',diagnostics_json=?,updated_at=? WHERE snapshot_id=?",
                (db.dumps({'phase':'导航准备未完成','error_type':type(error).__name__,
                    'next_action':'原始快照已保留，请处理具体错误后从索引准备继续'}),db.now(),sid))
        except Exception:pass
        raise
