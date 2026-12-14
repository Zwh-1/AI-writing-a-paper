import {useEffect,useState} from 'react';
import {send} from '../client';
import {recent} from './submission';
import {useWritingPreview} from './useWritingPreview';
import './writingPreview.css';

const labels:Record<string,string>={queued:'已排队',preparing:'准备资料',admission:'等待模型额度',requesting:'等待模型响应',headers:'等待有效内容',streaming:'正在接收内容',validating:'校验与保存',succeeded:'处理完成',cancel_requested:'正在停止',cancelled:'已停止',outcome_unknown:'远端结果待核查',failed:'生成失败',incomplete:'部分完成',budget_blocked:'预算不足',waiting_review:'等待人工复核',blocked:'需要处理'};
const stages:Record<string,string>={draft:'起草',argument_unit:'分段起草',translate:'翻译',evidence_revision:'修订'};
export function RecentWriting({pid,sid=''}:{pid:string,sid?:string}){
  const scope=recent(pid,sid);
  const [current,setCurrent]=useState({scope,id:localStorage.getItem(scope)||''});
  useEffect(()=>{
    const refresh=()=>setCurrent({scope,id:localStorage.getItem(scope)||''});
    refresh();window.addEventListener('paper-writing-submitted',refresh);window.addEventListener('storage',refresh);
    return ()=>{window.removeEventListener('paper-writing-submitted',refresh);window.removeEventListener('storage',refresh);};
  },[scope]);
  return current.scope===scope && current.id ? <WritingPreview key={current.id} pid={pid} tid={current.id} dismiss={()=>{localStorage.removeItem(scope);setCurrent({scope,id:''});}}/>:null;
}
export default function WritingPreview({pid,tid,dismiss,sessionId}:{pid:string,tid:string,dismiss?:()=>void,sessionId?:string}){
  const {task,drafts,usage,error}=useWritingPreview(pid,tid);
  const [stopping,stop]=useState(false),[failure,fail]=useState(''),[selection,select]=useState('');
  const draft=drafts.find(d=>d.key===selection)??drafts.at(-1);
  const active=task && ['queued','running'].includes(task.status);
  const pending=usage.filter(u=>u.usage_status==='pending'&&!['failed_before_send','rejected'].includes(u.status));
  const cancel=async()=>{
    stop(true);fail('');
    try{await send(sessionId?'/projects/'+pid+'/writing-sessions/'+sessionId+'/cancel':'/tasks/'+tid+'/cancel');}
    catch(e){fail((e as Error).message);stop(false);}
  };
  useEffect(()=>{if(!active)stop(false);},[active]);
  return <section className="writing-live" aria-label="写作实时预览">
    <div className="writing-live-head"><strong role="status">{task?(stopping&&active?'正在停止':labels[task.phase_code]||task.status):error?'暂时无法连接':'正在读取任务'}</strong><span>任务 {tid.slice(0,10)}</span>
      {active&&<button className="btn" disabled={stopping||!!task?.cancel_requested} onClick={cancel}>{stopping||task?.cancel_requested?'正在停止…':'停止生成'}</button>}
      {dismiss&&<button className="btn" onClick={dismiss}>隐藏</button>}
    </div>
    {task&&<p>{task.waiting_message||task.phase}{active&&task.stream===false?' · 当前请求整段返回':''}</p>}
    {(failure||error||task?.error)&&<p role="alert">{failure||error||task?.error}</p>}
    {draft&&<details open><summary>未校验草稿 · {draft.section_title||'当前章节'} · {draft.text.length} 字符</summary>
      {drafts.length>1&&<select aria-label="切换章节与模型调用" value={selection} onChange={e=>select(e.target.value)}><option value="">跟随最近调用</option>{drafts.map((d,i)=><option key={d.key} value={d.key}>{i+1} · {d.section_title||d.section_id?.slice(0,10)||'当前章节'} · {stages[d.stage]||'写作'} · {d.run_id.slice(0,8)} · 第 {d.epoch} 轮{d.attempt_id?' / '+d.attempt_id.slice(0,6):''}</option>)}</select>}
      <div className="writing-live-text" data-seq={draft.seq}>{draft.text}</div>
    </details>}
    {task?.status==='succeeded'&&<p>请在候选审阅区查看最终结果。草稿不会自动写入正文。</p>}
    {usage.length>0&&<details><summary>{usage.length} 次调用 · {pending.length?pending.length+' 次费用待核对':'查看费用记录'}</summary>{usage.map(u=><p key={u.run_id}>{u.run_id.slice(0,8)} · {u.cost!=null?'已记录费用 '+u.cost:['failed_before_send','rejected'].includes(u.status)?'未发送或已拒绝':'待核对 · 预留 '+u.reserved}{u.tokens?.output_tokens!=null?' · 输出 '+u.tokens.output_tokens+' token':''}</p>)}</details>}
    {active&&<small>离开页面后后台继续。停止时已发生的费用仍需核对。</small>}
  </section>;
}
