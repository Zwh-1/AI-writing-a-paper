import { useCallback, useEffect, useState } from 'react';
import { api, send } from '../client';
import { Row, TaskStatus, useStudioTask } from '../research/shared';
import FreeSuiteSettings from '../mcp/FreeSuiteSettings';

const label: Record<string, string> = { prepared: '等待执行', reserved: '已预留额度', sending: '正在调用', response_received: '正在处理结果', completed: '交互完成', failed_known: '调用失败', outcome_unknown: '执行结果未确定', needs_review: '需要核对', awaiting_input: '等待补充输入', budget_blocked: '额度不足', cancelled_before_send: '发送前已取消' };

export default function MCPSettings({ pid, businessIds }: { pid: string; businessIds?: string[] }) {
  return <MCPSettingsPanel key={pid} pid={pid} businessIds={businessIds} />;
}

function MCPSettingsPanel({ pid, businessIds }: { pid: string; businessIds?: string[] }) {
  const root = `/projects/${pid}/integrations/mcp`;
  const [servers, setServers] = useState<Row[]>([]), [bindings, setBindings] = useState<Row[]>([]), [calls, setCalls] = useState<Row[]>([]);
  const [selected, setSelected] = useState(''), [directory, setDirectory] = useState<Row | null>(null), [operation, setOperation] = useState('');
  const [argumentsText, setArguments] = useState('{}'), [result, setResult] = useState<Row | null>(null), [costs, setCosts] = useState<Row | null>(null);
  const [form, setForm] = useState({ name: '', transport: 'streamable_http', endpoint: '', command: '', args: '[]', allow_private: false, auth_mode: 'none', oauth_scopes: '', extra_origins: '' });
  const [showForm, setShowForm] = useState(false), [secret, setSecret] = useState(''), [policy, setPolicy] = useState(''), [importKind, setImportKind] = useState('note');
  const [preview, setPreview] = useState<Row | null>(null), [notice, setNotice] = useState('');
  const [capabilities, setCapabilities] = useState<Row[]>([]), [business, setBusiness] = useState('');
  const [authorization, setAuthorization] = useState<Row | null>(null), [answers, setAnswers] = useState('{}'), [writeIntent, setWriteIntent] = useState<Row | null>(null);
  const [costOffset, setCostOffset] = useState(0);
  const [receipt, setReceipt] = useState({ amount: '0', receipt_id: '', evidence: '{}' });
  const load = useCallback(async () => {
    const [s, b, c, money, domains] = await Promise.all([api(root + '/servers'), api(root + '/bindings'), api(root + '/calls'), api(root + `/costs?limit=100&offset=${costOffset}`), api(root + '/capabilities')]);
    setServers(s); setBindings(b); setCalls(c); setCosts(money); setCapabilities(domains);
  }, [root, costOffset]);
  const task = useStudioTask(load, pid + ':mcp');
  useEffect(() => { setSelected(''); setDirectory(null); setResult(null); void task.run(load); }, [load]);
  const service = servers.find(s => s.id === selected);
  const binding = bindings.find(b => b.server_id === selected && b.server_revision_id === service?.revision_id);
  const entries: Row[] = directory?.entries || [];
  const entry = entries.find(e => e.kind + ':' + e.name === operation);
  const domain = capabilities.find(value => value.id === business);
  const selectedPrice = binding?.policy.operation_prices?.[business ? 'tool:' + binding.policy.business_operations?.[business] : operation] || binding?.policy;
  const intentPrice = (() => {
    try { const target = typeof writeIntent?.target_json === 'string' ? JSON.parse(writeIntent.target_json) : writeIntent?.target_json; return binding?.policy.operation_prices?.[target?.operation?.kind + ':' + target?.operation?.name] || binding?.policy; }
    catch { return binding?.policy; }
  })();
  useEffect(() => { setPolicy(binding ? JSON.stringify(binding.policy, null, 2) : ''); }, [binding?.id, binding?.revision]);
  useEffect(() => {
    if (!authorization || !['pending', 'awaiting_user', 'exchanging'].includes(authorization.state)) return;
    const timer = window.setInterval(() => { void api(root + `/servers/${authorization.server_id}/authorization/${authorization.id}`).then(value => {
      setAuthorization({ ...value, server_id: authorization.server_id });
      if (value.state === 'authorized') { void load(); setNotice('授权完成，请重新发现目录并确认新的项目绑定。'); }
    }).catch(() => {}); }, 1000);
    return () => clearInterval(timer);
  }, [authorization, root, load]);
  const inspect = async (id: string) => {
    setSelected(id); setResult(null); setPreview(null); setOperation(''); setBusiness(''); setWriteIntent(null);
    setDirectory(await api(root + `/servers/${id}/catalog`));
    const b = bindings.find(value => value.server_id === id);
    setPolicy(b ? JSON.stringify(b.policy, null, 2) : '');
  };
  useEffect(() => {
    const pending = calls.some(c => ['prepared', 'reserved', 'sending', 'response_received'].includes(c.state));
    if (!pending) return;
    const timer = window.setInterval(() => { void load().catch(() => {}); }, 1500);
    return () => clearInterval(timer);
  }, [calls, load]);
  const run = (work: () => Promise<unknown>) => void task.run(async () => { await work(); await load(); });
  const callBody = () => ({ binding_id: binding!.id, expected_binding_revision: binding!.revision, catalog_id: directory!.id,
    operation: { kind: entry!.kind, name: entry!.name }, arguments: JSON.parse(argumentsText), purpose: 'research', source_refs: [], idempotency_key: crypto.randomUUID() });
  return <section className="studio-card" aria-labelledby="mcp-heading">
    <h3 id="mcp-heading">外部工具与资料 · MCP</h3>
    <p>内置研究服务使用当前项目后端。套件支持本地、免费及按调用量计费的API；订阅或会员服务提供明确标记的Demo。</p>
    <FreeSuiteSettings pid={pid} changed={load} track={task.run} pending={task.busy} />
    <details><summary>本页可接入的业务及合同</summary><p>业务合同已提供；具体服务、字段映射和实际业务验收需要逐项完成。</p><ul>{capabilities.filter(value => !businessIds || businessIds.includes(value.id)).map(value => <li key={value.id}>{value.id} · {value.title} · {value.configured_binding_ids.length ? '已登记绑定，待业务验收' : '待配置提供方'}<details><summary>输入与返回格式</summary><pre style={{ overflow: 'auto' }}>{JSON.stringify({ input: value.input_schema, output: value.output_schema }, null, 2)}</pre></details></li>)}</ul></details>
    <TaskStatus task={task} />
    {notice && <p role="status">{notice}</p>}
    <div className="studio-toolbar">
      <button className="btn primary" disabled={task.busy} onClick={() => void task.run(async () => {
        const queued = await send(root + '/builtin'); return queued;
      })}>启用内置研究服务</button>
      <button className="btn" disabled={task.busy} onClick={() => setShowForm(!showForm)}>添加其他服务</button>
      <button className="btn" disabled={task.busy} onClick={() => run(load)}>刷新状态</button>
    </div>
    {showForm && <form onSubmit={event => { event.preventDefault(); run(async () => {
      const input: Row = { name: form.name, transport: form.transport, auth_mode: form.auth_mode };
      if (form.transport === 'streamable_http') { input.endpoint = form.endpoint; input.allowed_origins = [...new Set([new URL(form.endpoint).origin, ...form.extra_origins.split(/\s+/).filter(Boolean).map(value => new URL(value).origin)])]; input.allow_private = form.allow_private; input.oauth_scopes = form.oauth_scopes; }
      else { input.command = form.command; input.args = JSON.parse(form.args); }
      const saved = await send(root + '/servers', input); setShowForm(false); setSelected(saved.id); setNotice('服务配置已保存，请发现目录后选择允许的能力。');
    }); }}>
      <div className="studio-toolbar">
        <label>服务名称<input required value={form.name} maxLength={120} onChange={e => setForm({ ...form, name: e.target.value })} /></label>
        <label>连接方式<select value={form.transport} onChange={e => setForm({ ...form, transport: e.target.value, auth_mode: 'none' })}><option value="streamable_http">远端 Streamable HTTP</option><option value="stdio">本地 stdio 进程</option></select></label>
        {form.transport === 'streamable_http' ? <>
          <label>服务地址<input required type="url" value={form.endpoint} onChange={e => setForm({ ...form, endpoint: e.target.value })} placeholder="https://服务域名/mcp" /></label>
          <label>认证<select value={form.auth_mode} onChange={e => setForm({ ...form, auth_mode: e.target.value })}><option value="none">公开服务</option><option value="bearer">Bearer 凭据</option><option value="oauth">OAuth / PKCE 授权</option></select></label>
          {form.auth_mode === 'oauth' && <><label>授权范围<input value={form.oauth_scopes} onChange={e => setForm({ ...form, oauth_scopes: e.target.value })} /></label><label>身份服务来源（空格分隔）<input type="text" value={form.extra_origins} placeholder="https://登录服务域名" onChange={e => setForm({ ...form, extra_origins: e.target.value })} /></label></>}
          <label><input type="checkbox" checked={form.allow_private} onChange={e => setForm({ ...form, allow_private: e.target.checked })} />此地址为我批准的本机或内网服务</label>
        </> : <>
          <label>可执行文件绝对路径<input required value={form.command} onChange={e => setForm({ ...form, command: e.target.value })} /></label>
          <label>参数数组<input value={form.args} onChange={e => setForm({ ...form, args: e.target.value })} /></label>
        </>}
      </div>
      <button className="btn" type="submit" disabled={task.busy}>保存连接配置</button>
    </form>}
    <ul>{servers.map(s => <li key={s.id} className="studio-toolbar">
      <button className="btn" aria-pressed={selected === s.id} onClick={() => run(() => inspect(s.id))}>{s.name}</button>
      <span>{s.config.builtin ? '本项目后端' : s.config.transport} · v{s.revision} · {s.state === 'enabled' ? '已启用' : '已停用'}</span>
      <button className="btn" disabled={task.busy} onClick={() => void task.run(async () => {
        return send(root + `/servers/${s.id}/catalog-refresh`, { expected_revision: s.revision });
      })}>发现能力 / 测试连接</button>
      <button className="btn" disabled={task.busy} onClick={() => run(() => send(root + `/servers/${s.id}/actions/${s.state === 'enabled' ? 'disable' : 'enable'}`, { expected_revision: s.revision }))}>{s.state === 'enabled' ? '停用服务' : '重新启用'}</button>
    </li>)}</ul>
    {service && <div>
      <h4>{service.name}的允许范围</h4>
      {service.config.auth_mode === 'oauth' && <div><button className="btn" disabled={task.busy} onClick={() => run(async () => {
        const value = await send(root + `/servers/${service.id}/authorization`, { expected_revision: service.revision }); setAuthorization({ ...value, server_id: service.id });
      })}>发起 OAuth 授权</button>{authorization && authorization.server_id === service.id && <p role="status">授权状态：{authorization.state} {authorization.authorization_url && <a href={authorization.authorization_url} target="_blank" rel="noopener noreferrer">打开服务授权页面</a>}{['pending', 'awaiting_user', 'exchanging'].includes(authorization.state) && <button className="btn" disabled={task.busy} onClick={() => run(async () => { const value = await send(root + `/servers/${service.id}/authorization/${authorization.id}/actions/cancel`); setAuthorization({ ...value, server_id: service.id }); })}>取消这次授权</button>}</p>}</div>}
      {service.config.auth_mode === 'bearer' && <div className="studio-toolbar"><label>服务凭据<input type="password" autoComplete="new-password" value={secret} onChange={e => setSecret(e.target.value)} placeholder={service.credential_configured ? '已保存；不显示原凭据' : '输入访问凭据'} /></label><button className="btn" disabled={task.busy || !secret} onClick={() => run(async () => { await send(root + `/servers/${service.id}/credentials`, { expected_revision: service.revision, secret }, 'PUT'); setSecret(''); })}>加密保存凭据</button></div>}
      {directory ? <>
        <p>已发现 {entries.length} 项能力 · 协议 {directory.protocol_version}。目录发现不代表所有业务已验收。</p>
        {!binding && <button className="btn" disabled={task.busy} onClick={() => run(async () => {
          await send(root + '/bindings', { server_revision_id: service.revision_id, policy: { allowed_operations: [], read_only: true } });
          setNotice('已创建空绑定，请在下面逐项选择并保存允许范围。');
        })}>创建项目绑定</button>}
        {binding && <>
          <fieldset><legend>允许 AI 使用的能力</legend>{entries.map(e => {
            const name = e.kind + ':' + e.name; const allowed = binding.policy.allowed_operations.includes(name);
            return <label key={name} style={{ display: 'block', overflowWrap: 'anywhere' }}><input type="checkbox" checked={allowed} disabled={task.busy || !!e.disabled} onChange={event => run(() => send(root + `/bindings/${binding.id}`, { expected_revision: binding.revision, policy: { ...binding.policy, allowed_operations: event.target.checked ? [...binding.policy.allowed_operations, name] : binding.policy.allowed_operations.filter((x: string) => x !== name) } }, 'PUT'))} />{e.kind} · {e.name} {e.disabled ? '（Schema暂不支持）' : ''}</label>;
          })}</fieldset>
          <details><summary>阶段、费用与高级范围</summary><p>每次修改会产生新绑定版本；已有任务继续受冻结范围约束。请明确服务价格与额度。</p><label>绑定策略 JSON<textarea rows={12} style={{ width: '100%', maxWidth: '100%', boxSizing: 'border-box' }} value={policy} onChange={e => setPolicy(e.target.value)} /></label><button className="btn" disabled={task.busy || !policy} onClick={() => run(() => send(root + `/bindings/${binding.id}`, { expected_revision: binding.revision, policy: JSON.parse(policy) }, 'PUT'))}>保存阶段与额度</button></details>
          <h4>调用已允许的能力</h4>
          {(domain || entry) && <p>本次调用预留上限：{selectedPrice?.price_per_call} {selectedPrice?.currency}；累计额度：{selectedPrice?.max_cost}。实际金额需账单核对。</p>}
          <label>业务用途<select value={business} onChange={e => { setBusiness(e.target.value); setArguments('{}'); }}><option value="">直接使用工具 / 资源 / 模板</option>{capabilities.filter(value => (!businessIds || businessIds.includes(value.id)) && binding.policy.business_operations?.[value.id]).map(value => <option key={value.id} value={value.id}>{value.id} · {value.title}</option>)}</select></label>
          {domain && <div><details open><summary>{domain.title}参数要求</summary><pre style={{ overflow: 'auto' }}>{JSON.stringify(domain.input_schema, null, 2)}</pre></details><label>业务参数 JSON<textarea rows={6} style={{ width: '100%' }} value={argumentsText} onChange={e => setArguments(e.target.value)} /></label><button className="btn" disabled={task.busy} onClick={() => run(async () => {
            const body = { binding_id: binding.id, expected_binding_revision: binding.revision, catalog_id: directory.id, arguments: JSON.parse(argumentsText), purpose: 'research', source_refs: [], idempotency_key: crypto.randomUUID() };
            if (binding.policy.write_operations.includes('tool:' + binding.policy.business_operations[business])) { setWriteIntent(await send(root + `/business/${business}/write-intents`, body)); return; }
            setResult(await send(root + `/business/${business}/calls`, body));
          })}>执行业务调用</button></div>}
          {!domain && <>
          <label>工具 / 资源 / 模板<select value={operation} onChange={e => { setOperation(e.target.value); setArguments('{}'); setPreview(null); }}><option value="">请选择</option>{entries.filter(e => binding.policy.allowed_operations.includes(e.kind + ':' + e.name)).map(e => <option key={e.kind + ':' + e.name} value={e.kind + ':' + e.name}>{e.kind} · {e.name}</option>)}</select></label>
          {entry && <><p>{entry.description}</p><details><summary>参数要求</summary><pre style={{ overflow: 'auto' }}>{JSON.stringify(entry.input_schema, null, 2)}</pre></details><label>参数 JSON<textarea rows={5} style={{ width: '100%', maxWidth: '100%', boxSizing: 'border-box' }} value={argumentsText} onChange={e => setArguments(e.target.value)} /></label><button className="btn" disabled={task.busy} onClick={() => run(async () => {
            const body = callBody();
            if (binding.policy.write_operations.includes(entry.kind + ':' + entry.name)) { const pending = await send(root + '/write-intents', body); setWriteIntent({ ...pending, request: body }); return; }
            const value = await send(root + '/calls', body);
            setResult(value); setNotice('调用已提交，可在下方历史记录中查看结果。');
          })}>{entry && binding.policy.write_operations.includes(entry.kind + ':' + entry.name) ? '预览外部写入' : '提交调用'}</button></>}
          </>}
          {writeIntent && <div><h4>确认本次外部写入</h4><pre style={{ overflow: 'auto' }}>{JSON.stringify(writeIntent.target_json, null, 2)}</pre><p>每次调用预留 {intentPrice?.price_per_call} {intentPrice?.currency}；授权15分钟内有效。</p><button className="btn" disabled={task.busy} onClick={() => run(async () => {
            await send(root + `/write-intents/${writeIntent.id}/decision`, { decision: 'approve' });
            setResult(await send(root + '/calls', { ...writeIntent.request, intent_id: writeIntent.id })); setWriteIntent(null);
          })}>批准并执行这次写入</button><button className="btn" onClick={() => run(async () => { await send(root + `/write-intents/${writeIntent.id}/decision`, { decision: 'reject' }); setWriteIntent(null); })}>拒绝</button></div>}
        </>}
      </> : <p>尚无目录，请先发现能力；连接失败可在任务中心查看原因。</p>}
    </div>}
    <h4>调用历史</h4>
    {!calls.length && <p>尚无调用记录。启用内置服务后，研究助手可以按问题使用获准工具。</p>}
    <ul>{calls.slice().reverse().map(c => <li key={c.id} className="studio-toolbar"><button className="btn" onClick={() => run(async () => { setResult(await api(root + `/calls/${c.id}`)); setPreview(null); })}>{c.request.operation.name}</button><span>{label[c.state] || c.state}{c.outcome === 'failed' ? ' · 业务失败' : ''}{c.error_code ? ' · ' + c.error_code : ''}</span>{!['completed', 'failed_known', 'cancelled_before_send'].includes(c.state) && <button className="btn" onClick={() => run(() => send(root + `/calls/${c.id}/actions/cancel`))}>停止后续调用</button>}</li>)}</ul>
    {result && <div><h4>调用详情</h4><p>{label[result.state] || result.state}。成功返回的内容仍需核对来源与适用范围。</p><pre style={{ overflow: 'auto', maxHeight: 420, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(result.result || result, null, 2)}</pre>
      {result.result?.demo && <p role="status">演示结果：未调用商业服务、未生成真实报告或产生费用。</p>}{result.legacy_inputs?.length > 0 && <pre>{JSON.stringify(result.legacy_inputs, null, 2)}</pre>}{result.state === 'awaiting_input' && <div><p>按上方请求ID填写答案，仅提交你确认的信息。格式：{`{"input_responses":{"请求ID":{"action":"accept","content":{...}}}}`}。拒绝可填 action: decline。</p><label>补充答案 JSON<textarea rows={6} style={{ width: '100%' }} value={answers} onChange={e => setAnswers(e.target.value)} /></label><button className="btn" disabled={task.busy} onClick={() => run(async () => { setResult(await send(root + `/calls/${result.id}/inputs`, JSON.parse(answers))); setAnswers('{}'); })}>提交这次答案并继续</button></div>}
      {costs?.entries.some((value: Row) => value.call_id === result.id && value.state === 'unknown') && <details><summary>导入本次工具账单依据</summary><label>实际金额<input inputMode="decimal" value={receipt.amount} onChange={e => setReceipt({ ...receipt, amount: e.target.value })} /></label><label>服务商凭据编号<input value={receipt.receipt_id} onChange={e => setReceipt({ ...receipt, receipt_id: e.target.value })} /></label><label>账单依据 JSON<textarea value={receipt.evidence} onChange={e => setReceipt({ ...receipt, evidence: e.target.value })} /></label><button className="btn" disabled={task.busy || !receipt.receipt_id} onClick={() => run(async () => {
        const reservation = costs!.entries.find((value: Row) => value.call_id === result.id && value.kind === 'reservation');
        await send(root + `/calls/${result.id}/cost-receipts`, { amount: receipt.amount, receipt_id: receipt.receipt_id, evidence: JSON.parse(receipt.evidence), currency: reservation.currency, expected_reservation_id: reservation.id }); setNotice('账单已登记为用户提供的依据；费用结算不会改变未知的执行结果。');
      })}>登记账单并核对预留</button></details>}
      {result.state === 'completed' && ['succeeded', 'remote_pending'].includes(result.outcome) && <><label>导入用途<select value={importKind} onChange={e => { setImportKind(e.target.value); setPreview(null); }}><option value="note">待核对笔记</option><option value="references">结构化书目</option><option value="file">原始资料</option><option value="asset">资产</option>{(result.result?.adoption_targets || []).filter((kind: string) => !["note", "references", "file", "asset"].includes(kind)).map((kind: string) => <option key={kind} value={kind}>{({parse_candidate: "解析候选", rule_candidates: "规则候选", terminology: "术语", graph_candidates: "知识图谱候选", wiki_candidate: "知识页面候选", manuscript_candidate: "正文编辑候选", annotations: "原文批注", external_memory: "外部记忆", skill: "工作流技能", statistics_recipe: "可复算统计配方", mentor_tasks: "导师待办"} as Record<string, string>)[kind] || kind}</option>)}</select></label><button className="btn" disabled={task.busy} onClick={() => run(async () => setPreview(await send(root + '/imports/preview', { call_id: result.id, kind: importKind })))}>预览导入</button>{preview && <div><p>导入为未核实内容，不自动采用到论文正文。</p><button className="btn" disabled={task.busy} onClick={() => run(async () => { const receipt = await send(root + '/imports', preview); setNotice(`已导入 ${receipt.objects.length} 个项目对象；重复提交会复用同一回执。`); setPreview(null); })}>确认导入</button></div>}</>}
    </div>}
    <details><summary>工具费用与预留</summary><p>汇总覆盖全部账本，当前每页100条，共{costs?.total_entries || 0}条。</p><button className="btn" disabled={!costOffset} onClick={() => setCostOffset(Math.max(0, costOffset - 100))}>上一页</button><button className="btn" disabled={costs?.next_offset == null} onClick={() => setCostOffset(costs?.next_offset || 0)}>下一页</button><pre style={{ overflow: "auto", maxHeight: 280 }}>{JSON.stringify(costs?.entries || [], null, 2)}</pre><pre style={{ overflow: 'auto' }}>{JSON.stringify(costs?.totals || {}, null, 2)}</pre>{costs && costs.unknown_calls > 0 && <p role="status">有 {costs.unknown_calls} 次费用未确定，保留预留，待提供方账单核对。</p>}</details>
  </section>;
}
