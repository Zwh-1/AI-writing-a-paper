"""Inspect or optimize SQLite navigation, with a mandatory online backup."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app.database_maintenance import prepare_generated_cleanup,prune_generated_navigation
from app.db_performance import install

PRESERVED=('repository_snapshots','repository_snapshot_files','evidence_items','project_reading_receipts',
           'tasks','generation_runs','files','pages','sources','revisions','facts','citations','bibliography')


def preserved_fingerprints(connection):
    result={}
    for table in PRESERVED:
        if not connection.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():continue
        sha=hashlib.sha256();count=0
        # Row order stays stable through VACUUM: these tables have explicit
        # primary keys (the ordering is logical rather than implicit rowid).
        columns=list(connection.execute('PRAGMA table_info('+table+')'))
        keys=[row[1] for row in sorted(columns,key=lambda r:r[5]) if row[5]]
        if not keys:raise RuntimeError('No stable verification key for '+table)
        ordering=','.join('"'+key+'"' for key in keys)
        for row in connection.execute('SELECT * FROM '+table+' ORDER BY '+ordering):
            data=json.dumps(list(row),ensure_ascii=False,separators=(',',':'),default=lambda b:{'hex':b.hex()}).encode()
            sha.update(len(data).to_bytes(8,'big'));sha.update(data);count+=1
        result[table]={'rows':count,'sha256':sha.hexdigest()}
    return result


def snapshot_backup(database,folder):
    folder.mkdir(parents=True,exist_ok=False)
    target=folder/'workbench-before.sqlite3'
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(target)) as dest:
        source.backup(dest,pages=2048,sleep=.02)
    with closing(sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)) as check:
        if check.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:raise RuntimeError('Backup integrity check failed')
    return target


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,default=ROOT/'data/workbench.sqlite3')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--compact',action='store_true',help='VACUUM after cleanup; requires --apply')
    parser.add_argument('--report',type=Path)
    args=parser.parse_args()
    if args.compact and not args.apply:parser.error('--compact requires --apply')
    database=args.database.resolve(strict=True)
    started=time.monotonic()
    report={'database':str(database),'before_bytes':database.stat().st_size,'applied':False}
    if args.apply:
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        backup=snapshot_backup(database,database.parent/'backups'/('database-optimization-'+stamp))
        report['backup']=str(backup)
        print(json.dumps({'phase':'backup_verified','backup':str(backup)}),flush=True)
    with closing(sqlite3.connect(database.as_uri()+('?mode=rw' if args.apply else '?mode=ro'),uri=True,timeout=2)) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA busy_timeout=2000')
        c.execute('PRAGMA cache_size=-65536')
        report['user_version_before']=c.execute('PRAGMA user_version').fetchone()[0]
        if args.apply:
            install(c)
            # BEGIN IMMEDIATE prevents concurrent writes between planning and
            # verification. It never changes task status or sends model calls.
            c.execute('BEGIN IMMEDIATE')
        try:
            report['plan']=prepare_generated_cleanup(c)
            if args.apply:
                before=preserved_fingerprints(c)
                print(json.dumps({'phase':'cleanup_started',**report['plan']}),flush=True)
                report['cleanup']=prune_generated_navigation(c)
                after=preserved_fingerprints(c)
                if before!=after:raise RuntimeError('Preserved data fingerprint changed; rolling back')
                # Only the two edited tables need an FK scan before commit.
                violations=list(c.execute('PRAGMA foreign_key_check(code_edges)'))
                if violations:raise RuntimeError('Code-edge foreign key check failed; rolling back')
                c.commit();report['preserved']=before;report['applied']=True
            else:c.rollback()
        except Exception:
            c.rollback();raise
        if args.apply:
            print(json.dumps({'phase':'cleanup_committed',**report['cleanup']}),flush=True)
            c.execute('PRAGMA analysis_limit=1000')
            c.execute('ANALYZE')
            if args.compact:
                print(json.dumps({'phase':'compacting'}),flush=True)
                c.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                c.execute('VACUUM')
                c.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            report['quick_check']=[r[0] for r in c.execute('PRAGMA quick_check')]
            report['foreign_key_violations']=[list(r) for r in c.execute('PRAGMA foreign_key_check')]
            if report['quick_check']!=['ok'] or report['foreign_key_violations']:
                raise RuntimeError('Final integrity check failed; retain the backup and inspect')
        report['user_version_after']=c.execute('PRAGMA user_version').fetchone()[0]
        report['after_bytes']=database.stat().st_size
        report['freelist_pages']=c.execute('PRAGMA freelist_count').fetchone()[0]
    report['elapsed_seconds']=round(time.monotonic()-started,2)
    report['released_bytes']=report['before_bytes']-report['after_bytes']
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
