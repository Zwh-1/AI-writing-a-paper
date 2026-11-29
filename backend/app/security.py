import os, ctypes, secrets, hashlib, contextvars, threading
from contextlib import contextmanager
from pathlib import Path
from ctypes import wintypes
from fastapi import HTTPException
from .config import DATA
from . import db
SESSION_TOKEN=secrets.token_urlsafe(32)
BOOTSTRAP_TOKEN=secrets.token_urlsafe(32)
_BLOB_LOCKS=tuple(threading.Lock() for _ in range(64))

class Blob(ctypes.Structure):
    _fields_=[('cbData',wintypes.DWORD),('pbData',ctypes.POINTER(ctypes.c_ubyte))]

def _blob(data):
    array=ctypes.create_string_buffer(data)
    return Blob(len(data),ctypes.cast(array,ctypes.POINTER(ctypes.c_ubyte))),array

def protect(data, decrypt=False):
    if os.name!='nt':
        from cryptography.fernet import Fernet
        value=os.environ.get('PAPER_CREDENTIAL_KEY','')
        if not value and os.environ.get('PAPER_CREDENTIAL_KEY_FILE'):value=Path(os.environ['PAPER_CREDENTIAL_KEY_FILE']).read_text(encoding='utf-8').strip()
        if not value:raise RuntimeError('请为此部署配置 PAPER_CREDENTIAL_KEY_FILE；模型密钥也可通过环境变量提供')
        cipher=Fernet(value.encode())
        return cipher.decrypt(data) if decrypt else cipher.encrypt(data)
    inp,keep=_blob(data); out=Blob()
    crypt=ctypes.windll.crypt32
    if decrypt:
        ok=crypt.CryptUnprotectData(ctypes.byref(inp),None,None,None,None,1,ctypes.byref(out))
    else:
        ok=crypt.CryptProtectData(ctypes.byref(inp),'Paper Workbench',None,None,None,1,ctypes.byref(out))
    if not ok: raise RuntimeError('Windows 凭据加密/解密失败')
    try: return ctypes.string_at(out.pbData,out.cbData)
    finally: ctypes.windll.kernel32.LocalFree(out.pbData)

def save_key(value,profile=""):
    if profile not in ("","material-summary","gpt-fallback","image-generation"):raise ValueError("未知凭据类型")
    import tempfile
    path=DATA/(('credential' if not profile else profile)+'.dpapi')
    if not isinstance(value,str) or len(value)>4096 or '\n' in value or '\r' in value:raise HTTPException(422,'密钥格式无效，请粘贴完整的单行密钥')
    if not value:
        try:path.unlink(missing_ok=True)
        except OSError as error:raise HTTPException(503,'无法删除密钥文件，请检查数据目录写入权限') from error
        return
    try:
        encrypted=protect(value.encode('utf-8'))
        restored=protect(encrypted,True).decode('utf-8')
        if not secrets.compare_digest(restored.encode('utf-8'),value.encode('utf-8')):raise RuntimeError('加密回读验证不一致')
    except Exception as error:raise HTTPException(503,'密钥加密保存校验失败，原密钥未改动；请检查当前Windows用户环境后重试') from error
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(prefix='.credential-',suffix='.tmp',dir=DATA,delete=False) as file:
            temporary=Path(file.name);file.write(encrypted);file.flush();os.fsync(file.fileno())
        os.replace(temporary,path)
    except OSError as error:raise HTTPException(503,'密钥无法写入数据目录，原密钥未改动；请检查目录权限和磁盘空间') from error
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)

def get_key(profile=""):
    if profile not in ("","material-summary","gpt-fallback","image-generation"):raise ValueError("未知凭据类型")
    if profile in ('','material-summary'):
        cfg=db.setting('deepseek_pool',{})
        if cfg.get('unified'):
            from .deepseek_pool import _read_keys
            return _read_keys().get(cfg.get('active_endpoint_id'),'')
    if profile:
        variable={'gpt-fallback':'PAPER_GPT_API_KEY','material-summary':'PAPER_SUMMARY_API_KEY','image-generation':'PAPER_IMAGE_API_KEY'}[profile]
        value=os.environ.get(variable, "")
        if value:return value
        path=DATA/(profile+".dpapi")
        return protect(path.read_bytes(),True).decode() if path.exists() else ""
    if os.environ.get('PAPER_API_KEY'): return os.environ['PAPER_API_KEY']
    if os.environ.get('PAPER_API_KEY_FILE'):
        path=Path(os.environ['PAPER_API_KEY_FILE']);value=path.read_text(encoding='utf-8-sig').strip()
        if '\n' in value or '\r' in value:raise RuntimeError('密钥文件必须包含单行密钥')
        return value
    path=DATA/'credential.dpapi'
    return protect(path.read_bytes(),True).decode() if path.exists() else ''

