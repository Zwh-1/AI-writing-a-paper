"""Verify archive entries in bounded chunks before publishing an isolated copy."""
import hashlib,io,json,os,shutil,sqlite3,zipfile
from contextlib import closing
from pathlib import Path,PurePosixPath
from . import db

MAX_BYTES=2_000_000_000
CHUNK=1024*1024


def _path(root,name):
    if not isinstance(name,str) or not name or '\\' in name or ':' in name:
        raise ValueError('备份路径无效')
    parts=PurePosixPath(name)
    target=(root/name).resolve()
    if parts.is_absolute() or '..' in parts.parts or not target.is_relative_to(root.resolve()):
        raise ValueError('备份路径无效')
    return target


def restore(data,folder):
    identity=db.uid();parent=Path(folder)/'restored';parent.mkdir(parents=True,exist_ok=True)
    staging=parent/('.'+identity+'.pending');target=parent/identity
    staging.mkdir(exist_ok=False)
    source=io.BytesIO(data) if isinstance(data,(bytes,bytearray)) else data
    try:
        source.seek(0,os.SEEK_END)
        if source.tell()>MAX_BYTES:raise ValueError('备份文件超过上限')
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            entries=archive.infolist();names={item.filename for item in entries}
            if len(entries)>100000 or len(names)!=len(entries) or sum(item.file_size for item in entries)>MAX_BYTES:
                raise ValueError('备份解压体积、条目数量或重复路径超过限制')
            if archive.getinfo('manifest.json').file_size>16*CHUNK:raise ValueError('备份清单超过限制')
            manifest=json.loads(archive.read('manifest.json'))
            files=manifest.get('files')
            if not isinstance(files,dict) or 'workbench.sqlite3' not in files:raise ValueError('备份缺少清单或数据库')
            total=0
            for name,expected in files.items():
                destination=_path(staging,name)
                if name not in names or not isinstance(expected,str) or len(expected)!=64:raise ValueError('备份清单无效')
                destination.parent.mkdir(parents=True,exist_ok=True);hasher=hashlib.sha256()
                with archive.open(name) as incoming,destination.open('xb') as outgoing:
                    while chunk:=incoming.read(CHUNK):
                        total+=len(chunk)
                        if total>MAX_BYTES:raise ValueError('备份解压体积超过上限')
                        hasher.update(chunk);outgoing.write(chunk)
                if hasher.hexdigest()!=expected:raise ValueError('备份哈希校验失败')
        with closing(sqlite3.connect(staging/'workbench.sqlite3')) as restored:
            if restored.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('备份数据库完整性检查失败')
            for resource_id,entry in manifest.get('knowledge_resources',{}).items():
                resource=_path(staging,entry['root'])
                if not resource.exists():raise ValueError('备份研究资源缺失')
                actual=resource if entry['directory'] else next(resource.iterdir())
                published=target/actual.relative_to(staging)
                row=restored.execute('SELECT manifest_json FROM knowledge_artifacts WHERE id=?',(resource_id,)).fetchone()
                if row:
                    metadata=db.loads(row[0],{});metadata.get('packet',{}).update(folder=str(published))
                    restored.execute('UPDATE knowledge_artifacts SET path=?,manifest_json=? WHERE id=?',(str(published),db.dumps(metadata),resource_id))
            restored.commit()
        os.replace(staging,target)
        return {'restored_data_directory':str(target),'files_verified':len(files),
                'message':'已恢复隔离副本。使用启动脚本 -DataDirectory 指向此目录，不覆盖当前项目。'}
    except (zipfile.BadZipFile,KeyError,StopIteration,TypeError,sqlite3.DatabaseError) as error:
        shutil.rmtree(staging,ignore_errors=True)
        raise ValueError('备份格式、数据库或资源清单无效') from error
    except BaseException:
        shutil.rmtree(staging,ignore_errors=True)
        raise
