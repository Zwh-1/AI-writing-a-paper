import { FriendlyData, TextFields } from './SettingsFields';
import { useEffect, useState } from 'react';
import { api, send } from '../client';

type Row = Record<string, any>;
const pretty = (value: unknown) => JSON.stringify(value, null, 2);

export default function OptimizationControls({ pid }: { pid: string }) {
  const [settings, setSettings] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [taskId, setTaskId] = useState(''), [trace, setTrace] = useState<Row | null>(null), [receipt, setReceipt] = useState<Row | null>(null);
  const [experimentId, setExperimentId] = useState(''), [report, setReport] = useState<Row | null>(null), [revealed, setRevealed] = useState(false);
  const [axis, setAxis] = useState('retrieval'), [cases, setCases] = useState('[]'), [budget, setBudget] = useState('0');
  const [repetitions, setRepetitions] = useState(1), [order, setOrder] = useState('alternating');
  const [thresholds, setThresholds] = useState({ minimum_cases: 1, citation_support_delta_floor: 0, critical_omission_limit: 0, unsupported_claim_limit: 0, cost_ceiling: 0, time_ceiling_seconds: 3600 });
  const [reviewer, setReviewer] = useState(''), [itemId, setItemId] = useState('');
  const [annotation, setAnnotation] = useState(pretty({ checked_citations: 0, supported_citations: 0, critical_omissions: 0, unsupported_claims: 0, author_edit_characters: 0, reasons: [] }));
  useEffect(() => { let alive = true; api('/ai-runtime/optimization').then(value => { if (alive) setSettings(value); }).catch(e => { if (alive) setError(e.message); }); return () => { alive = false; }; }, []);
  useEffect(() => { setTrace(null); setReceipt(null); setReport(null); setExperimentId(''); setItemId(''); setRevealed(false); }, [pid]);
  async function act(fn: () => Promise<void>, message: string) {
    if (busy) return; setBusy(true); setError(''); setNotice('');
    try { await fn(); setNotice(message); } catch (failure) { setError((failure as Error).message); } finally { setBusy(false); }
  }
  const path = `/ai-runtime/projects/${encodeURIComponent(pid)}`;
  async function loadTrace(cursor?: string) {
    const page = await api(`${path}/tasks/${encodeURIComponent(taskId.trim())}/trace?limit=50${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`);
    setTrace(cursor ? { ...page, items: [...(trace?.items || []), ...page.items] } : page);
  }
  return <div className="research-preferences"><h3>检索与原文阅读</h3>
    {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
    {settings && <fieldset className="settings-fieldset" disabled={busy}><legend>新任务策略</legend>
      <label className="checkbox"><input type="checkbox" checked={settings.enabled} onChange={e => void act(async () => setSettings(await send('/ai-runtime/optimization', { enabled: e.target.checked }, 'PUT')), '新任务策略已保存。')} />启用按问题检索、原文补读和相关记忆选取</label>
      <p>根据研究问题选取相关资料，补读原文，并保留阅读位置和选取记录。</p>
      <label>任务总时限（秒，留空表示不限）<input type="number" min={30} max={604800} value={settings.execution_policy.total_timeout_seconds ?? ''} onChange={e => setSettings({ ...settings, execution_policy: { ...settings.execution_policy, total_timeout_seconds: e.target.value ? Number(e.target.value) : null } })} /></label>
      <button className="btn" type="button" onClick={() => void act(async () => setSettings(await send('/ai-runtime/optimization', { execution_policy: settings.execution_policy }, 'PUT')), '时限已保存，用于新任务。')}>保存时限</button>
    </fieldset>}
    {pid && <><details><summary>查看任务的检索、阅读和请求记录</summary>
      <label>任务编号<input value={taskId} onChange={e => { setTaskId(e.target.value); setTrace(null); setReceipt(null); }} /></label>
      <button className="btn" type="button" disabled={busy || !taskId.trim()} onClick={() => void act(() => loadTrace(), '已读取本地记录。')}>读取记录</button>
      {trace && <><p>逻辑请求 {trace.logical_requests} · 实际尝试 {trace.attempt_entries} · 已开始发送 {trace.send_started}</p>
        <ul>{trace.items?.map((row: Row) => <li key={row.id}>{row.object_kind} · {row.object_id}{row.object_kind === 'context_receipt' && <button className="btn" type="button" disabled={busy} onClick={() => void act(async () => setReceipt(await api(`${path}/tasks/${encodeURIComponent(taskId.trim())}/receipts/${encodeURIComponent(row.object_id)}`)), '已核对当前来源权限。')}>查看内容</button>}</li>)}</ul>
        {trace.next_cursor && <button className="btn" disabled={busy} type="button" onClick={() => void act(() => loadTrace(trace.next_cursor), '已读取下一页。')}>下一页记录</button>}
      </>}{receipt && <FriendlyData value={receipt} />}
    </details>
    <details><summary>登记、运行与评定配对实验</summary>
      <p>登记和读取报告只访问本地记录。“开始执行”会创建任务，写作样本会使用登记的共同费用上限。候选仍需人工审阅后采用。</p>
      <label>比较项目<select value={axis} onChange={e => setAxis(e.target.value)}>{Object.entries({ retrieval: '检索排序', rerank: '片段重排', reading: '原文阅读', memory: '相关记忆', tokens: '容量计量', tools: '工具选择', context_mode: '全文与分层上下文' }).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>共同费用上限<input type="number" min={0} step="0.01" value={budget} onChange={e => setBudget(e.target.value)} /></label>
      <label>每组重复次数<input type="number" min={1} max={10} step={1} value={repetitions} onChange={e => setRepetitions(Number(e.target.value))} /></label>
      <label>执行顺序<select value={order} onChange={e => setOrder(e.target.value)}><option value="alternating">逐次交替 AB / BA</option><option value="AB">先 A 后 B</option><option value="BA">先 B 后 A</option></select></label>
      <fieldset><legend>预登记质量门槛</legend><p>门槛与样本一同冻结，执行后不能修改。费用上限与质量门槛的费用限制分别填写。</p>
        {([{ key: 'minimum_cases', label: '最少可比样本', min: 1, max: 1000, step: 1 }, { key: 'citation_support_delta_floor', label: '引用支持率差值下限（B−A）', min: -1, max: 1, step: 0.01 }, { key: 'critical_omission_limit', label: '重要遗漏数量上限', min: 0, step: 1 }, { key: 'unsupported_claim_limit', label: '无依据断言数量上限', min: 0, step: 1 }, { key: 'cost_ceiling', label: '费用门槛', min: 0, step: 0.01 }, { key: 'time_ceiling_seconds', label: '总耗时门槛（秒）', min: 0.01, step: 1 }] as const).map(field => <label key={field.key}>{field.label}<input type="number" required min={field.min} max={'max' in field ? field.max : undefined} step={field.step} value={thresholds[field.key]} onChange={e => setThresholds({ ...thresholds, [field.key]: Number(e.target.value) })} /></label>)}
      </fieldset>
      <TextFields label="实验样本与人工标注" value={cases} onChange={setCases} schema={experimentSchema} disabled={busy} />
      <p>逐项添加样本，选择任务类型并填写问题、章节和人工原文依据。尚未核对的样本请选择“尚未标注”。</p>
      <button className="btn" type="button" disabled={busy} onClick={() => void act(async () => { const result = await send(`${path}/quality-experiments`, { cases: JSON.parse(cases), axis, budget_limit: Number(budget), repetitions, order, thresholds }); setExperimentId(result.id); setReport(result); setRevealed(false); }, '实验已登记，尚未调用模型。')}>登记实验</button>
      <label>实验编号<input value={experimentId} onChange={e => { setExperimentId(e.target.value); setReport(null); setRevealed(false); }} /></label>
      <button className="btn" type="button" disabled={busy || !experimentId} onClick={() => void act(async () => { setReport(await api(`${path}/quality-experiments/${encodeURIComponent(experimentId)}?blind=true`)); setRevealed(false); }, '已读取盲评报告。')}>读取盲评报告</button>
      <button className="btn" type="button" disabled={busy || !experimentId} onClick={() => void act(async () => setReport(await send(`${path}/quality-experiments/${encodeURIComponent(experimentId)}/execute`, {})), '实验任务已入队，共同预算已绑定。')}>开始执行登记实验</button>
      {report && <><p>状态：{report.status} · 人工评价{report.human_evaluation_complete ? '完整' : '尚未完整'} · 质量门槛{report.quality_verified ? '通过' : '尚未通过'}</p>
        <ul>{report.items?.map((item: Row) => <li key={item.id}>{item.blind_label || item.id} · {item.status} · 费用占用 {item.budget_occupancy}<details><summary>候选与评价依据</summary><FriendlyData value={item.result} /></details></li>)}</ul>
        <label>评定样本<select value={itemId} onChange={e => setItemId(e.target.value)}><option value="">请选择</option>{report.items?.filter((item: Row) => item.status === 'succeeded').map((item: Row) => <option key={item.id} value={item.id}>{item.blind_label || item.id}</option>)}</select></label>
        <label>评价人<input value={reviewer} maxLength={200} onChange={e => setReviewer(e.target.value)} /></label>
        <TextFields label="人工评价与原文依据" value={annotation} onChange={setAnnotation} disabled={busy} />
        <button className="btn" type="button" disabled={busy || !itemId || !reviewer.trim()} onClick={() => void act(async () => { const item = report.items.find((row: Row) => row.id === itemId); await send(`${path}/quality-experiments/${encodeURIComponent(experimentId)}/assessments`, { item_id: itemId, candidate_hash: item.candidate_hash, reviewer, annotation: JSON.parse(annotation) }); setReport(await api(`${path}/quality-experiments/${encodeURIComponent(experimentId)}?blind=${!revealed}`)); }, '人工评价已绑定候选版本。')}>保存人工评价</button>
        <button className="btn" type="button" disabled={busy} onClick={() => void act(async () => { setReport(await api(`${path}/quality-experiments/${encodeURIComponent(experimentId)}?blind=false`)); setRevealed(true); }, '已揭示实验分组。')}>揭示分组与配对差值</button>
        {revealed && <FriendlyData value={{ axis: report.axis, pairs: report.pairs, decision: report.decision }} />}
      </>}
    </details></>}
  </div>;
}

const experimentSchema = { type: 'array', items: { type: 'object', properties: {
 case_id: { type: 'string' }, task_kind: { type: 'string' }, section_id: { type: 'string' }, question: { type: 'string', format: 'textarea' },
 source_refs: { type: 'array', items: { type: 'object', properties: { type: { type: 'string' }, id: { type: 'string' } } } },
 answerability: { type: 'string', enum: ['unlabelled', 'answerable', 'unanswerable'] }, gold: { type: 'object' }, annotator: { type: 'string' }
} } };