def key_status(profile=""):
    try:
        key=get_key(profile) if profile else get_key(); return {'configured':bool(key),'masked':('••••'+key[-4:]) if key else '', 'storage':'Windows DPAPI'}
    except Exception: return {'configured':False,'masked':'','storage':'解密失败，请重新填写密钥'}

def safe_object(sha):
    if len(sha)!=64 or any(c not in '0123456789abcdef' for c in sha): raise HTTPException(422,'资源标识无效')
    return DATA/'objects'/sha

def put_blob(data):
    sha=hashlib.sha256(data).hexdigest(); path=safe_object(sha)
    import tempfile
    from filelock import FileLock
    stripe=int(sha[:2],16)%len(_BLOB_LOCKS)
    # No SQL or provider operations occur under these locks. All processes
    # publish the first immutable name once, preventing Windows rename/read
    # sharing conflicts when several reviews return identical response bytes.
    with _BLOB_LOCKS[stripe]:
        lock_directory=DATA/'tmp'/'object-publication-locks';lock_directory.mkdir(parents=True,exist_ok=True)
        with FileLock(str(lock_directory/(str(stripe)+'.lock')),timeout=20):
            if path.exists():
                if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()==sha:return sha
                if not path.is_file():raise ValueError('内容对象路径不是普通文件')
                quarantine=DATA/'tmp'/'corrupt-objects';quarantine.mkdir(parents=True,exist_ok=True)
                import uuid
                os.replace(path,quarantine/(sha+'.'+uuid.uuid4().hex))
            with tempfile.NamedTemporaryFile(prefix='.blob-',suffix='.pending',dir=path.parent,delete=False) as stream:
                temporary=Path(stream.name)
                try:
                    stream.write(data);stream.flush();os.fsync(stream.fileno())
                except BaseException:
                    stream.close();temporary.unlink(missing_ok=True);raise
            try:
                try:os.replace(temporary,path)
                except OSError:
                    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=sha:raise
            finally:temporary.unlink(missing_ok=True)
    return sha


def read_blob(sha):
    data=safe_object(sha).read_bytes()
    if hashlib.sha256(data).hexdigest()!=sha:raise ValueError('已保存资源的内容哈希不匹配')
    return data

def require_project(pid):
    project=db.one('SELECT * FROM projects WHERE id=?',(pid,))
    if not project: raise HTTPException(404,'论文项目不存在')
    return project

def require_section(sid):
    section=db.one('SELECT * FROM sections WHERE id=?',(sid,))
    if not section: raise HTTPException(404,'章节不存在')
    return section

_REDACTION = contextvars.ContextVar('paper_redaction_session', default=None)


@contextmanager
def redaction_session():
    """Read credential masks once per read operation, never across requests."""
    current = _REDACTION.get()
    if current is not None and current['owner'] is threading.current_thread() and current['database'] == db.DB_PATH:
        yield
        return
    token = _REDACTION.set({'owner': threading.current_thread(), 'database': db.DB_PATH, 'keys': None})
    try:
        yield
    finally:
        _REDACTION.reset(token)


def redact_text(message):
    session = _REDACTION.get()
    if session is not None and (session['owner'] is not threading.current_thread() or session['database'] != db.DB_PATH):
        session = None
    keys = session['keys'] if session is not None else None
    if keys is None:
        keys = []
        for profile in ('', 'material-summary', 'gpt-fallback', 'image-generation'):
            try: key = get_key(profile) if profile else get_key()
            except Exception: key = ''
            if key: keys.append(key)
        if session is not None: session['keys'] = keys
    result = str(message)
    for key in keys:
        result = result.replace(key, '[已隐藏密钥]')
    return result


def redact(message):
    """Bound diagnostics; memory content uses the full-text variant."""
    return redact_text(message)[:1500]


def file_allows_remote(fid,pid=None,seen=None):
    seen=set() if seen is None else set(seen)
    if fid in seen:return False
    seen.add(fid);row=db.one('SELECT * FROM files WHERE id=?',(fid,))
    if not row or not row['active'] or row['egress']=='local_only' or pid is not None and row['project_id']!=pid:return False
    for parent in db.rows('SELECT parent_file_id FROM file_derivations WHERE child_file_id=?',(fid,)):
        if not file_allows_remote(parent['parent_file_id'],row['project_id'],seen):return False
    return True


def link_derivation(child,parent,reason):
    if child==parent:return
    # Returning to an already-known identical version must not create a provenance cycle.
    cycle=db.one('WITH RECURSIVE origin(id) AS (SELECT ? UNION SELECT d.parent_file_id FROM file_derivations d JOIN origin o ON d.child_file_id=o.id) SELECT id FROM origin WHERE id=?',(parent,child))
    if cycle:return
    db.execute('INSERT OR IGNORE INTO file_derivations VALUES(?,?,?)',(child,parent,reason))
