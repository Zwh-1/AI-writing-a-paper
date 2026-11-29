from .. import db
from .common import owned

PARSER='code.navigation.v2'
PATTERNS=(('contract',r'\b(?:contract|interface|library|template|class)\s+(\w+)'),('function',r'\b(?:function|def)\s+(\w+)'),('variable',r'\b(?:export\s+)?(?:const|let|var)\s+(\w+)'),('import',r'\bimport\s+(?:[\s\S]*?\bfrom\s*)?[\"\']([^\"\']+)[\"\']'))

def ensure_snapshot(pid,sid):
    owned('snapshot',sid,pid)
    old=db.one("SELECT COUNT(*) AS n FROM code_units WHERE snapshot_id=? AND kind='file' AND parser_version!=?",(sid,PARSER))['n']
    count=db.one("SELECT COUNT(*) AS n FROM code_units WHERE snapshot_id=? AND kind='file'",(sid,))['n']
    total=db.one('SELECT COUNT(*) AS n FROM repository_snapshot_files WHERE snapshot_id=?',(sid,))['n']
    if old or count!=total:return index_snapshot(pid,sid)
    return {'files':0,'units':0,'unresolved':0,'reused':True}


def index_snapshot(pid,sid,progress=None):
    from ..project_navigation_index import index_snapshot as build
    return build(pid,sid,progress)


def resolve(pid,sid,unit_id):
    owned('snapshot',sid,pid);unit=db.one('SELECT * FROM code_units WHERE id=? AND snapshot_id=?',(unit_id,sid))
    if not unit:raise ValueError('符号不在此快照')
    return {'unit':unit,'edges':db.rows('SELECT * FROM code_edges WHERE from_unit_id=?',(unit_id,)),'limitations':['静态线索不是完整运行时调用图']}
