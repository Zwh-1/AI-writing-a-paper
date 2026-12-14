"""Read-only source capture. Captures bytes, not a promise of a filesystem instant."""
import fnmatch,os,re,subprocess,hashlib
from pathlib import Path,PurePosixPath
from .. import db,security
from .common import blob,unblob,digest,owned,fail,state,update_state
from .models import RepositoryInput
from ..source_scope import generated_path

EXCLUDED={'.git','node_modules','.runtime','.experimental','.next','dist','build','coverage','__pycache__','.pytest_cache','.codex','.agents','.aws','.venv','venv','.cache','.hardhat-global-cache','cache','artifacts','typechain-types','chroma-data'}
EXTENSIONS={'.ts','.tsx','.js','.jsx','.mjs','.cjs','.sol','.circom','.py','.md','.txt','.json','.yaml','.yml','.toml','.sql','.css','.html','.xml',
    '.java','.go','.rs','.cs','.c','.h','.cpp','.hpp','.vue','.svelte','.php','.rb','.kt','.swift','.scala','.dart','.prisma','.proto','.graphql','.gradle'}
SECRET=re.compile(r'(?:\bsk-[A-Za-z0-9_-]{20,}|(?:private[_-]?key|api[_-]?key|mnemonic|secret[_-]?key)\s*[=:]\s*[\"\'](?:0x)?[A-Za-z0-9 /+_=.-]{24,}[\"\'])',re.I)

def reparse(path):
    return path.is_symlink() or bool(getattr(path.lstat(),'st_file_attributes',0)&0x400)

def safe_relative(value):
    if not isinstance(value,str) or '\\' in value or ':' in value or value.startswith('/') or '..' in PurePosixPath(value).parts:fail('INVALID_PATH','来源相对路径无效')
    return value

def bind(pid,body):
    data=RepositoryInput.model_validate(body);p=Path(data.root)
    if not p.is_absolute() or not p.is_dir() or reparse(p):fail('INVALID_ROOT','请选择真实存在且非链接的项目目录')
    root=p.resolve()
    if root==Path(root.anchor) or root==Path.home():fail('INVALID_ROOT','不能把磁盘根或整个用户目录作为项目')
    identity=db.uid();scope=data.model_dump(exclude={'root','egress','source_kind','copied_from','copied_at'})
    db.execute('INSERT INTO repository_bindings VALUES(?,?,?,?,?,?,?)',(identity,pid,str(root),db.dumps(scope),1,data.egress,db.now()))
    security.require_project(pid)
    from ..project_source_identity import set_identity
    set_identity(pid,identity,{'source_kind':data.source_kind,'origin_root':str(root),
        'copied_from':data.copied_from,'copied_at':data.copied_at},initial=True)
    return owned('repository',identity,pid)

def set_egress(pid,rid,value):
    if value not in ('local_only','selected_content'):fail('INVALID_POLICY','外发策略无效')
    owned('repository',rid,pid)
    db.execute('UPDATE repository_bindings SET egress_policy=?,scope_revision=scope_revision+1 WHERE id=?',(value,rid))
    from .impact import changed
    changed(pid,'repository',rid,'来源外发策略已变化')
    return owned('repository',rid,pid)

def decode(raw):
    if b'\x00' in raw and not raw.startswith((b'\xff\xfe',b'\xfe\xff')):raise ValueError('二进制内容')
    encoding='utf-16' if raw.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig'
    text=raw.decode(encoding)
    return text,encoding


