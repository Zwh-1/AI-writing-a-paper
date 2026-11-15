import ExpenseEvidenceForm from './settings/ExpenseEvidenceForm';
import { FriendlyData } from './settings/SettingsFields';
import { useEffect, useRef, useState } from 'react';
import { apiUrl, api, send } from './client';
import './expenseLedger.css';
type Row = Record<string, any>;
const labels: Record<string, string> = {
  reservation: '预算预留，实际费用待核实', unsupported_cost: '金额依据待补',
  supported_estimate: '有依据的计价估算', interval_bill: '账单区间核对上界',
  group_bill: '汇总账单成员', imported_receipt: '用户导入凭证', excluded: '未纳入预算占用',
  unverified_closure: '用户确认无法核实后结转',
};
const money = (value: number | null) => value === null ? '未知' : Number(value).toFixed(8).replace(/0+$/, '').replace(/\.$/, '');

export default function ExpenseLedger({ pid, tick, onChanged }: { pid: string; tick: number; onChanged: () => void }) {
  const [snapshot, setSnapshot] = useState<{ pid: string; value: Row } | null>(null);
  const data = snapshot?.pid === pid ? snapshot.value : null;
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState('gaps');
  const [page, setPage] = useState(0);
  const [profile, setProfile] = useState('primary');
  const [picked, setPicked] = useState<string[]>([]);
  const [reason, setReason] = useState('');
  const [basis, setBasis] = useState('reserved');
  const project = useRef(pid);
  project.current = pid;
  useEffect(() => { setPage(0); setPicked([]); setError(''); setMessage(''); }, [pid]);
  useEffect(() => {
    if (!pid) return;
    const controller = new AbortController();
    setLoading(true); setError('');
    api(`/projects/${pid}/expenses?limit=40&offset=${page * 40}&filter=${filter}`, { signal: controller.signal })
      .then(result => {
        if (controller.signal.aborted) return;
        setSnapshot({ pid, value: result });
        const lastPage = Math.max(0, Math.ceil(result.filtered_count / 40) - 1);
        if (page > lastPage) setPage(lastPage);
      })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [pid, tick, page, filter]);
  const endpoint = `/projects/${pid}/expenses`;
  async function action(work: () => Promise<Row>, text: string) {
    if (busy) return;
    setBusy(true); setError(''); setMessage('');
    try { const result = await work(); if (project.current === pid) { setMessage(result.note || text); onChanged(); } }
    catch (e) { if (project.current === pid) setError((e as Error).message); }
    finally { setBusy(false); }
  }
  async function upload(url: string, file: File) {
    const body = new FormData(); body.append('file', file);
    return api(url, { method: 'POST', body });
  }
  const visible: Row[] = data?.runs || [];
  const count = data?.filtered_count || 0;
  const closable: Row[] = data?.closable_runs || [];
  const chosen = closable.filter((r: Row) => picked.includes(r.id));
  const chosenReserved = chosen.reduce((sum: number, r: Row) => sum + Number(r.reserved || 0), 0);
  const reasonLength = reason.trim().length;
  const toggle = (id: string) => setPicked(list => list.includes(id) ? list.filter(item => item !== id) : [...list, id]);
  return <section className="panel mt expense-ledger" aria-label="费用依据账本" aria-busy={loading}>
    <div className="section-heading"><h2>费用依据账本</h2><span>{data ? `${data.total_count} 次调用 · ${data.gap_count} 笔待补依据${loading ? ' · 更新中' : ''}` : error ? '读取失败' : '读取中'}</span></div>
    <p className="muted mb">计价估算、账单上界和预算预留分别统计。预留不代表实际支出，汇总账单不按请求均摊。导入文件会留存原件及 SHA-256；用户导入凭证尚未独立验真。</p>
    {error && <div role="alert" className="error-text"><p>{error}</p><button className="btn" disabled={loading} onClick={onChanged}>重新读取</button></div>}
    {message && <p role="status">{message}</p>}
    {data && <>
      <p>收费前检查：{data.policy.require_pricing_basis ? '要求完整计价依据' : '兼容模式'}；{data.policy.block_on_unresolved ? '存在待核实调用时阻止新增收费请求' : '继续保留未核实预留'}。项目币种 {data.policy.currency}。</p>
      <div className="table-wrap"><table className="data-table"><thead><tr><th>币种</th><th>预算占用</th><th>计价估算</th><th>汇总账单上界</th><th>区间账单上界</th><th>导入凭证</th><th>金额依据待补</th><th>预留</th><th>无法核实结转</th></tr></thead>
        <tbody>{Object.entries(data.by_currency).map(([currency, amount]) => { const a = amount as Row; return <tr key={currency}><td>{currency === 'UNSPECIFIED' ? '币种待核实' : currency}</td>{['budget_occupation', 'supported_estimate', 'group_bill_upper_bound', 'interval_bill_upper_bound', 'imported_receipts', 'unsupported_cost', 'reservation', 'unverified_closure'].map(k => <td key={k}>{money(a[k])}</td>)}</tr>; })}</tbody></table></div>
      <div className="actions mt mb">
        <a className="btn" href={apiUrl(`${endpoint}/export`)} download>导出全部费用与依据</a>
        <button className="btn" disabled={busy} onClick={() => void action(() => send(`${endpoint}/account-observations`), '已保存免费账单查询结果；未推断或修改单笔费用')}>查询服务商账单（免费）</button>
        <button className="btn" disabled={busy} onClick={() => void action(async () => {
          const result = await send(`/projects/${pid}/tasks/billing-reconcile`, {});
          return { note: (result.profiles || []).map((r: Row) => `${r.profile}：${r.reconciled ? '请求范围匹配，已保存账单上界' : r.reason}`).join('；') || result.message };
        }, '账单核对完成')}>核对请求范围与汇总账单</button>
      </div>
      {closable.length > 0 && <section className="expense-closure" aria-label="无法核实的调用结转">
        <div className="section-heading"><h3>无法核实的调用结转</h3><span>共 {data.closable_count} 笔 · 本批 {closable.length} 笔 · 预留 {money(closable.reduce((sum: number, r: Row) => sum + Number(r.reserved || 0), 0))} {data.policy.currency}</span></div>
        {data.closable_count > 200 && <p className="muted">每批最多结转 200 笔，登记后继续处理下一批。</p>}
        <p className="muted mb">这些调用发出后没有用量、没有服务商响应标识，也没有可匹配的账单，账本无法复算金额，长期保留会一直阻断收费任务。可以在这里给出结论：结论与口径都写入审计，结转不等于服务商账单，也不用于对外结算。</p>
        <div className="expense-closure-list">
          {closable.map((r: Row) => <label key={r.id} className="expense-closure-row">
            <input type="checkbox" checked={picked.includes(r.id)} onChange={() => toggle(r.id)} />
            <span>{r.model}<small>{new Date(r.created_at).toLocaleString('zh-CN')} · {r.status} · {r.task_kind}</small></span>
            <span className="expense-closure-amount">预留 {money(r.reserved)}<code>{r.id.slice(0, 8)}</code></span>
          </label>)}
        </div>
        <div className="actions mt">
          <button className="btn" disabled={busy} onClick={() => setPicked(closable.map((r: Row) => r.id))}>全选 {closable.length} 笔</button>
          <button className="btn" disabled={busy || !picked.length} onClick={() => setPicked([])}>清空选择</button>
          <span>已选 {chosen.length} 笔 · 预留合计 {money(chosenReserved)}</span>
        </div>
        <label className="expense-closure-reason">核实结论与原因
          <textarea aria-label="核实结论与原因" rows={2} value={reason} onChange={e => setReason(e.target.value)} placeholder="例如：10月29日批量知识维护中途中断，服务商不提供逐请求账单，用量与响应标识均无法取得" />
        </label>
        <p className={`expense-closure-hint${reasonLength < 8 ? ' warn' : ''}`} id="closure-reason-hint" role="status">
          {reasonLength < 8
            ? `核实结论至少 8 个字，当前 ${reasonLength} 字：写清是批处理中断、断网，还是服务商不提供逐请求账单，后续核对以这段结论为准。`
            : `结论已可登记，共 ${reasonLength} 字。`}
        </p>
        <div className="actions">
          <label>记账口径 <select aria-label="结转记账口径" value={basis} onChange={e => setBasis(e.target.value)}>
            <option value="reserved">按预留上界计入（预算占用不变）</option>
            <option value="zero">按 0 计入（释放预留，不视为已扣费）</option>
          </select></label>
          <button className="btn primary" disabled={busy || !chosen.length} aria-describedby="closure-reason-hint" title={reasonLength < 8 ? `核实结论至少 8 个字，当前 ${reasonLength} 字` : '登记后写入审计，可随时导出'} onClick={() => {
            if (!chosen.length) { setError('请先勾选需要结转的调用'); return; }
            if (reasonLength < 8) { setError(`核实结论至少 8 个字，当前 ${reasonLength} 字；这是一次会影响账面分类的结论，请写清原因`); return; }
            void action(async () => {
              const result = await send(`${endpoint}/close-unverifiable`, { run_ids: picked, reason: reason.trim(), amount_basis: basis });
              if (project.current === pid) { setPicked([]); setReason(''); }
              return { note: `已结转 ${result.closed} 笔，${result.basis_label}，合计 ${money(result.amount)} ${data.policy.currency}；已记入审计，服务商凭证未改动` };
            }, '结转完成');
          }}>登记结转（{chosen.length} 笔）</button>
        </div>
        {basis === 'zero' && <p className="muted">按 0 计入会把预留从预算占用中释放；日后拿到账单仍应导入逐请求凭证更正。</p>}
      </section>}
      <details className="mb"><summary>导入计价依据</summary>
        <p>选择接口并填写报价单信息，系统会关联当前模型和账号。</p>
        <div className="actions"><label>报价所属接口 <select aria-label="报价所属接口" value={profile} onChange={e => setProfile(e.target.value)}><option value="primary">主模型</option><option value="material-summary">资料总结</option><option value="gpt-fallback">GPT 备选</option><option value="image-generation">生图</option></select></label>
          <label className="btn upload-label">上传已有报价文件<input type="file" accept=".json,application/json" hidden disabled={busy} onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void action(() => upload(`${endpoint}/tariffs/${profile}`, file), '计价依据已留存'); }} /></label></div>
        <ExpenseEvidenceForm key={profile} kind="tariff" profile={profile} pending={busy} onSave={file => action(() => upload(`${endpoint}/tariffs/${profile}`, file), "计价依据已留存")} />
      </details>
      <div className="actions mb"><label>显示范围 <select aria-label="费用记录筛选" value={filter} onChange={e => { setFilter(e.target.value); setPage(0); }}><option value="gaps">待补依据</option><option value="all">全部调用</option>{Object.entries(labels).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label><span>{count} 笔</span></div>
      {visible.length ? <div className="table-wrap"><table className="data-table expense-runs"><thead><tr><th>调用 / 模型</th><th>分类与状态</th><th>Token 输入 / 输出</th><th>金额与预算占用</th><th>依据 / 凭证</th></tr></thead><tbody>{visible.map((r: Row) => <tr key={r.id}>
        <td data-label="调用 / 模型"><strong>{r.model}</strong><small>{new Date(r.created_at).toLocaleString('zh-CN')}</small><small>{r.task_kind}</small><code>{r.id}</code></td>
        <td data-label="分类与状态">{r.label}<small>{r.status}</small></td><td data-label="Token 输入 / 输出">{r.input_tokens ?? '未知'} / {r.output_tokens ?? '未知'}</td>
        <td data-label="金额与预算占用">{r.group_id ? '单笔金额未知，已归汇总账单' : `${money(r.amount)} ${r.currency || '币种待核实'}`}<small>预算占用 {money(r.budget_occupation)}</small>{r.group_id && <small>汇总金额仅计入该组首笔，其余成员不重复计入</small>}</td>
        <td data-label="依据 / 凭证"><details><summary>查看依据{r.gaps.length ? '及缺口' : ''}</summary><p>{r.base_url}</p><p>远端响应 ID：{r.remote_id || '未返回'}</p><p>服务商请求 ID：{r.provider_request_id || '未返回'}</p>{r.gaps.map((g: string) => <p key={g}>{g}</p>)}{r.error && <p>{r.error}</p>}<FriendlyData value={r.basis} />{r.basis?.evidence_id && <a className="btn" href={apiUrl(`${endpoint}/evidence/${r.basis.evidence_id}/document`)} download>下载留存凭证</a>}</details>
          {!r.group_id && !['excluded', 'imported_receipt'].includes(r.kind) && !['pending', 'sent'].includes(r.status) && <details><summary>登记请求账单</summary><ExpenseEvidenceForm kind="receipt" run={r} pending={busy} onSave={file => action(() => upload(`/usage/${r.id}/receipt`, file), "账单已留存并核对")} /><label className="btn upload-label">上传已有账单文件<input type="file" accept=".json,application/json" hidden disabled={busy} onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void action(() => upload(`/usage/${r.id}/receipt`, file), '已留存匹配凭证及原始金额，未独立验证签发真实性'); }} /></label></details>}
        </td></tr>)}</tbody></table></div> : <p className="muted">当前筛选没有费用记录。</p>}
      {count > 40 && <div className="actions mt"><button className="btn" disabled={loading || page === 0} onClick={() => setPage(p => p - 1)}>上一页</button><span>第 {page + 1} / {Math.ceil(count / 40)} 页</span><button className="btn" disabled={loading || (page + 1) * 40 >= count} onClick={() => setPage(p => p + 1)}>下一页</button></div>}
      <details className="mt"><summary>汇总账单依据（{data.groups.length} 组）</summary>{data.groups.map((g: Row) => <details key={g.id}><summary>{g.model} · {g.requests} 次请求 · 上界 {money(g.amount)} {g.currency}</summary><p>{g.label}</p><FriendlyData value={g.evidence} /></details>)}</details>
      <details className="mt"><summary>留存依据与免费查询记录（{data.evidence_records.length} 条）</summary>{data.evidence_records.map((r: Row) => <details key={r.id}><summary>{r.kind} · {new Date(r.created_at).toLocaleString('zh-CN')}</summary><EvidenceRecord pid={pid} record={r} /></details>)}</details>
      <details className="mt"><summary>逐请求账单的必填内容</summary><p>填写服务商凭证编号、请求编号、模型、币种、实际金额、计费时间和账单来源。系统会核对请求编号及模型；没有服务商请求编号时，可以填写服务商原样回传的本机请求编号。无法匹配的记录会继续保留为待核实。</p></details>
    </>}
  </section>;
}

function EvidenceRecord({ pid, record }: { pid: string; record: Row }) {
  const [value, setValue] = useState<Row | null>(null);
  const [error, setError] = useState('');
  return <><button className="btn" onClick={() => { void api(`/projects/${pid}/expenses/evidence/${record.id}`).then(setValue).catch(e => setError(e.message)); }}>读取依据</button>{record.document_sha256 && <a className="btn" href={apiUrl(`/projects/${pid}/expenses/evidence/${record.id}/document`)} download>下载原始凭证</a>}{error && <p role="alert">{error}</p>}{value && <FriendlyData value={value} />}</>;
}
