"""Measure the same synthetic SDK history before/after checkpoint encoding."""
import argparse,base64,json,sys,tempfile,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.runtime/python-deps'),str(ROOT/'.runtime/advanced-deps'),str(ROOT/'backend'),str(ROOT/'tests')]


def benchmark():
    import pytest
    from test_writing_agent import env
    from test_writing_tool_runtime import running_task
    from test_deepagent_runtime import Adapter,scripted
    from app import db,security
    from app.deepagent_runtime import checkpoints,journal,model_bridge,policy,runner
    with tempfile.TemporaryDirectory(prefix='deepagent-benchmark-',dir=ROOT/'.runtime',ignore_cleanup_errors=True) as folder:
        patch=pytest.MonkeyPatch();fixture=env.__wrapped__(Path(folder),patch);e=next(fixture)
        try:
            policy.save(e['pid'],{'depth':'deep'});task=running_task(e);adapter=Adapter(e);calls=[];samples=[]
            patch.setattr(runner,'DATA',e['path']);patch.setattr(model_bridge,'call_frame',scripted(calls))
            commit=checkpoints.commit
            def measure(task,run,payload,policy):
                compressed=base64.b64decode(payload['image']);raw=checkpoints.decode_image(compressed,policy['checkpoint_snapshot_bytes'])
                began=time.perf_counter();ack=commit(task,run,payload,policy)
                samples.append({'raw_bytes':len(raw),'transport_bytes':len(compressed),'raw_base64_bytes':len(base64.b64encode(raw)),
                    'compressed_base64_bytes':len(payload['image']),'host_commit_seconds':time.perf_counter()-began,'worker_snapshot_seconds':payload.get('snapshot_seconds')})
                return ack
            patch.setattr(checkpoints,'commit',measure)
            result=runner.run(task,adapter)
            assert result['status']=='completed' and result['artifact_ids']
            value={'text':'synthetic original range '*20000,'source_refs':[]};ref=journal.blob(value);path=security.safe_object(ref)
            began=time.perf_counter()
            for _ in range(200):db.loads(path.read_text(encoding='utf-8'))
            baseline=time.perf_counter()-began
            journal._read.cache_clear();journal.read(ref);began=time.perf_counter()
            for _ in range(200):journal.read(ref)
            cached=time.perf_counter()-began
            raw=sum(s['raw_base64_bytes'] for s in samples);compressed=sum(s['compressed_base64_bytes'] for s in samples)
            return {'synthetic':True,'real_provider_calls':0,'completed':True,'snapshots':len(samples),'samples':samples,
                'same_history_raw_wire_bytes':raw,'same_history_compressed_wire_bytes':compressed,'wire_reduction_fraction':1-compressed/raw,
                'blob_read_iterations':200,'uncached_parse_seconds':baseline,'cached_parse_seconds':cached,'blob_cache_hits':journal._read.cache_info().hits,
                'scope':'Same SDK history and file recovery; encoding/parse comparison, not real-paper quality or end-to-end latency evidence.'}
        finally:
            try:next(fixture)
            except StopIteration:pass
            patch.undo()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    result=benchmark();args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='samples'},ensure_ascii=False))