def snapshot_text(file):
    raw=security.safe_object(file['blob_sha256']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=file['blob_sha256']:
        fail('SOURCE_HASH_MISMATCH','冻结原文对象的内容与记录哈希不一致，已停止读取；请核对来源完整性。',409)
    return raw.decode(file['encoding'])

def capture(pid,rid,mode='working_tree',ref=None,progress=None):
    binding=owned('repository',rid,pid);root=Path(binding['root_path_local']);scope=db.loads(binding['scope_json'],{})
    if not binding['root_path_local'] or not root.is_absolute():fail('REBIND_REQUIRED','恢复的项目需重新绑定本机代码目录')
    if mode not in ('working_tree','git_commit'):fail('INVALID_CAPTURE_MODE','快照模式无效')
    from ..project_source_identity import get as source_identity
    if source_identity(pid,rid)['source_kind']=='git_commit' and mode!='git_commit':
        fail('GIT_REFERENCE_REQUIRED','此来源声明为Git提交，请填写明确引用并按提交采集，不能改用工作目录')
    if not root.is_dir() or reparse(root):fail('INVALID_ROOT','来源目录已变化')
    snapshot=db.uid();start=db.now();raws={};entries=[];gaps=[];excluded=[];total=0;head=None;workspace_state=None
    if mode=='working_tree' and (root/'.git').exists():
        try:
            base=subprocess.run(['git','-C',str(root),'rev-parse','HEAD'],capture_output=True,timeout=10,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).stdout.decode().strip()
            status=subprocess.run(['git','-C',str(root),'status','--porcelain=v1','--untracked-files=all'],capture_output=True,timeout=30,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).stdout.decode('utf-8','replace').splitlines()
            changes=[{'status':line[:2],'path':line[3:]} for line in status if len(line)>=4]
            workspace_state={'base_commit':base,'changed_files':changes,'changed_file_count':len(changes),'diff_hash':digest(changes)}
            head=base
        except (OSError,subprocess.SubprocessError,UnicodeError):
            workspace_state={'status':'unavailable','reason':'git_status_failed'}
    read=0
    def beat():
        nonlocal read
        read+=1
        if progress and read%300==0:progress('正在重新采集完整快照',read)
    def take(name,raw,observed):
        nonlocal total
        beat()
        safe_relative(name)
        if len(raw)>scope.get('max_file_bytes',2097152) or total+len(raw)>scope.get('max_total_bytes',209715200):
            gaps.append({'path':name,'reason':'size_limit'});return
        try:text,encoding=decode(raw)
        except (UnicodeError,ValueError):gaps.append({'path':name,'reason':'decoding_failed'});return
        if SECRET.search(text):excluded.append({'path':name,'reason':'possible_secret'});return
        total+=len(raw);sha=security.put_blob(raw);raws[name]=raw
        entries.append({'path':name,'sha256':sha,'encoding':encoding,'observed':observed,'text_warnings':['original_contains_replacement_character'] if '\ufffd' in text else []})
    def included(name):
        p=PurePosixPath(name)
        if generated_path(name) or any(x in EXCLUDED for x in p.parts) or p.name.startswith('.env') or p.suffix.lower() in ('.key','.pem','.p12','.pfx','.dpapi','.sqlite3'):
            excluded.append({'path':name,'reason':'excluded_scope'});return False
        if p.suffix.lower() not in EXTENSIONS and p.name not in ('Dockerfile','AGENTS.md'):
            excluded.append({'path':name,'reason':'unsupported_format'});return False
        patterns=scope.get('include',[])
        return not patterns or any(fnmatch.fnmatchcase(name,x) for x in patterns)
    if mode=='git_commit':
        def git(*args):
            r=subprocess.run(['git','-c','core.excludesFile=','-C',str(root),*args],capture_output=True,timeout=30)
            if r.returncode:fail('CAPTURE_FAILED','无法读取指定Git对象')
            return r.stdout
        if not isinstance(ref,str) or not re.fullmatch(r'[A-Za-z0-9_./-]{1,160}',ref) or ref.startswith('-'):fail('INVALID_REF','请指定提交或分支')
        head=git('rev-parse','--verify',ref+'^{commit}').decode().strip()
        listing=git('ls-tree','-r','-z',head).split(b'\x00')
        for item in listing:
            if not item:continue
            meta,name=item.split(b'\t',1);name=name.decode('utf-8');modebits,kind,obj=meta.decode().split()
            if modebits=='120000' or kind!='blob':gaps.append({'path':name,'reason':'link_or_submodule'});continue
            if included(name):take(name,git('cat-file','blob',obj),{'commit':head,'object':obj})
    else:
        scope_before=set()
        for directory,dirs,files in os.walk(root,followlinks=False):
            parent=Path(directory)
            for d in list(dirs):
                p=parent/d
                if d in EXCLUDED or generated_path(d) or reparse(p):excluded.append({'path':p.relative_to(root).as_posix(),'reason':'excluded_directory_or_link'});dirs.remove(d)
            for name in sorted(files):
                p=parent/name;relative=p.relative_to(root).as_posix()
                if not included(relative):continue
                scope_before.add(relative)
                try:
                    if reparse(p) or not p.resolve().is_relative_to(root):gaps.append({'path':relative,'reason':'path_boundary'});continue
                    before=p.stat()
                    if before.st_size>scope.get('max_file_bytes',2097152):gaps.append({'path':relative,'reason':'size_limit'});continue
                    raw=p.read_bytes();after=p.stat()
                    if (before.st_mtime_ns,before.st_size)!=(after.st_mtime_ns,after.st_size):gaps.append({'path':relative,'reason':'changed_during_capture'});continue
                    take(relative,raw,{'size':after.st_size,'mtime_ns':after.st_mtime_ns,'read_at':db.now()})
                except OSError:gaps.append({'path':relative,'reason':'read_failed'})
        for entry in entries:
            p=root/entry['path']
            try:
                if reparse(p) or digest(p.read_bytes())!=entry['sha256']:gaps.append({'path':entry['path'],'reason':'changed_during_capture'})
            except OSError:gaps.append({'path':entry['path'],'reason':'disappeared'})
        scope_after=set()
        for directory,dirs,files in os.walk(root,followlinks=False):
            parent=Path(directory);dirs[:]=[d for d in dirs if d not in EXCLUDED and not generated_path(d) and not reparse(parent/d)]
            for name in files:
                relative=(parent/name).relative_to(root).as_posix()
                if included(relative):scope_after.add(relative)
        for relative in sorted(scope_before^scope_after):gaps.append({'path':relative,'reason':'scope_changed_during_capture'})
    from .rule_loading import loaded_rules
    manifest={'schema':'repository.v1','mode':mode,'head_commit':head,'working_tree':workspace_state,'files':entries,'gaps':gaps,'excluded':excluded,'bytes':total,'rules':loaded_rules(root,raws),'coverage':'partial' if gaps else 'complete','atomic_filesystem_snapshot':mode=='git_commit','captured_at':db.now()}
    unstable=any(g['reason'] in ('changed_during_capture','disappeared','scope_changed_during_capture') for g in gaps)
    sha=blob(manifest)
    with db.transaction():
        db.execute('INSERT INTO repository_snapshots VALUES(?,?,?,?,?,?,?,?,?,?)',(snapshot,pid,rid,mode,'unstable' if unstable else 'ready',sha,digest(manifest),head,db.dumps({'start':start,'end':db.now()}),db.now()))
        for entry in entries:db.execute('INSERT INTO repository_snapshot_files VALUES(?,?,?,?,?,?,?)',(snapshot,entry['path'],entry['sha256'],entry['encoding'],None,'pending',db.dumps(entry['observed'])))
        current=state(pid)
        if not current['target_snapshot_id'] and not unstable:update_state(pid,current['revision'],target_snapshot_id=snapshot)
    from .code_index import index_snapshot
    if progress:index_snapshot(pid,snapshot,progress=progress)
    else:index_snapshot(pid,snapshot)
    if not unstable:
        from ..project_map import index_snapshot as index_project_map
        index_project_map(pid,snapshot)
    return get_snapshot(pid,snapshot)

def get_snapshot(pid,sid):
    r=owned('snapshot',sid,pid)
    map_state=db.one('SELECT status,map_version,fingerprint,file_count,indexed_content_count,created_at '
                     'FROM project_map_snapshots WHERE snapshot_id=?',(sid,))
    from ..project_source_identity import get as source_identity
    retrieval=db.one('SELECT * FROM project_retrieval_indexes WHERE snapshot_id=?',(sid,))
    return {**r,'manifest':unblob(r['manifest_blob']),'source_identity':source_identity(pid,r['binding_id'],r),
        'retrieval_index':retrieval or {'status':'not_built'},
        'parse_states':db.rows('SELECT parse_state,COUNT(*) n FROM repository_snapshot_files WHERE snapshot_id=? GROUP BY parse_state',(sid,)),'project_map':map_state or {'status':'not_built'},'index_limitations':['静态关系及导入别名只提供调查线索，解析缺口或动态调用不能用来认定功能不存在']}

def read(pid,sid,path,line_start=1,line_end=None,remote=False,*,char_start=None,char_end=None):
    s=owned('snapshot',sid,pid);binding=owned('repository',s['binding_id'],pid)
    if remote and binding['egress_policy']!='selected_content':fail('SOURCE_ACCESS_REVOKED','该代码来源禁止外发',403)
    if s['state']!='ready':fail('SNAPSHOT_UNSTABLE','快照尚未稳定',409)
    safe_relative(path)
    f=db.one('SELECT * FROM repository_snapshot_files WHERE snapshot_id=? AND relative_path=?',(sid,path))
    if not f:fail('NOT_FOUND','此文件未纳入冻结范围',404)
    decision=db.one('SELECT decision FROM repository_snapshot_file_decisions WHERE snapshot_id=? AND relative_path=?',(sid,path))
    if decision and decision['decision']=='exclude':fail('SOURCE_FILE_EXCLUDED','作者已将此文件排除出论文取证范围',409)
    text=snapshot_text(f);lines=text.splitlines(keepends=True)
    if type(line_start)is not int or line_end is not None and type(line_end)is not int:fail('INVALID_RANGE','行范围必须为整数')
    end=min(len(lines),line_end if line_end is not None else len(lines))
    if line_start<1 or end<line_start-1 or end-line_start>2000:fail('INVALID_RANGE','行范围无效或过大')
    first=sum(len(line) for line in lines[:line_start-1]);last=first+sum(len(line) for line in lines[line_start-1:end])
    if char_start is None and char_end is None:char_start,char_end=first,last
    elif type(char_start)is not int or type(char_end)is not int or not first<=char_start<char_end<=last:
        fail('INVALID_RANGE','字符范围必须位于请求的完整行内，按解码后的Unicode字符定位')
    complete=char_start==first and char_end==last
    from bisect import bisect_right
    starts=[];offset=0
    for line in lines:starts.append(offset);offset+=len(line)
    next_line=bisect_right(starts,char_end) if char_end<len(text) else None
    return {'path':path,'text':text[char_start:char_end],'line_start':line_start,'line_end':end,
        'char_start':char_start,'char_end':char_end,'offset_unit':'decoded_unicode_codepoints','complete_lines':complete,
        'file_sha256':f['blob_sha256'],'snapshot_id':sid,'binding_revision':binding['scope_revision'],'parse_state':f['parse_state'],'total_lines':len(lines),
        'truncated':False,'requested_range_complete':True,'more_lines_available':char_end<len(text),'total_characters':len(text),
        'next_line':next_line,'next_line_char_end':starts[next_line-1]+len(lines[next_line-1]) if next_line else None,
        'next_char':char_end if char_end<len(text) else None,
        'file_complete_in_result':char_start==0 and char_end==len(text),
        'text_warnings':['原始文件已含U+FFFD；未修复或替换，不应推断丢失部分'] if '\ufffd' in text else []}


def read_chunks(pid,sid,path,line_start=1,line_end=None,remote=False,*,max_bytes=6000):
    raw=read(pid,sid,path,line_start,line_end,remote)
    from ..source_ranges import chunks
    result=[]
    for span in chunks(raw['text'],max_bytes=max_bytes):
        result.append(read(pid,sid,path,raw['line_start']+span['line_start']-1,
            raw['line_start']+span['line_end']-1,remote,
            char_start=raw['char_start']+span['char_start'],char_end=raw['char_start']+span['char_end']))
    return result

def search(pid,sid,query,limit=15,remote=False):
    from ..project_retrieval import validate_query
    validate_query(query)
    from ..project_map import search as search_project_map
    return search_project_map(pid,sid,query,limit,remote)
