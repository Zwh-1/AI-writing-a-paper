"""Seed only the thesis outline structure into an isolated clean corpus.

No section prose, revisions, citations, prior plans, or review state are copied.
"""
import argparse, json, os, sqlite3, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--source-project',default='bcc2b1c6944946508906ee6e0ecaa80a')
parser.add_argument('--target-project',required=True)
args=parser.parse_args()
SOURCE_PROJECT=args.source_project
TARGET_PROJECT=args.target_project
if not os.environ.get('PAPER_DATA_DIR'):
    raise SystemExit('Set PAPER_DATA_DIR to the isolated rebuild data directory')
TARGET=Path(os.environ['PAPER_DATA_DIR']).resolve()
ALLOWED=(ROOT/'.runtime'/'knowledge-rebuilds').resolve()
if ALLOWED not in TARGET.parents: raise SystemExit(f'Target must remain under {ALLOWED}')
sys.path[:0]=[str(ROOT/'.runtime'/'python-deps'),str(ROOT/'.runtime'/'advanced-deps'),str(ROOT),str(ROOT/'backend')]
from app import db
from app.config import DATA
if not db.setting('writing_evidence_policy',{}).get('require_confirmed_citation_plan'):
    raise SystemExit('Strict evidence-writing policy is not enabled')
if db.setting('clean_rebuild_source_project') != SOURCE_PROJECT:
    raise SystemExit('Clean corpus source marker does not match the expected source project')
if not db.one('SELECT id FROM projects WHERE id=?',(TARGET_PROJECT,)):
    raise SystemExit('Expected isolated target project not found')
src_path=ROOT/'data'/'workbench.sqlite3'
source=sqlite3.connect(src_path.resolve().as_uri()+'?mode=ro',uri=True)
source.row_factory=sqlite3.Row
rows=[dict(x) for x in source.execute('SELECT id,parent_id,title,kind,position,target_words,goal,dependencies FROM sections WHERE project_id=? AND state!=\'archived\' ORDER BY position,id',(SOURCE_PROJECT,))]
source.close()
if not rows: raise SystemExit('Source project has no active outline')
existing=db.rows('SELECT id,title,position FROM sections WHERE project_id=? ORDER BY position',(TARGET_PROJECT,))
if existing:
    if len(existing)==len(rows) and [r['title'] for r in existing]==[r['title'] for r in rows]:
        print(json.dumps({'status':'already_seeded','sections':len(existing)},ensure_ascii=False));raise SystemExit(0)
    raise SystemExit('Target has a different/nonempty outline; refusing to merge or overwrite')
ids={r['id']:db.uid() for r in rows}
with db.transaction() as c:
    for row in rows:
        deps=json.loads(row['dependencies'] or '[]')
        unknown=[x for x in deps if x not in ids]
        if unknown: raise SystemExit(f'Outline dependency points outside the selected outline: {unknown}')
        parent=ids.get(row['parent_id']) if row['parent_id'] else None
        c.execute('INSERT INTO sections(id,project_id,parent_id,title,kind,position,target_words,goal,dependencies,stale,stale_reason,state) VALUES(?,?,?,?,?,?,?,?,?,0,\'\',\'empty\')',
          (ids[row['id']],TARGET_PROJECT,parent,row['title'],row['kind'],row['position'],row['target_words'],row['goal'],db.dumps([ids[x] for x in deps])))
    c.execute('UPDATE projects SET outline_revision=outline_revision+1 WHERE id=?',(TARGET_PROJECT,))
report_path=TARGET/'clean-rebuild-report.json'
report=json.loads(report_path.read_text(encoding='utf-8')) if report_path.exists() else {}
report['outline_seed']={'source':'approved active section skeleton only','section_count':len(rows),'copied_fields':['title','kind','position','target_words','goal','parent/dependency structure'],'excluded':['section prose','revisions','prior citation plans','review state','stale state'],'requires_author_confirmation':True}
report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'status':'seeded','section_count':len(rows),'target_project_id':TARGET_PROJECT,'report':str(report_path)},ensure_ascii=False))
