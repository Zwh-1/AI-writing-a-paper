import { useEffect, useState } from "react";
import { api, apiUrl, send } from "../client";
import type { Row } from "../workspace/types";

const labels: Record<string, string> = {
  school: "学校", college: "学院", major: "专业", degree: "学历层次", academic_year: "适用学年",
};
const emptyProfile = () => ({ school: "", college: "", major: "", degree: "", academic_year: "" });
const initialMetadata = () => ({
  scope_type: "school", title: "毕业论文写作与格式规范", ...emptyProfile(), version: "1.0.0",
  publisher: "", description: "", license: "按发布者说明使用",
});
function ScopeFields({ value, onChange, project = false, fields }: { value: Row; onChange: (key: string, value: string) => void; project?: boolean; fields?: string[] }) {
  return <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(210px,1fr))", gap: 12 }}>
    {Object.entries(labels).filter(([key]) => !fields || fields.includes(key)).map(([key, label]) => <label className="field" key={key}>
      <span>{project ? "项目实际" : "发布适用"}{label}</span>
      <input value={value[key] ?? ""} onChange={event => onChange(key, event.target.value)}
        placeholder={key === "academic_year" ? "例如2026或2026-2027" : ""} maxLength={120} />
    </label>)}
  </div>;
}
export default function SchoolRuleLibraryPanel({ pid, tick, onChanged }: { pid: string; tick: number; onChanged: () => void }) {
  const [items, setItems] = useState<Row[]>([]), [binding, setBinding] = useState<Row | null>(null);
  const [meta, setMeta] = useState<Row>(initialMetadata), [publishPreview, setPublishPreview] = useState<Row | null>(null);
  const [includeAuthor, setIncludeAuthor] = useState(false), [sharing, setSharing] = useState(false);
  const [importPreview, setImportPreview] = useState<Row | null>(null), [selected, setSelected] = useState("");
  const [profile, setProfile] = useState<Row>(emptyProfile), [adoption, setAdoption] = useState<Row | null>(null);
  const [sourcePolicy, setSourcePolicy] = useState("replace_sources"), [switchProfile, setSwitchProfile] = useState(false);
  const [replaceModified, setReplaceModified] = useState(false), [applicability, setApplicability] = useState(false);
  const [query, setQuery] = useState(""), [busy, setBusy] = useState(false), [error, setError] = useState(""), [message, setMessage] = useState("");
  const [withdrawReason, setWithdrawReason] = useState("");
  const refresh = async () => {
    const [catalogue, status] = await Promise.all([api(`/rule-library?q=${encodeURIComponent(query)}`), api(`/projects/${pid}/rule-library/binding`)]);
    setItems(catalogue.items); setBinding(status);
    return status;
  };
  useEffect(() => { setSelected(""); setProfile(emptyProfile()); setAdoption(null); setPublishPreview(null); setImportPreview(null); setApplicability(false); }, [pid]);
  useEffect(() => {
    let active = true;
    Promise.all([api("/rule-library"), api(`/projects/${pid}/rule-library/binding`)]).then(([catalogue, status]) => {
      if (!active) return;
      setItems(catalogue.items); setBinding(status);
      setProfile(current => current.school ? current : status.profile ?? emptyProfile());
    }).catch(cause => { if (active) setError(cause.message); });
    return () => { active = false; };
  }, [pid, tick]);
  const run = async (work: () => Promise<void>) => {
    setBusy(true); setError(""); setMessage("");
    try { await work(); } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); } finally { setBusy(false); }
  };
  const changeMeta = (key: string, value: string) => {
    setMeta(current => ({ ...current, [key]: value })); setPublishPreview(null); setSharing(false);
  };
  const changeProfile = (key: string, value: string) => { setProfile(current => ({ ...current, [key]: value })); setAdoption(null); setApplicability(false); };
  const release = items.find(item => item.id === selected);
  const update = binding?.release && items.find(item => item.status === "active" && item.id !== binding.release.id &&
    ["scope_type", "title", "school", "college", "major", "degree", "academic_year", "publisher"].every(key => item.metadata[key] === binding.release.metadata[key]) &&
    item.metadata.version.split(".").map(Number).some((value: number, index: number, parts: number[]) => value > Number(binding.release.metadata.version.split(".")[index]) && parts.slice(0, index).every((prior, at) => prior === Number(binding.release.metadata.version.split(".")[at]))));
  const publishBody = { metadata: meta, include_author_rules: includeAuthor };
  const adoptBody = { release_id: selected, profile, source_policy: sourcePolicy, switch_profile: switchProfile, replace_modified: replaceModified };
  const choose = (id: string) => {
    setSelected(id); setAdoption(null); setApplicability(false); setReplaceModified(false);
    const item = items.find(row => row.id === id);
    if (item && !binding?.profile) setProfile(Object.fromEntries(Object.keys(labels).map(key => [key, item.metadata[key] ?? ""])));
  };
  return <section className="panel mb" aria-label="学校规则包发布与使用">
    <h2>学校规则包发布与使用</h2>
    <p className="muted">将规则发布为可分享文件。其他学生导入后核对学校、专业与学年，再采用到自己的论文项目。</p>
    {binding?.binding && <p>当前项目：{binding.profile.school} · {binding.profile.major || "未限定专业"} · {binding.release?.metadata.title} V{binding.release?.metadata.version}
      {binding.release?.status === "withdrawn" && <strong>（本机已撤回，请选择可用版本）</strong>}</p>}
    {!!binding?.profile_mismatch?.length && <p className="alert">项目学校或专业资料已变化，当前采用的学校包需要重新核对。</p>}
    {update && <p>此适用范围已有新版 V{update.metadata.version}。<button className="btn" disabled={busy} onClick={() => choose(update.id)}>选择新版并核对差异</button></p>}
    {error && <p className="alert" role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    <details>
      <summary>发布当前规则，生成分享文件</summary>
      <label className="field"><span>规则包类型</span><select value={meta.scope_type} onChange={event => {
        const type = event.target.value;
        setMeta(current => ({ ...current, scope_type: type, ...(type === "general_template" ? { school: "", college: "", major: "" } : {}) }));
        setPublishPreview(null); setSharing(false);
      }}><option value="school">学校专用包</option><option value="general_template">通用待适配模板</option></select></label>
      <label className="field"><span>公开规则包名称</span><input value={meta.title} maxLength={160} onChange={event => changeMeta("title", event.target.value)} /></label>
      <ScopeFields value={meta} onChange={changeMeta} fields={meta.scope_type === "general_template" ? ["degree", "academic_year"] : undefined} />
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(210px,1fr))", gap: 12 }}>
        <label className="field"><span>发布版本</span><input value={meta.version} placeholder="1.0.0" onChange={event => changeMeta("version", event.target.value)} /></label>
        <label className="field"><span>公开发布者名称</span><input value={meta.publisher} maxLength={160} onChange={event => changeMeta("publisher", event.target.value)} /></label>
      </div>
      <label className="field"><span>适用说明与更新内容</span><textarea value={meta.description} maxLength={2000} onChange={event => changeMeta("description", event.target.value)} /></label>
      <label className="field"><span>分享使用说明</span><input value={meta.license} maxLength={160} onChange={event => changeMeta("license", event.target.value)} /></label>
      <label><input type="checkbox" checked={includeAuthor} onChange={event => { setIncludeAuthor(event.target.checked); setPublishPreview(null); setSharing(false); }} />同时分发个人补充要求（默认不包含）</label>
      <p className="muted">分享内容为已发布规则及必要摘录。原始PDF/PPT、论文正文、模型配置和费用记录不随包分发；发布者名称为自述。</p>
      <button className="btn" disabled={busy} onClick={() => void run(async () => setPublishPreview(await api(`/projects/${pid}/rule-library/publish-preview`, { method: "POST", body: JSON.stringify(publishBody) })))}>预览公开分享内容</button>
      {publishPreview && <div>
        <p>拟分发{publishPreview.rule_count}条规则、{publishPreview.source_count}项来源摘录；保留在本项目不分发{publishPreview.excluded.length}条。</p>
        <details><summary>逐条核对将分享的规则</summary>{publishPreview.rules.map((row: Row) => <p key={row.key}>{row.modality === "mandatory" ? "要求" : "建议"} · {row.scope}：{row.statement}</p>)}</details>
        <details><summary>核对将分享的必要来源摘录</summary>{publishPreview.sources.map((source: Row) => <details key={source.key}>
          <summary>{source.name} · 原页{source.original_page ?? "未登记"} · {source.text.length}字</summary><p style={{ whiteSpace: "pre-wrap" }}>{source.text}</p>
        </details>)}</details>
        <label><input type="checkbox" checked={sharing} onChange={event => setSharing(event.target.checked)} />已核对适用范围，并确认这些规则与必要摘录可以分享</label>
        <button className="btn" disabled={busy || !sharing} onClick={() => void run(async () => {
          const result = await api(`/projects/${pid}/rule-library/releases`, { method: "POST", body: JSON.stringify({ ...publishBody, expected_hash: publishPreview.hash, distribution_ack: true }) });
          await refresh(); setSelected(result.id); setMessage("已发布到本机规则包库，可下载ZIP或JSON分享给其他学生。"); setPublishPreview(null);
        })}>发布到规则包库</button>
      </div>}
    </details>
    <details>
      <summary>导入别人分享的学校规则包</summary>
      <label className="field"><span>选择学校规则包ZIP或JSON</span><input type="file" accept=".zip,.json" disabled={busy} onChange={event => {
        const file = event.target.files?.[0]; if (!file) return;
        setImportPreview(null);
        void run(async () => { const form = new FormData(); form.append("file", file); setImportPreview(await api("/rule-library/import-preview", { method: "POST", body: form })); });
      }} /></label>
      {importPreview && <div>
        <p>{importPreview.metadata.title} V{importPreview.metadata.version} · {importPreview.metadata.school || "通用待适配模板"} · {importPreview.rule_count}条规则。</p>
        <p className="muted">{importPreview.trust}。导入到库不会自动更换当前写作规范。</p>
        <button className="btn" disabled={busy} onClick={() => void run(async () => {
          const result = await api("/rule-library/imports", { method: "POST", body: JSON.stringify({ artifact_sha256: importPreview.artifact_sha256 }) });
          await refresh(); setSelected(result.id); setProfile(current => current.school ? current : Object.fromEntries(Object.keys(labels).map(key => [key, importPreview.metadata[key] ?? ""]))); setImportPreview(null); setMessage("规则包已进入本机库。请在下面核对范围并预览采用。");
        })}>导入到规则包库</button>
      </div>}
    </details>
    <details open>
      <summary>选择学校规则包，预览并用于当前项目</summary>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 12 }}>
        <input aria-label="按学校专业搜索规则包" value={query} onChange={event => setQuery(event.target.value)} placeholder="学校、学院、专业或包名称" />
        <button className="btn" disabled={busy} onClick={() => void run(async () => { await refresh(); })}>搜索规则包</button>
      </div>
      <label className="field"><span>选择学校规则包版本</span><select value={selected} onChange={event => choose(event.target.value)}>
        <option value="">请选择本机已发布或导入的版本</option>{items.map(item => <option key={item.id} value={item.id} disabled={item.status !== "active"}>
          {item.metadata.school || "通用模板"} · {item.metadata.major || "未限定专业"} · {item.metadata.academic_year || "未限定学年"} · {item.metadata.title} V{item.metadata.version}{item.status !== "active" ? "（已撤回）" : ""}
        </option>)}
      </select></label>
      {release && <div>
        <p>发布者：{release.metadata.publisher}（自述） · {release.rule_count}条规则。</p>
        <p>{release.metadata.description}</p>
        {release.status === "active" && <p><a className="btn" href={apiUrl(`/rule-library/releases/${release.id}/download?format=zip`)}>下载分享ZIP</a>{" "}<a className="btn" href={apiUrl(`/rule-library/releases/${release.id}/download?format=json`)}>下载规则JSON</a></p>}
        <ScopeFields value={profile} project onChange={changeProfile} />
        <label className="field"><span>项目原有资料规则的处理</span><select value={sourcePolicy} onChange={event => { setSourcePolicy(event.target.value); setAdoption(null); setApplicability(false); }}>
          <option value="replace_sources">采用此学校规则，原有资料规则保留在历史</option><option value="keep_sources">保留项目已有资料规则，合并后检查冲突</option>
        </select></label>
        <label><input type="checkbox" checked={switchProfile} onChange={event => { setSwitchProfile(event.target.checked); setAdoption(null); setApplicability(false); }} />本次明确切换项目的学校或适用范围</label>
        <br /><label><input type="checkbox" checked={replaceModified} onChange={event => { setReplaceModified(event.target.checked); setAdoption(null); setApplicability(false); }} />如旧包条款有本地修改，已核对并允许以所选版本替换（旧记录保留）</label>
        <p className="muted">个人补充要求保留。学校、专业或学年不匹配会阻止采用，格式冲突仍需按现有规则处理。</p>
        <button className="btn" disabled={busy || release.status !== "active"} onClick={() => void run(async () => setAdoption(await api(`/projects/${pid}/rule-library/adoption-preview`, { method: "POST", body: JSON.stringify(adoptBody) })))}>预览学校包采用差异</button>
        {adoption && <div>
          <p>将采用{adoption.incoming_rule_count}条，原有资料规则{adoption.retire_rule_ids.length}条转入历史，保留个人要求{adoption.preserved_author_rule_ids.length}条；正文不改写。</p>
          {!!adoption.project_identity_changes.length && <p>同时更新项目资料：{adoption.project_identity_changes.map((change: Row) => `${labels[change.field]}“${change.before || "未填写"}”改为“${change.after || "未填写"}”`).join("；")}。作者和研究内容保留。</p>}
          <p>相较上次采用：新增{adoption.changes.added}条、变化{adoption.changes.changed}条、移除{adoption.changes.removed}条。</p>
          {adoption.issues.map((issue: Row, index: number) => <p className="alert" key={index}>{issue.reason}{issue.field ? `：${labels[issue.field]}应为“${issue.expected}”，项目填写“${issue.actual}”` : ""}</p>)}
          <details><summary>核对将采用的规则原文</summary>{adoption.incoming_rules.map((row: Row) => <p key={row.key}>{row.modality === "mandatory" ? "要求" : "建议"}：{row.statement}{row.requires_source_review ? "（待语境核对，采用不会自动认证原件）" : ""}</p>)}</details>
          <details><summary>查看将转入历史的项目规则</summary>{adoption.retire_rules.map((row: Row) => <p key={row.id}>{row.statement}</p>)}</details>
          <label><input type="checkbox" checked={applicability} onChange={event => setApplicability(event.target.checked)} />已核对发布者、学校、专业及学年，并确认此版本适用于当前论文</label>
          <button className="btn primary" disabled={busy || !applicability || adoption.issues.length > 0} onClick={() => void run(async () => {
            const result = await send(`/projects/${pid}/rule-library/adopt`, { ...adoptBody, expected_hash: adoption.hash, applicability_ack: true });
            await refresh(); setAdoption(null); setMessage(`已采用所选学校包，当前项目规则版本V${result.package_version}。`); onChanged();
          })}>确认适用并采用学校规则包</button>
        </div>}
        <details><summary>撤回本机库中的这个版本</summary>
          <p className="muted">撤回后本机不再分发或新用此版本。已分享的离线文件需要另行通知使用者更新。</p>
          <label className="field"><span>本机撤回原因</span><textarea value={withdrawReason} onChange={event => setWithdrawReason(event.target.value)} /></label>
          <button className="btn" disabled={busy || withdrawReason.trim().length < 8 || release.status !== "active"} onClick={() => void run(async () => {
            await send(`/rule-library/releases/${release.id}/withdraw`, { expected_sha256: release.artifact_sha256, reason: withdrawReason });
            await refresh(); setAdoption(null); setMessage("该版本已从本机库撤回。"); onChanged();
          })}>撤回这个本机版本</button>
        </details>
      </div>}
      {!items.length && <p className="muted">本机还没有符合条件的学校规则包。可以从当前项目发布，或导入别人分享的ZIP/JSON。</p>}
    </details>
  </section>;
}
