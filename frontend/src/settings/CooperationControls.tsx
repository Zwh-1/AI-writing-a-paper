import { useEffect, useState } from 'react';
import { api, send } from '../client';
type Row = Record<string, any>;
const labels: Record<string,string> = { writing:'写作独立单元',summary:'资料总结分段',ocr:'OCR页面',retrieval:'检索通道',rules:'规则提取批次',parsing:'高级解析文件' };
export default function CooperationControls({ pid }: { pid:string }) {
  const [value,setValue]=useState<Row|null>(null),[metrics,setMetrics]=useState<Row|null>(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
  useEffect(()=>{let alive=true;api('/runtime/cooperation').then(v=>{if(alive)setValue(v);}).catch(e=>{if(alive)setError(e.message);});return()=>{alive=false;};},[]);
  useEffect(()=>{let alive=true;setMetrics(null);if(pid)api('/projects/'+encodeURIComponent(pid)+'/cooperation-metrics').then(v=>{if(alive)setMetrics(v);}).catch(()=>{});return()=>{alive=false;};},[pid]);
  async function save(){if(!value||busy)return;setBusy(true);setError('');setNotice('');try{setValue(await send('/runtime/cooperation',value,'PUT'));setNotice('已保存。新任务使用这些设置，已有任务继续使用创建时的策略。');}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <fieldset className="settings-fieldset" disabled={busy} aria-label="多模块协同执行"><legend>多模块协同执行</legend>
    {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
    {value&&<><label><input type="checkbox" checked={value.enabled} onChange={e=>setValue({...value,enabled:e.target.checked})}/>自动分担独立工作</label>
      <p className="muted">按全文计划分担独立正文任务，同时处理资料分段、页面和检索通道；有依赖的任务依次执行，结果统一核验和保存。</p>
      {Object.entries(labels).map(([key,label])=><label className="field" key={key}>{label}同时执行数<select value={value[key]} onChange={e=>setValue({...value,[key]:Number(e.target.value)})}>{[1,2,3].map(n=><option key={n} value={n}>{n}</option>)}</select></label>)}
      <details><summary>资源与账号限制</summary>
        {([['global_workers','全局工作容量',32],['project_workers','单项目容量',8],['model_workers','全局模型容量',16],['account_workers','默认账号容量',8],['wait_seconds','最长容量等待秒数',3600]] as const).map(([key,label,max])=><label className="field" key={key}>{label}<input type="number" min={1} max={max} value={value[key]} onChange={e=>setValue({...value,[key]:Number(e.target.value)})}/></label>)}
        <label><input type="checkbox" checked={value.model_balance} onChange={e=>setValue({...value,model_balance:e.target.checked})}/>允许按可用容量分配模型与接口</label>
        <p className="muted">在模型与接口中选择“按可用容量分配”后生效；共享同一账号的接口应设置相同资源组。实际并发还受任务、账号额度和预算约束。</p>
      </details><button type="button" className="btn" onClick={()=>void save()}>保存协同设置</button></>}
      {!!metrics?.stages?.length&&<details><summary>本项目协同记录</summary><ul>{metrics.stages.map((row:Row)=><li key={row.capability}>{labels[row.capability]||row.capability}：{row.total} 项，完成 {row.states.succeeded||0} 项{row.p50_ms!=null?'，执行中位数 '+Math.round(row.p50_ms)+' 毫秒':''}</li>)}</ul><p className="muted">{metrics.scope}</p></details>}
  </fieldset>;
}
