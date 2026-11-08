import {useCallback,useEffect,useRef,useState} from 'react';
import {api,send} from '../client';
import ProductPicker from '../products/ProductPicker';
import SourceCard from '../workspace/SourceCard';
import {navigateWorkspace,type SourceRef} from '../workspace/WorkspaceContext';
import {apiUrl} from '../api/paths';
import './researchRun.css';
import AgentCommunication from '../tasks/AgentCommunication';

type Row=Record<string,any>;
const names:Record<string,string>={queued:'等待执行',running:'研究中',completed:'已完成',limited:'达到研究额度',paused:'已暂停',budget_blocked:'预算不足',awaiting_input:'等待输入',outcome_unknown:'调用结果待核对',stale:'来源或版本变化',cancelled:'已取消',failed:'执行失败'};
export default function ResearchRunPanel({pid,sectionId,taskId,settings=true}:{pid:string;sectionId?:string;taskId?:string;settings?:boolean}){
  const path=`/projects/${pid}/research-runs`;
  const [open,setOpen]=useState(false),[policy,setPolicy]=useState<Row|null>(null),[runs,setRuns]=useState<Row[]>([]),[selected,setSelected]=useState(''),[detail,setDetail]=useState<Row|null>(null);
  const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false),[question,setQuestion]=useState(''),[refs,setRefs]=useState<SourceRef[]>([]),[cross,setCross]=useState(false),[artifact,setArtifact]=useState<Row|null>(null);
  const [action,setAction]=useState('');const cursors=useRef<Record<string,number>>({});
  const dirty=useRef(false),requestVersion=useRef(0);
  const scopeKey=`${pid}:${sectionId??''}:${taskId??''}`,scopeRef=useRef(scopeKey),selectionRef=useRef(selected);
  scopeRef.current=scopeKey;selectionRef.current=selected;
  const [serverPolicy,setServerPolicy]=useState<Row|null>(null),[health,setHealth]=useState<Row|null>(null);
  function editPolicy(value:Row){dirty.current=true;setPolicy(value);}
  const load=useCallback(async()=>{
    const version=++requestVersion.current;
    const [p,rows,d]=await Promise.all([api(`/projects/${pid}/research-policy`),api(path+(taskId?`?task_id=${encodeURIComponent(taskId)}`:'')),selected?api(`${path}/${selected}`):Promise.resolve(null)]);
    if(version!==requestVersion.current||scopeRef.current!==scopeKey)return;
    setServerPolicy(p.policy);if(!dirty.current)setPolicy(p.policy);setHealth(p.health);
    setRuns(sectionId?rows.filter((r:Row)=>r.section_id===sectionId||!r.section_id):rows);setDetail(d);
  },[pid,path,taskId,sectionId,selected,scopeKey]);
  useEffect(()=>{++requestVersion.current;dirty.current=false;setPolicy(null);setServerPolicy(null);setSelected('');setDetail(null);setRuns([]);setArtifact(null);setError('');setAction('');setNotice('');setRefs([]);setQuestion('');setBusy(false);cursors.current={};},[pid,sectionId,taskId]);
  useEffect(()=>{
    if(!open)return;let active=true;
    const refresh=()=>void load().catch(e=>{if(active)setError(e.message);});refresh();
    const timer=setInterval(refresh,4000);
    return()=>{active=false;++requestVersion.current;clearInterval(timer);};
  },[open,load]);
  const eventTask=detail?.task_id;
  useEffect(()=>{
    if(!open||!eventTask||!['queued','running'].includes(detail?.status))return;
    const stream=new EventSource(apiUrl(`/tasks/${eventTask}/events?after=${cursors.current[eventTask]??0}`));
    const progress=(event:Event)=>{
      const message=event as MessageEvent;const id=Number(message.lastEventId);
      if(id&&id<=(cursors.current[eventTask]??0))return;
      if(id)cursors.current[eventTask]=id;
      try{const value=JSON.parse(message.data);setAction(value.message??value.phase??'研究进度已更新');}catch{}
      void load().catch(e=>setError(e.message));
    };
    stream.addEventListener('progress',progress);
    stream.addEventListener('done',()=>{stream.close();void load().catch(e=>setError(e.message));});
    return()=>stream.close();
  },[open,eventTask,detail?.status,load]);
  async function act(operation:()=>Promise<void>){setBusy(true);setError('');setNotice('');try{await operation();if(scopeRef.current===scopeKey)await load();}catch(e){if(scopeRef.current===scopeKey)setError((e as Error).message);}finally{if(scopeRef.current===scopeKey)setBusy(false);}}
  const result=detail?.result;
  function citationCards(ids:string[]){return (detail?.citations??[]).filter((c:Row)=>ids.includes(c.id)||ids.includes(c.source_ref?.id)).map((c:Row)=><details key={c.id} className="research-citation"><summary>查看已读原文 · {c.candidate_hash?'候选正文':c.node_id?'章节段落':c.source_ref?.type??'原文'} · {c.start_cp}–{c.end_cp}</summary><pre className="research-artifact">{c.excerpt}</pre>{c.source_ref&&<SourceCard pid={pid} source={c.source_ref}/ >}{c.section_id&&!c.candidate_hash&&<button onClick={()=>navigateWorkspace(pid,{page:'editor',sectionId:c.section_id,revisionId:c.revision_id})}>查看对应章节 · {c.node_id}</button>}{c.candidate_hash&&<small>冻结候选 {c.candidate_hash}；引用对应上方原文。</small>}</details>);}
  return <details className="research-run-panel" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>研究深度与研究记录</summary>
    <div className="research-run-body">
      {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
      {settings&&policy&&<form onSubmit={e=>{e.preventDefault();void act(async()=>{const saved=await send(`/projects/${pid}/research-policy`,policy,'PUT');if(scopeRef.current!==scopeKey)return;dirty.current=false;setPolicy(saved);setServerPolicy(saved);setNotice('已保存，新任务使用这组研究设置。');});}}>
        <div className="research-run-controls"><label>研究深度<select aria-label="研究深度" value={policy.depth} disabled={busy} onChange={e=>editPolicy({...policy,depth:e.target.value})}><option value="auto">自动调用专家</option><option value="standard">标准</option><option value="deep">深入</option></select></label>
          <label>最多委派专家<input aria-label="最多委派专家" type="number" min="1" max="3" step="1" value={policy.max_delegations} onChange={e=>editPolicy({...policy,max_delegations:Number(e.target.value)})}/></label>
          <label>单次研究费用上限<input aria-label="研究费用上限" type="number" min="0.01" step="0.1" placeholder="沿用父任务预算的35%" value={policy.budget_limit??''} onChange={e=>editPolicy({...policy,budget_limit:e.target.value===''?null:Number(e.target.value)})}/></label>
          <button type="submit" disabled={busy}>保存研究设置</button>{dirty.current&&<button type="button" onClick={()=>{dirty.current=false;setPolicy(serverPolicy);}}>放弃修改</button>}</div>
        {policy.max_delegations===1&&<p>当前额度仅安排一名研究专家，结果将标明未完成独立反查。</p>}
        <p>{health?.quality_verified?'本项目已有研究深度对照评审通过记录。':'本项目尚无已通过的研究深度质量对照评审。'}</p>
        <small>自动模式会在有资料的写作、取材、整篇核查和助手研究中安排专家；润写、翻译和普通对话沿用直接处理。深入模式始终安排研究。专家共享本次额度，已开始的任务沿用提交时的设置。</small>
      </form>}
      <details><summary>发起资料研究或跨章核查</summary><form onSubmit={e=>{e.preventDefault();void act(async()=>{
        const sections=cross?await api(`/projects/${pid}/sections`):[];
        const versions=Object.fromEntries(sections.filter((s:Row)=>s.current_revision_id&&(!sectionId||s.id===sectionId)).map((s:Row)=>[s.id,s.current_revision_id]));
        const task=await send(path,{question,source_refs:refs,section_versions:versions,mode:cross?'cross_chapter_review':'paper_research'});
        if(scopeRef.current!==scopeKey)return;
        setNotice(`研究已提交，可在任务中心查看进度（${String(task.id).slice(0,8)}）。`);setQuestion('');
      });}}>
        <label>研究问题<textarea required maxLength={30000} value={question} onChange={e=>setQuestion(e.target.value)} placeholder="例如：核对不同章节对实验条件、术语和数值的描述，并列出无法证实的主张。"/></label>
        <ProductPicker pid={pid} value={refs} onChange={setRefs} disabled={busy}/>
        <label><input type="checkbox" checked={cross} onChange={e=>setCross(e.target.checked)}/>核查{sectionId?'当前章节':'所有已有章节'}的冻结正文版本</label>
        <button type="submit" disabled={busy||!question.trim()||(!refs.length&&!cross)}>开始研究</button>
      </form></details>
      <label>研究记录<select aria-label="研究记录" value={selected} onChange={e=>{++requestVersion.current;setSelected(e.target.value);setDetail(null);setAction('');setArtifact(null);}}><option value="">选择研究记录</option>{runs.map(r=><option key={r.id} value={r.id}>{r.created_at.slice(0,16)} · {names[r.status]??r.status} · {r.mode==='cross_chapter_review'?'跨章核查':r.mode==='assistant_research'?'研究助手':'资料研究'}</option>)}</select></label>
      {selected&&detail&&<article>
        <p><strong>{names[detail.status]??detail.status}</strong> · 模型 {detail.counts.model_responses} 次 · 读取 {detail.counts.business_tools} 次 · 费用与预留 {Number(detail.charged).toFixed(4)}</p>
        {action&&<p role="status">{action}</p>}
        {detail.pause_reason&&<p role="status">{detail.pause_reason}</p>}
        <AgentCommunication data={detail.collaboration} />
        <div className="research-run-controls"><button disabled={busy||!['paused','budget_blocked','awaiting_input','failed'].includes(detail.status)} onClick={()=>void act(async()=>{await send(`${path}/${selected}/resume`);})}>续接研究</button><button disabled={busy||!['queued','running'].includes(detail.status)} onClick={()=>void act(async()=>{await send(`${path}/${selected}/cancel`);})}>取消研究</button></div>
        {result&&<><p>{result.summary}</p><p>核验：{result.verification?.independent_review?'已完成独立专家反查':'尚未完成独立反查'}{result.status==='limited'?'；以下为部分结果':''}</p><h4>问题覆盖</h4><ul>{result.questions.map((q:Row)=><li key={q.id}>{q.question} · {{covered:'有依据',partial:'部分覆盖',missing:'缺少依据'}[q.coverage as string]??q.coverage}{citationCards([...(q.evidence_ids??[]),...(q.passage_ids??[])])}</li>)}</ul>
          <h4>研究发现（待核验分析）</h4>{result.findings.map((f:Row)=><article key={f.id}><p>{f.statement} · 支持状态：{{supported:'有原文支持',partial:'部分支持',contradicted:'与原文矛盾',unknown:'尚不明确'}[f.support as string]??f.support}</p>{f.conditions?.length>0&&<p>条件：{f.conditions.join('；')}</p>}<small>依据：{[...f.evidence_ids,...f.passage_ids].join('、')||'尚无原文支持'}</small>{citationCards([...f.evidence_ids,...f.passage_ids])}{(detail.source_refs??[]).filter((s:SourceRef)=>f.evidence_ids.includes(s.id)).map((s:SourceRef)=><SourceCard key={`${s.type}:${s.id}`} pid={pid} source={s}/>)}</article>)}
          <h4>矛盾与冲突</h4>{result.contradictions?.length?result.contradictions.map((c:Row,i:number)=><article key={i}><p>{c.statement??c.reason??c.description??JSON.stringify(c)}</p>{citationCards([...(c.evidence_ids??[]),...(c.passage_ids??[])])}</article>):<p>本次报告未列出矛盾。</p>}
          <h4>剩余缺口</h4><ul>{result.gaps.map((g:Row)=><li key={g.id}>{g.blocking?'阻塞：':''}{g.reason}；{g.required_action}</li>)}</ul>
          <details><summary>实际读取范围</summary>{citationCards((detail.citations??[]).map((c:Row)=>c.id))}{!detail.citations?.length&&<p>尚无可展示的原文片段。</p>}</details></>}
        <details><summary>专家与研究产物</summary><ul>{detail.executions.map((x:Row)=><li key={x.id}>{{coordinator:'研究协调者',literature:'文献研究员',project:'项目实现研究员',evidence_critic:'证据反查员'}[x.role as string]??x.role} · {names[x.status]??x.status}{x.counts&&<small> · 模型 {x.counts.model??0} 次 · 读取 {x.counts.business_tool??0} 次</small>}{x.report&&<details><summary>查看专家报告（待核验分析）</summary><pre className="research-artifact">{x.report}</pre></details>}</li>)}</ul>
          {detail.artifacts.map((a:Row)=><button key={a.id} onClick={()=>void act(async()=>{const value=await api(`${path}/${selected}/artifacts/${a.id}`);if(scopeRef.current===scopeKey&&selectionRef.current===selected)setArtifact(value);})}>{a.path} · 版本 {a.revision}</button>)}
          {artifact&&<pre className="research-artifact">{artifact.text}</pre>}
        </details>
        <details><summary>读取与模型记录</summary><ul>{detail.operations.map((o:Row)=><li key={o.id}>{o.purpose} · {names[o.state]??o.state}{o.tool_observation_id&&<small> · 已登记原文读取</small>}</li>)}</ul></details>
        <details><summary>已读来源</summary>{(detail.source_refs??[]).map((source:SourceRef)=><SourceCard key={`${source.type}:${source.id}:${source.version}`} pid={pid} source={source}/>)}</details>
      </article>}
      {refs.map((ref,index)=><SourceCard key={index} pid={pid} source={ref}/>)}
    </div>
  </details>;
}
