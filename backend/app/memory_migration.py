"""Conservative legacy cache salvage: navigation only, never a schema-number rewrite."""
from fastapi import HTTPException
import json
from . import db,security,memory_store,resource_refs


def review(pid,apply=False):
    security.require_project(pid)
    from .project_understanding import CHECKPOINT_VERSION
    from .writing_agent import evidence
    from .context_compression import store
    rows=db.rows('SELECT * FROM project_understanding_cache WHERE project_id=? ORDER BY created_at',(pid,))
    result=[]
    for row in rows:
        try:
            packet=json.loads(row['packet_json'])
            if not isinstance(packet,dict) or not isinstance(packet.get('understanding'),dict):raise ValueError('旧缓存结构无效')
        except (ValueError,TypeError):
            result.append({'cache_key':row['cache_key'],'version':None,'state':'corrupt_packet','entries':[],
                           'errors':['原缓存不能解析为完整项目理解记录'],'full_response_restored':False});continue
        version=packet.get('version');entries=[];failures=[]
        observations=packet['understanding'].get('observations',[])
        if not isinstance(observations,list):
            result.append({'cache_key':row['cache_key'],'version':version,'state':'corrupt_packet','entries':[],
                           'errors':['旧缓存逐项观察不是列表'],'full_response_restored':False});continue
        for observation in observations:
            if not isinstance(observation,dict):failures.append('观察结构无效');continue
            if not isinstance(observation.get('question_id'),str):failures.append('观察问题编号无效');continue
            refs=[]
            try:
                for identity in observation.get('evidence_ids',[]):
                    item=evidence.get(pid,identity,remote=False)
                    if not item.get('version_current') or item.get('validity')!='current':raise ValueError('依赖已过期')
                    if item['origin_type']=='code' and item['origin_id']!=row['snapshot_id']:raise ValueError('源码快照不一致')
                    refs.append(resource_refs.make(pid,'evidence',identity))
            except (ValueError,HTTPException) as error:
                failures.append(str(getattr(error,'detail',error)));continue
            if not refs or not isinstance(observation.get('summary'),str):continue
            value={'schema':'legacy.understanding.navigation.v1','original_packet_version':version,
                   'snapshot_id':row['snapshot_id'],'cache_key':row['cache_key'],'observation':observation,
                   'source_refs':refs,'semantic_support':'not_granted',
                   'compatibility':'原调查约束与当前任务不完整匹配；仅供定位，须反查原文'}
            if apply:
                artifact=store(pid,'legacy_understanding',row['cache_key']+':'+observation.get('question_id',''),
                               memory_store.digest(packet),'legacy_observation',value,refs,state='navigation')
                entries.append(artifact['id'])
            else:entries.append(observation.get('question_id'))
        status='current_schema' if version==CHECKPOINT_VERSION else 'partial_navigation' if entries and failures else 'navigation_only' if entries else 'unrecoverable_dependencies'
        result.append({'cache_key':row['cache_key'],'version':version,'state':status,'entries':entries,'errors':failures,
                       'full_response_restored':False})
    return {'project_id':pid,'applied':apply,'records':result,'model_calls':0,'rewritten_cache_versions':0}
