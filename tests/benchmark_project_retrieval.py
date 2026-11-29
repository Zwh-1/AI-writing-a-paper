"""Repeatable local benchmark against an immutable project directory.

Creates an isolated application DB and never opens the production DB for write.
The source repository is captured read-only. No key or model is configured.
"""
import argparse
import json
import math
import os
import platform
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def percentile(values,p):
    return sorted(values)[max(0,math.ceil(len(values)*p)-1)] if values else None


def run():
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=ROOT/'.runtime/thesis-source-a1215636cecf')
    parser.add_argument('--dataset',type=Path,default=ROOT/'tests/fixtures/project-retrieval-benchmark.json')
    parser.add_argument('--output',type=Path,default=ROOT/'.runtime/project-retrieval-redesign-20261121/benchmark.json')
    parser.add_argument('--reuse-data',type=Path)
    args=parser.parse_args()
    dataset=json.loads(args.dataset.read_text(encoding='utf-8'))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    data=args.reuse_data.resolve() if args.reuse_data else Path(tempfile.mkdtemp(prefix='benchmark-',dir=args.output.parent))
    os.environ['PAPER_DATA_DIR']=str(data)
    sys.path[:0]=[str(ROOT),str(ROOT/'backend')]
    from app import db,provider,project_map,project_retrieval
    from app import project_navigation_index
    from app.writing_agent import repository
    from app.writing_agent.common import digest
    def forbidden(*a,**kw):raise AssertionError('Benchmark cannot call a model')
    provider.generate=forbidden
    navigation_profile={}
    original_navigation=project_navigation_index.index_snapshot
    def measured_navigation(*a,**kw):
        result=original_navigation(*a,**kw)
        navigation_profile.update(result.get('timings_ms',{}))
        return result
    project_navigation_index.index_snapshot=measured_navigation
    if args.reuse_data:
        projects=db.rows('SELECT id,title FROM projects')
        if len(projects)!=1 or projects[0]['title']!='项目检索固定问题集评测':raise ValueError('Only an isolated benchmark DB may be reused')
        pid=projects[0]['id'];snapshot=db.one("SELECT * FROM repository_snapshots WHERE project_id=? AND state='ready' ORDER BY created_at DESC LIMIT 1",(pid,))
        capture_ms=None
    else:
        db.init();pid=db.uid();stamp=db.now()
        db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)',(pid,'项目检索固定问题集评测',stamp,stamp))
        binding=repository.bind(pid,{'root':str(args.root.resolve()),'egress':'local_only','source_kind':'frozen_copy'})
        begin=time.perf_counter();snapshot=repository.capture(pid,binding['id']);capture_ms=(time.perf_counter()-begin)*1000
    source_rows=db.rows('SELECT relative_path,blob_sha256 FROM repository_snapshot_files WHERE snapshot_id=? ORDER BY relative_path',(snapshot['id'],))
    paths={row['relative_path'] for row in source_rows}
    for question in dataset['questions']:
        if not set(question['expected_paths'])<=paths:raise ValueError('Gold source is missing: '+question['id'])
    begin=time.perf_counter();upgrade=project_retrieval.ensure(pid,snapshot['id']);upgrade_ms=(time.perf_counter()-begin)*1000
    begin=time.perf_counter();repeat=project_retrieval.ensure(pid,snapshot['id']);repeat_ms=(time.perf_counter()-begin)*1000
    results=[]
    for question in dataset['questions']:
        begin=time.perf_counter();hits=project_retrieval.matching_files(pid,snapshot['id'],question['query'],limit=20)
        elapsed=(time.perf_counter()-begin)*1000
        found=[hit['relative_path'] for hit in hits];expected=set(question['expected_paths'])
        relevant=[index for index,path in enumerate(found,1) if path in expected]
        results.append({**question,'ranked_paths':found,'recall_at_20':len(expected&set(found))/len(expected),
            'reciprocal_rank_at_10':1/min(relevant) if relevant and min(relevant)<=10 else 0,
            'elapsed_ms':round(elapsed,3)})
    metrics={}
    for split in ('all','tuning','validation'):
        rows=results if split=='all' else [row for row in results if row['split']==split]
        metrics[split]={'questions':len(rows),'recall_at_20':statistics.mean(row['recall_at_20'] for row in rows),
            'mrr_at_10':statistics.mean(row['reciprocal_rank_at_10'] for row in rows),
            'p95_search_ms':percentile([row['elapsed_ms'] for row in rows],.95),
            'mean_search_ms':statistics.mean(row['elapsed_ms'] for row in rows)}
    # Absent-symbol controls use opaque identifiers so a broad business OR
    # query is not incorrectly treated as proof that no function exists.
    negatives=[]
    for marker in ('zzxq719absentmechanism','zzk9832missingunit','zzv829norevocation'):
        negatives.append({'query':marker,'hits':len(project_retrieval.matching_files(pid,snapshot['id'],marker,limit=20))})
    report={'schema':'project.retrieval.benchmark.report.v1','observed_at':db.now(),
        'strategy_version':project_retrieval.VERSION,'dataset_sha256':__import__('hashlib').sha256(args.dataset.read_bytes()).hexdigest(),
        'implementation_sha256':__import__('hashlib').sha256((ROOT/'backend/app/project_retrieval.py').read_bytes()).hexdigest(),
        'source_root':str(args.root.resolve()),'isolated_data':str(data),
        'source_content_fingerprint':digest([(row['relative_path'],row['blob_sha256']) for row in source_rows]),
        'environment':{'platform':platform.platform(),'python':sys.version,'sqlite':sqlite3.sqlite_version},
        'policy':project_retrieval.config(pid),'map':project_map.overview(pid,snapshot['id']),
        'cold_capture_parse_and_index_ms':capture_ms,'index_ensure_or_upgrade_ms':upgrade_ms,
        'navigation_profile_ms':navigation_profile,'content_index_details':db.loads(repeat['diagnostics_json'],{}),
        'new_content_count':upgrade['new_content_count'],'repeat_ensure_ms':repeat_ms,'repeat_reused':repeat['reused'],
        'model_requests':0,'metrics':metrics,'negative_controls':negatives,'results':results,
        'limitations':['File recall does not establish claim support or execution acceptance.',
            'Timing excludes model/network latency and full thesis generation.',
            'Tuning and validation queries address the same mechanism inventory; this is not a cross-project generalization claim.']}
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'report':str(args.output),'metrics':metrics,'files':report['map']['file_count'],
        'cold_capture_parse_and_index_ms':round(capture_ms,2) if capture_ms is not None else None,'repeat_ensure_ms':round(repeat_ms,2),
        'model_requests':0},ensure_ascii=False),flush=True)


if __name__=='__main__':run()
