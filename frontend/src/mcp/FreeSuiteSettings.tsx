import { FriendlyData, TextFields, providerSchema, localProviderSchema, fieldLabel } from '../settings/SettingsFields';
import { useEffect, useState } from 'react';
import { api, send } from '../client';
import { Row } from '../research/shared';

export default function FreeSuiteSettings({ pid, changed, track, pending }: { pid: string; changed: () => Promise<unknown>; track: (work: () => Promise<unknown>) => Promise<unknown>; pending: boolean }) {
  const root = `/projects/${pid}/integrations/mcp`;
  const [providers, setProviders] = useState<Row[]>([]), [grants, setGrants] = useState<Row[]>([]), [jobs, setJobs] = useState<Row[]>([]);
  const [selected, setSelected] = useState('M01'), [config, setConfig] = useState('{}'), [secret, setSecret] = useState('');
  const [mode, setMode] = useState('free'), [allowMetered, setAllowMetered] = useState(false);
  const [subject, setSubject] = useState(''), [token, setToken] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false);
  const [permissions, setPermissions] = useState<string[]>([]), [backupKey, setBackupKey] = useState('');
  const [cancelIntent, setCancelIntent] = useState<Row | null>(null);
  const [backupBundle, setBackupBundle] = useState<Row | null>(null), [backupRef, setBackupRef] = useState(''), [originProject, setOriginProject] = useState('');
  const [backupPreview, setBackupPreview] = useState<Row | null>(null);
  const [jobResult, setJobResult] = useState<Row | null>(null), [jobKind, setJobKind] = useState('note'), [jobPreview, setJobPreview] = useState<Row | null>(null);
  const importLabels: Record<string, string> = { note: '待核对笔记', references: '书目', file: '资料', asset: '资产', parse_candidate: '解析候选', rule_candidates: '规则候选', terminology: '术语', graph_candidates: '图谱候选', wiki_candidate: 'Wiki候选', manuscript_candidate: '正文候选', annotations: '阅读批注', external_memory: '外部记忆', skill: '工作流技能', statistics_recipe: '可复算统计配方', mentor_tasks: '导师待办' };
  const load = async () => {
    const [p, g, j, usage] = await Promise.all([api(root + '/providers'), api(root + '/server-grants'), api(root + '/jobs'), api(root + '/usage-policy')]);
    setProviders(p); setGrants(g); setJobs(j); setAllowMetered(usage.allow_metered_api);
  };
  useEffect(() => { void load().catch(error => setNotice(String(error))); }, [root]);
  const provider = providers.find(value => value.id === selected);
  useEffect(() => { setConfig(JSON.stringify(provider?.config || {}, null, 2)); setMode(provider?.mode || 'free'); }, [selected, provider?.revision]);
  const run = async (work: () => Promise<unknown>) => {
    setBusy(true); setNotice('');
    try { await work(); await load(); await changed(); } catch (error) { setNotice(String(error)); } finally { setBusy(false); }
  };
  return <details><summary>免费能力、提供方与外部客户端授权</summary>
    <p>本地与免费能力可直接配置。API支持免费额度或按调用量计费；需要订阅、会员的服务保留Demo。API返回结果仍需核对，Demo不能作为真实报告采用。</p>
    <label><input type="checkbox" checked={allowMetered} disabled={busy || pending} onChange={e => {
      const next = e.target.checked; setAllowMetered(next);
      void run(async () => { try { await send(root + '/usage-policy', { allow_metered_api: next }, 'PUT'); } catch (error) { setAllowMetered(!next); throw error; } });
    }} />允许按调用量计费的API（仍受项目预算、单项预算和价格依据约束）</label>
    <button className="btn primary" disabled={busy || pending} onClick={() => void run(async () => { const value = await track(() => send(root + '/builtin/free-suite')); if (value) setNotice('免费套件配置完成。请选择服务以查看最新目录。'); })}>启用完整免费套件</button>
    {notice && <p role="status">{notice}</p>}
    <label>提供方<select aria-label="提供方" style={{ width: '100%', maxWidth: '100%' }} value={selected} onChange={e => setSelected(e.target.value)}>{providers.map(value => <option key={value.id} value={value.id}>{value.id} · {value.title} · {value.mode === 'demo' ? 'Demo / 零外部调用' : value.mode === 'api' ? 'API' : '免费'}</option>)}</select></label>
    {provider && <><p>每次调用预留上限：{provider.price_per_call} {provider.currency} · 配置 v{provider.revision}</p><p>来源：{provider.configured_source || provider.source}。{provider.behavior}</p><p>使用条件：{String(provider.requires).split(",").map(value => fieldLabel(value)).join("、")}</p>
      <label>执行方式<select aria-label="执行方式" value={mode} disabled={busy} onChange={e => { setMode(e.target.value); if (e.target.value === "api") setConfig(JSON.stringify({ access_model: "free_api", subscription_required: false, currency: "CNY", price_per_call: "0", max_cost: "0", allowed_origins: [], ...JSON.parse(config) })); }}>{(provider.supported_modes || ['free', 'demo']).map((value: string) => <option key={value} value={value}>{value === 'api' ? 'API（免费或按调用量计费）' : value === 'demo' ? 'Demo（订阅、会员或暂未配置）' : '本地 / 免费实现'}</option>)}</select></label>
      {mode === 'api' && <p>填写服务地址、计费方式和费用上限。服务密钥在下方凭据框单独保存；保存后重新启用套件。</p>}
      <TextFields key={selected + mode} label="服务配置" value={config} onChange={setConfig} schema={mode === "api" ? providerSchema : localProviderSchema(selected)} disabled={busy} />
      <button className="btn" disabled={busy} onClick={() => void run(async () => { await send(root + `/providers/${selected}`, { mode, config: JSON.parse(config), expected_revision: provider.revision }, 'PUT'); setNotice('已保存；请重新启用免费套件以刷新绑定和目录。'); })}>保存提供方配置</button>
      <label>提供方凭据<input type="password" value={secret} autoComplete="new-password" onChange={e => setSecret(e.target.value)} /></label>
      <button className="btn" disabled={busy || !secret} onClick={() => void run(async () => { await send(root + `/providers/${selected}/credentials`, { secret }, 'PUT'); setSecret(''); setNotice('凭据已加密保存。'); })}>加密保存凭据</button></>}
    <details><summary>加密备份与恢复</summary><p>输入32字节密钥的 Base64；恢复备份时需要同一密钥，请自行保存副本。传输限制5MiB，大项目使用项目原有导出功能。</p><input type="password" aria-label="备份密钥" value={backupKey} onChange={e => setBackupKey(e.target.value)} /><button className="btn" disabled={busy || !backupKey} onClick={() => void run(async () => { await send(root + '/storage-key', { secret: backupKey }, 'PUT'); setBackupKey(''); setNotice('备份密钥已保存；请重新启用免费套件以刷新授权。'); })}>保存密钥</button>
      <button className="btn" disabled={busy} onClick={() => void run(async () => { setBackupBundle(await send(root + '/backup/bundle')); setNotice('已生成项目备份资产。在备份服务中选择此备份，预览并批准上传。'); })}>生成备份资产</button>
      {backupBundle && <FriendlyData value={backupBundle} />}
      <button className="btn" disabled={busy} onClick={() => void run(async () => { const value = await send(root + '/backup/fetch'); setBackupRef(JSON.stringify(value.file_ref)); setBackupPreview(null); setNotice('已读取备份服务中的加密文件；尚未恢复。'); })}>读取云端加密备份</button>
      <TextFields label="选择要恢复的备份" value={backupRef || "{}"} onChange={value => { setBackupRef(value); setBackupPreview(null); }} schema={{ type: "object", properties: { type: { type: "string", enum: ["asset", "file"] }, id: { type: "string" }, version: { type: "string" } } }} />
      <label>原项目ID（跨项目恢复时填写）<input value={originProject} onChange={e => { setOriginProject(e.target.value); setBackupPreview(null); }} /></label>
      <button className="btn" disabled={busy || !backupRef} onClick={() => void run(async () => { setBackupPreview(await send(root + '/backup/preview', { file_ref: JSON.parse(backupRef), origin_project_id: originProject || pid })); })}>校验并预览备份</button>
      {backupPreview && <><FriendlyData value={backupPreview} /><button className="btn" disabled={busy} onClick={() => void run(async () => { const result = await send(root + '/backup/restore', { file_ref: JSON.parse(backupRef), origin_project_id: originProject || pid, expected_sha256: backupPreview.sha256 }); setBackupPreview(null); setNotice(`已恢复到独立项目：${result.project_id || result.project?.id || '请刷新项目列表'}。恢复后的外部连接需重新配置授权。`); })}>确认恢复到独立项目</button></>}
    </details>
    <h4>远端长任务</h4>{!jobs.length && <p>暂无长任务。支持长任务的服务需要在绑定策略中登记状态和取消工具。</p>}
    {jobs.map(job => <div key={job.id}><span>{job.remote_id} · {job.state}</span><button className="btn" disabled={busy} onClick={() => void run(() => send(root + `/jobs/${job.id}/actions/status`, { request_key: crypto.randomUUID() }))}>查询状态</button><button className="btn" disabled={busy || ['completed', 'failed', 'cancelled'].includes(job.state)} onClick={() => void run(async () => { setCancelIntent(await send(root + `/jobs/${job.id}/actions/cancel-preview`, { request_key: crypto.randomUUID() })); })}>预览远端取消</button>{job.state === 'completed' && <button className="btn" disabled={busy} onClick={() => void run(async () => { setJobResult({ job, result: await api(root + `/jobs/${job.id}/result`) }); setJobKind('note'); setJobPreview(null); })}>查看最终结果与采用方式</button>}</div>)}
    {jobResult && <div><FriendlyData value={jobResult.result} /><label>最终结果用途<select value={jobKind} onChange={e => { setJobKind(e.target.value); setJobPreview(null); }}>{(jobResult.result.adoption_targets || ['note']).map((kind: string) => <option key={kind} value={kind}>{importLabels[kind] || kind}</option>)}</select></label><button className="btn" disabled={busy} onClick={() => void run(async () => { setJobPreview(await send(root + '/imports/preview', { call_id: jobResult.job.call_id, kind: jobKind })); })}>预览最终结果采用</button>{jobPreview && <><FriendlyData value={jobPreview} /><button className="btn" disabled={busy} onClick={() => void run(async () => { const receipt = await send(root + '/imports', jobPreview); setJobPreview(null); setNotice(`已采用最终结果：${receipt.objects.length}个领域对象。`); })}>确认采用最终结果</button></>}</div>}
    {cancelIntent && <div><FriendlyData value={cancelIntent.intent.target_json} /><button className="btn" disabled={busy} onClick={() => void run(async () => { await send(root + `/write-intents/${cancelIntent.intent.id}/decision`, { decision: 'approve' }); await send(root + `/jobs/${cancelIntent.job_id}/actions/cancel`, { request_key: cancelIntent.request_key, intent_id: cancelIntent.intent.id }); setCancelIntent(null); })}>批准这次远端取消</button><button className="btn" onClick={() => setCancelIntent(null)}>返回</button></div>}
    <h4>外部客户端授权</h4><p>授权仅限当前项目，可分别控制免费任务、编辑候选与导出下载。访问令牌只在创建时显示一次。</p>
    <label>客户端或使用者<input value={subject} onChange={e => setSubject(e.target.value)} maxLength={120} /></label>
    {['tasks:create', 'tasks:cancel', 'manuscript:propose', 'exports:read'].map(permission => <label key={permission} style={{ display: 'block' }}><input type="checkbox" checked={permissions.includes(permission)} onChange={e => setPermissions(e.target.checked ? [...permissions, permission] : permissions.filter(value => value !== permission))} />{({ "tasks:create": "创建任务", "tasks:cancel": "取消任务", "manuscript:propose": "提交正文候选", "exports:read": "下载导出文件" } as Record<string, string>)[permission]}</label>)}
    <button className="btn" disabled={busy || !subject} onClick={() => void run(async () => { const value = await send(root + '/server-grants', { subject, permissions, expires_hours: 24 }); setToken(value.token); })}>创建24小时授权</button>
    {token && <div><p>请复制保存此访问令牌：</p><code style={{ overflowWrap: 'anywhere' }}>{token}</code><button className="btn" onClick={() => setToken('')}>隐藏令牌</button></div>}
    <ul>{grants.map(grant => <li key={grant.id}>{grant.subject} · {grant.revoked ? '已撤销' : grant.expires_at}<button className="btn" disabled={busy || !!grant.revoked} onClick={() => void run(() => send(root + `/server-grants/${grant.id}`, {}, 'DELETE'))}>撤销</button></li>)}</ul>
  </details>;
}
