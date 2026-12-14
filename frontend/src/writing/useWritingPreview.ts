import { useEffect, useState } from 'react';
import { api, apiUrl } from '../client';
import type { Row } from '../core/presentation';

export function useWritingPreview(pid:string,tid:string) {
  const [state,setState]=useState<{task:Row|null, drafts:Row[],usage:Row[],error:string}>({task:null,drafts:[],usage:[],error:''});
  useEffect(()=>{
    let active=true, source:EventSource|undefined, timer:number|undefined, frame=0;
    let cursor=0, task:Row|null=null, usage:Row[]=[], error='', retry=0;
    const drafts=new Map<string,Row>();
    let firstPaint=false;
    const path='/projects/'+encodeURIComponent(pid)+'/tasks/'+encodeURIComponent(tid)+'/writing-';
    const flush=()=>{
      if(frame || !active)return;
      frame=requestAnimationFrame(()=>{
        frame=0;
        if(active)setState({task,drafts:Array.from(drafts.values()),usage,error});
        if(!firstPaint && drafts.size){
          firstPaint=true;
          requestAnimationFrame(()=>{if(active)performance.mark('writing:first-preview-paint',{detail:{tid}});});
        }
      });
    };
    const apply=(item:Row)=>{
      if(item.id<=cursor)return;
      cursor=item.id;
      if(['send_started','headers'].includes(item.kind) && task && task.attempt===item.epoch && task.id===item.task_id) task={...task,stream:item.stream};
      if(item.kind!=='content_delta')return;
      const key=[item.task_id,item.epoch,item.section_id,item.run_id,item.attempt_id].join(':');
      const previous=drafts.get(key);
      drafts.delete(key);
      drafts.set(key,{...item,key,text:(previous?.text||'')+item.text});
    };
    const reset=()=>{cursor=0;drafts.clear();usage=[];task=null;};
    const replaceTask=(next:Row)=>{
      // Status snapshots replace transient queue reasons. Preserve transport mode only for the same lease.
      task={stream:task?.attempt===next.attempt && next.status==='running'?task?.stream:undefined,...next};
    };
    const failed=()=>{
      source?.close();source=undefined;
      if(!active)return;
      error='正在恢复显示，后台任务可能仍在进行';flush();
      clearTimeout(timer);timer=window.setTimeout(load,Math.min(8000,500*2**Math.min(4,retry++)));
    };
    const connect=()=>{
      source=new EventSource(apiUrl(path+'events?after='+cursor));
      const current=source;
      for (const kind of ['snapshot','progress','stage','content_delta','usage','reset','cancel_requested','done']) {
        current.addEventListener(kind,(event)=>{
          if(!active || current!==source)return;
          let item;
          try{item=JSON.parse((event as MessageEvent).data);}catch{failed();return;}
          error=''; retry=0;
          if(kind==='reset')reset();
          else if(kind==='stage'||kind==='content_delta')apply(item);
          else if(kind==='usage')usage=item;
          else replaceTask(item);
          if(kind==='done'){current.close();source=undefined;}
          flush();
        });
      }
      current.onerror=()=>{if(current===source)failed();};
    };
    async function load(){
      try {
        let next=true;
        while(active&&next){
          const value=await api(path+'preview?after='+cursor,{timeout:10000});
          if(!active)return;
          if(value.reset)reset();
          replaceTask(value.task);
          if(value.usage)usage=value.usage;
          value.events.forEach(apply);
          cursor=value.cursor;next=value.has_more;error='';flush();
        }
        if(active && task && ['queued','running'].includes(task.status))connect();
      } catch(e){
        if((e as Row).status===404){error='写作预览暂不可用，可在任务中心查看进度';flush();}
        else failed();
      }
    }
    setState({task:null,drafts:[],usage:[],error:''});
    if(tid)void load();
    return ()=>{active=false;source?.close();clearTimeout(timer);cancelAnimationFrame(frame);};
  },[pid,tid]);
  return state;
}
