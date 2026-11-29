import { useEffect, useRef, useState } from "react";
import { api, collection, send } from "../client";
import ProjectRetrievalPanel from "./ProjectRetrievalPanel";
import MemoryLearningPanel from "./MemoryLearningPanel";
type Row = Record<string, any>;
const draftKey = (pid: string) => `paper-memory-draft-v1:${pid}`;
function readDraft(pid: string): Row | null {
  try {
    const value = JSON.parse(localStorage.getItem(draftKey(pid)) ?? "null");
    if (!value || value.project_id !== pid || typeof value.subject !== "string" || typeof value.text !== "string" || value.subject.length > 200 || value.text.length > 6000) return null;
    const editing = value.editing && typeof value.editing.id === "string" && Number.isInteger(value.editing.revision) && value.editing.revision > 0 && value.editing.data && typeof value.editing.data.subject === "string" ? value.editing : null;
    return { ...value, kind: ["author_decision", "working_hypothesis", "open_question"].includes(value.kind) ? value.kind : "working_hypothesis", priority: ["required", "preferred", "normal"].includes(value.priority) ? value.priority : "normal", scopeKind: ["project", "section", "conversation", "task"].includes(value.scopeKind) && (editing || ["project", "section"].includes(value.scopeKind)) ? value.scopeKind : "project", contextSectionId: typeof value.contextSectionId === "string" ? value.contextSectionId : "", bindToSection: value.bindToSection === true, editing, supersedes: Array.isArray(value.supersedes) && value.supersedes.every((id: unknown) => typeof id === "string") ? value.supersedes : [], saveIdentity: value.saveIdentity && typeof value.saveIdentity.payload === "string" && typeof value.saveIdentity.id === "string" ? value.saveIdentity : { payload: "", id: "" } };
  } catch { return null; }
}

export default function ProjectMemory({ pid, disabled = false, sectionId, sections }: { pid: string; disabled?: boolean; sectionId?: string; sections: { id: string; title: string }[] }) {
  const [draft] = useState(() => readDraft(pid));
  const [data, setData] = useState<Row | null>(null), [skills, setSkills] = useState<Row | null>(null);
  const [kind, setKind] = useState(draft?.kind ?? "author_decision"), [subject, setSubject] = useState(draft?.subject ?? ""), [text, setText] = useState(draft?.text ?? "");
  const [priority, setPriority] = useState(draft?.priority ?? "normal");
  const [scopeKind, setScopeKind] = useState(draft?.scopeKind ?? "project");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [maintenance, setMaintenance] = useState<Row | null>(null);
  const [preview, setPreview] = useState<Row | null>(null);
  const [contextSectionId, setContextSectionId] = useState(draft?.contextSectionId ?? sectionId ?? ""), [bindToSection, setBindToSection] = useState(draft?.bindToSection ?? false);
  const [editing, setEditing] = useState<Row | null>(draft?.editing ?? null), [supersedes, setSupersedes] = useState<string[]>(draft?.supersedes ?? []);
  const [offset, setOffset] = useState(0);
  const [comparisonIds, setComparisonIds] = useState(""), [comparison, setComparison] = useState<Row | null>(null);
  const [experimentBudget, setExperimentBudget] = useState(""), [experimentInstruction, setExperimentInstruction] = useState("");
  const saveIdentity = useRef(draft?.saveIdentity ?? { payload: "", id: "" });
  const [contextRecords, setContextRecords] = useState<Row | null>(null);
  const [rebaseTaskId, setRebaseTaskId] = useState(""), [rebasePlan, setRebasePlan] = useState<Row | null>(null);
  const [migration, setMigration] = useState<Row | null>(null);
  const [contextDetail, setContextDetail] = useState<Row | null>(null);
  const [legacyDetail, setLegacyDetail] = useState<Row | null>(null), [legacyEvidence, setLegacyEvidence] = useState<Row | null>(null);
  const [exported, setExported] = useState<Row | null>(null);
  const [expanded, setExpanded] = useState<Row | null>(null);
  const expand = async (memoryId: string) => {
    try { setExpanded(await api(`/projects/${pid}/memory/${memoryId}/expand`)); }
    catch (e) { setError((e as Error).message); }
  };
  const readEpoch = useRef(0);
  const [draftAvailable, setDraftAvailable] = useState(false);
  useEffect(() => { try { if (!subject && !text) { localStorage.removeItem(draftKey(pid)); setDraftAvailable(false); return; } const value = { project_id: pid, kind, subject, text, priority, scopeKind, contextSectionId, bindToSection, editing, supersedes, saveIdentity: saveIdentity.current }; const raw = JSON.stringify(value); if (raw.length > 250000) { setDraftAvailable(false); return; } localStorage.setItem(draftKey(pid), raw); setDraftAvailable(true); } catch { setDraftAvailable(false); } }, [pid, kind, subject, text, priority, scopeKind, contextSectionId, bindToSection, editing, supersedes, busy]);
  const clearForm = () => { setEditing(null); setSupersedes([]); setSubject(""); setText(""); setBindToSection(false); setPriority("normal"); setScopeKind("project"); };
  useEffect(() => { if (!editing && !bindToSection && scopeKind === "project" && !sections.some(section => section.id === contextSectionId)) setContextSectionId(sectionId ?? sections[0]?.id ?? ""); }, [sections, sectionId, contextSectionId, editing, bindToSection, scopeKind]);
  useEffect(() => setPreview(null), [contextSectionId]);
  const sectionFingerprint = JSON.stringify(sections);
  useEffect(() => setPreview(null), [sectionFingerprint]);
  const load = async () => { const epoch = ++readEpoch.current; const [memory, catalogue] = await Promise.all([api(`/projects/${pid}/memory?offset=${offset}`), api(`/projects/${pid}/skills`)]); if (epoch === readEpoch.current) { setData(memory); setSkills(catalogue); } };
  useEffect(() => { let alive = true; const epoch = ++readEpoch.current; setData(null); Promise.all([api(`/projects/${pid}/memory?offset=${offset}`), api(`/projects/${pid}/skills`)]).then(([memory, catalogue]) => { if (alive && epoch === readEpoch.current) { setData(memory); setSkills(catalogue); } }).catch(e => { if (alive) setError(e.message); }); return () => { alive = false; }; }, [pid, offset]);
  useEffect(() => { const changed = (event: Event) => { const detail = (event as CustomEvent).detail; if (detail?.project_id && detail.project_id !== pid) return; setPreview(null); void load().catch(e => setError(e.message)); }; window.addEventListener('paper-resource-changed', changed); return () => window.removeEventListener('paper-resource-changed', changed); }, [pid, offset]);
  const act = async (fn: () => Promise<unknown>, message: string) => { if (busy) return; setBusy(true); setError(""); setNotice(""); setPreview(null); try { await fn(); setNotice(message); try { await load(); } catch (refreshError) { setError("操作已完成，但界面刷新失败：" + (refreshError as Error).message); } } catch (e) { setError((e as Error).message); } finally { setBusy(false); } };
  const labels: Row = { author_decision: "作者决定", working_hypothesis: "工作假设", open_question: "待解问题", chapter_navigation: "章节导航", episode: "任务经历", procedural_experience: "操作经验" };
  return <details className="studio-card"><summary>项目记忆与技能</summary>
    <MemoryLearningPanel pid={pid} sectionId={contextSectionId||undefined} disabled={disabled || busy} onChange={() => { setPreview(null); void load().catch(e => setError(e.message)); }} />
    <ProjectRetrievalPanel pid={pid} epoch={offset} sectionId={contextSectionId||undefined} onError={setError} onChange={() => setPreview(null)}/>
    <p>保存需要跨任务保留的决定和问题。章节导航关联正文版本，正文变化后会标为过期。</p>
    {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
    {data && <fieldset disabled={busy || disabled}>
      <label>上下文章节<select value={contextSectionId} onChange={e => setContextSectionId(e.target.value)}>{contextSectionId && !sections.some(section => section.id === contextSectionId) && <option value={contextSectionId}>原章节不可用，请重新选择</option>}{!sections.length && <option value="">尚无章节</option>}{sections.map(section => <option key={section.id} value={section.id}>{section.title}</option>)}</select></label>
      <button className="btn" type="button" disabled={!contextSectionId} onClick={() => void act(async () => setPreview(await api(`/projects/${pid}/context-preview?section_id=${encodeURIComponent(contextSectionId)}`)), "上下文预览已更新")}>预览所选章上下文</button>
      {preview && <p role="status">完整读取 {preview.provided_section_ids.length} 章，其他 {preview.catalogue_section_ids.length} 章提供导航；载入 {preview.memory.items.length} 条记忆（记忆水位 {preview.memory_watermark}，与保存时的水位一致才代表该预览仍适用）。衔接层输入保守估计 {preview.input_upper_bound.toLocaleString()}，实际写作还需加入规则和证据。</p>}
      {preview && !!(preview.memory.auto_shards?.length || preview.memory.auto_exported) && <p role="status">本次已自动落盘 {preview.memory.auto_exported ?? 0} 条记忆文件、自动补读 {preview.memory.auto_shards?.length ?? 0} 条开头节选；节选不是全文，写作前仍要按句柄读原条目。</p>}
      {preview && !!preview.memory.auto_shards?.length && <details><summary>自动补读的节选（{preview.memory.auto_shards.length} 条）</summary><ul>{preview.memory.auto_shards.map((row: Row, index: number) => <li key={row.id || index}><strong>{row.subject || row.id}</strong>：第 {row.shard} 片，{row.chars}/{row.total_chars} 字<pre style={{ maxHeight: 160, overflow: "auto", whiteSpace: "pre-wrap" }}>{row.text}</pre></li>)}</ul></details>}
      {preview && !!preview.memory.deferred?.length && <details><summary>未载入的记忆（{preview.memory.deferred.length} 条）</summary><p>这些条目没有进入本次上下文预算，但写作时可凭句柄按需读取全文，不会被静默丢弃。</p><ul>{preview.memory.deferred.map((row: Row, index: number) => <li key={row.id || index}>{row.subject || row.id}：{({ unrelated: "与本任务无关", memory_budget: "超出记忆预算，可展开读取", memory_conflict_budget: "冲突组超出预算，可展开读取", stale_or_unavailable: "来源已变化或不可用", invalid: "结构无效", deleted: "已移除" } as Row)[row.reason] ?? row.reason}{row.chars ? `（${row.chars} 字）` : ""}{row.expand && <button className="btn" type="button" onClick={() => void expand(row.id)}>展开全文</button>}</li>)}</ul>{expanded && <div><p role="status">已展开 {expanded.subject}（{expanded.shards} 片，{expanded.text?.length ?? 0} 字）：{expanded.notice}</p><pre style={{ maxHeight: 240, overflow: "auto", whiteSpace: "pre-wrap" }}>{expanded.text}</pre></div>}</details>}
      <label><input type="checkbox" checked={data.policy.enabled} onChange={e => void act(() => send(`/projects/${pid}/memory/policy`, { enabled: e.target.checked }, "PUT"), "记忆设置已保存，应用于新任务")} />新任务使用项目记忆</label>
      <label><input type="checkbox" checked={data.policy.auto_export !== false} onChange={e => void act(() => send(`/projects/${pid}/memory/policy`, { auto_export: e.target.checked }, "PUT"), "自动化设置已保存，下次准备上下文时生效")} />自动把放不下的记忆写成文件（无需手动导出）</label>
      <label><input type="checkbox" checked={data.policy.auto_expand !== false} onChange={e => void act(() => send(`/projects/${pid}/memory/policy`, { auto_expand: e.target.checked }, "PUT"), "自动化设置已保存，下次准备上下文时生效")} />自动补读放不下记忆的开头节选（标明非全文）</label>
      <div className="form-grid">
        <label>记忆输入上限（字节）<input type="number" min={1000} max={32000} value={data.policy.max_input_bytes} onChange={e => setData({ ...data, policy: { ...data.policy, max_input_bytes: Number(e.target.value) } })} /></label>
        <label>对话保留消息数<input type="number" min={4} max={80} value={data.policy.recent_messages} onChange={e => setData({ ...data, policy: { ...data.policy, recent_messages: Number(e.target.value) } })} /></label>
        <label>对话输入上限（字节）<input type="number" min={2000} max={64000} value={data.policy.history_input_bytes} onChange={e => setData({ ...data, policy: { ...data.policy, history_input_bytes: Number(e.target.value) } })} /></label>
      </div>
      <button className="btn" type="button" onClick={() => void act(() => send(`/projects/${pid}/memory/policy`, data.policy, "PUT"), "记忆设置已保存，应用于新任务")}>保存记忆设置</button>
      <button className="btn" type="button" onClick={() => void act(() => send(`/projects/${pid}/memory/rebuild-chapters`, {}), "章节导航已更新，未调用模型")}>重建章节导航</button>
      {!!data.conflicts.length && <p role="alert">有 {data.conflicts.length} 组作者决定主题相同，请核对并明确替代旧决定。</p>}
      <form onSubmit={e => { e.preventDefault(); const scope = scopeKind === "project" ? { kind: "project" } : scopeKind === "section" ? { kind: "section", id: contextSectionId } : editing?.data.scope; const payload = { kind, subject, text, priority, scope, supersedes, ...(editing ? { id: editing.id, expected_revision: editing.revision, section_id: bindToSection ? contextSectionId : null } : bindToSection && contextSectionId ? { section_id: contextSectionId } : {}) }; const serialized = JSON.stringify(payload); if (saveIdentity.current.payload !== serialized) saveIdentity.current = { payload: serialized, id: crypto.randomUUID() }; void act(async () => { await send(`/projects/${pid}/memory`, { ...payload, idempotency_key: saveIdentity.current.id }); saveIdentity.current = { payload: "", id: "" }; clearForm(); }, editing ? "记忆新版本已保存，旧版本保留" : "项目记忆已保存"); }}>
        {editing && <p role="status">正在编辑「{editing.data.subject}」第 {editing.revision} 版，来源与章节版本关联继续保留。</p>}
        <label>记忆类型<select value={kind} onChange={e => { setKind(e.target.value); setSupersedes([]); }}>{Object.entries(labels).filter(([id]) => !["chapter_navigation", "episode", "procedural_experience"].includes(id)).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></label>
        <label>主题<input required maxLength={200} value={subject} onChange={e => { setSubject(e.target.value); setSupersedes([]); }} /></label>
        <label>选取优先级<select value={priority} onChange={e => setPriority(e.target.value)}><option value="normal">按任务相关性选取</option><option value="preferred">优先选取</option><option value="required">必须载入（容量不足时停止任务）</option></select></label>
        <label>作用范围<select value={scopeKind} onChange={e => setScopeKind(e.target.value)}><option value="project">整个论文项目</option><option value="section" disabled={!contextSectionId}>仅所选章节</option>{editing?.data.scope?.kind === "conversation" && <option value="conversation">保留原会话或本次请求范围</option>}{editing?.data.scope?.kind === "task" && <option value="task">保留原任务范围</option>}</select></label>
        <label>内容<textarea required maxLength={6000} rows={3} value={text} onChange={e => setText(e.target.value)} /></label>
        {(subject || text) && <p role="status">{draftAvailable ? "本机草稿已暂存，尚未保存到项目。保存成功后才会参与写作。" : "当前为未提交草稿，请使用保存按钮写入项目。"}</p>}
        <label><input type="checkbox" disabled={!contextSectionId} checked={bindToSection} onChange={e => setBindToSection(e.target.checked)} />关联所选章节的当前正文版本</label>
        {kind === "author_decision" && data.entries.filter((row: Row) => row.id !== editing?.id && row.state === "current" && row.data.memory_kind === kind && row.data.subject === subject.trim()).map((row: Row) => <label key={row.id}><input type="checkbox" checked={supersedes.includes(row.id)} onChange={e => setSupersedes(e.target.checked ? [...supersedes, row.id] : supersedes.filter(id => id !== row.id))} />明确替代旧决定：{row.data.text}</label>)}
        <button className="btn primary" type="submit">{editing ? "保存记忆新版本" : "保存项目记忆"}</button>
        {(editing || supersedes.length > 0) && <button className="btn" type="button" onClick={clearForm}>取消编辑</button>}
      </form>
      <ul>{data.entries.map((row: Row) => <li key={row.id}><strong>{row.data.subject}</strong> · {labels[row.data.memory_kind] ?? "待修复条目"} · {({ required: "必须载入", preferred: "优先选取", normal: "按相关性选取" } as Row)[row.data.priority || 'normal']} · {({ current: "当前", stale: "已过期", unavailable: "来源不可用", superseded: "已替代", candidate: "待确认", invalid: "结构无效" } as Row)[row.state]}<p>{row.data.text}</p>{row.state !== "invalid" && row.data.memory_kind !== "chapter_navigation" && <button type="button" className="btn" onClick={() => { setEditing(row); setKind(row.data.memory_kind); setSubject(row.data.subject); setText(row.data.text); setPriority(row.data.priority || 'normal'); setScopeKind(row.data.scope?.kind ?? 'project'); setSupersedes([]); const bound = Object.keys(row.data.section_versions ?? {}); setBindToSection(bound.length > 0); if (bound[0]) setContextSectionId(bound[0]); }}>编辑记忆</button>}{["superseded", "candidate"].includes(row.state) && !["episode", "procedural_experience"].includes(row.data.memory_kind) && <button type="button" className="btn" onClick={() => void act(() => send(`/projects/${pid}/memory`, { id: row.id, expected_revision: row.revision, kind: row.data.memory_kind, subject: row.data.subject, text: row.data.text, action: row.state === "candidate" ? "confirm" : "restore" }), "已保存明确的状态变更，请核对冲突")}>{row.state === "candidate" ? "确认此记忆" : "明确恢复"}</button>}<button type="button" className="btn" onClick={() => void act(async () => { await send(`/projects/${pid}/memory/${row.id}?expected_revision=${row.revision}`, {}, "DELETE"); if (editing?.id === row.id) clearForm(); }, "记忆已移除，历史版本保留")}>移除记忆</button></li>)}</ul>
      <p>已保存水位 {data.watermark ?? 0}；原文保存后即可供新任务使用。</p>
      <button type="button" className="btn" onClick={() => void act(() => send(`/projects/${pid}/memory/derive`, { limit: 32 }), "已整理可追溯记忆卡，未调用模型")}>整理记忆卡</button>
      <button type="button" className="btn" disabled={busy || disabled} onClick={() => void act(async () => setExported(await send(`/projects/${pid}/memory-files/export`, { representation: "md" })), "已导出记忆文件目录；写作时按需读取，不整段塞入提示词")}>导出为记忆文件</button>
      {exported && <p role="status">已导出 {exported.entry_count} 条、合计 {exported.total_chars} 字；目录 <code>{exported.index}</code> 只列条目，正文在各分片文件中按需读取。</p>}
      <p>共 {data.total} 条记忆，本页 {data.entries.length} 条；上下文检索会在全部有效记忆中选择。</p>
      <button type="button" className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - data.limit))}>上一页记忆</button>
      <button type="button" className="btn" disabled={offset + data.limit >= data.total} onClick={() => setOffset(offset + data.limit)}>下一页记忆</button>
    </fieldset>}
    <details><summary>记忆实际使用与历史理解迁移</summary>
      <button type="button" className="btn" disabled={busy || disabled} onClick={() => void act(async () => setContextRecords(await collection(`/projects/${pid}/context-bundles`)), "已读取实际上下文记录")}>查看上下文使用记录</button>
      {contextRecords && <><ul>{contextRecords.items.map((row: Row) => <li key={row.id}>{row.stage} · 水位 {row.memory_watermark} · {({ prepared: "已准备", sent: "已提交发送", returned: "已返回，遵循情况待核验", invalidated: "已失效" } as Row)[row.state]} <button type="button" className="btn" onClick={() => void act(async () => setContextDetail(await api(`/projects/${pid}/context-bundles/${row.id}`)), "已读取该次实际上下文与提供范围")}>查看该次上下文</button></li>)}</ul>{contextRecords.next_cursor && <button type="button" className="btn" onClick={() => void act(async () => setContextRecords(await collection(`/projects/${pid}/context-bundles?before=${contextRecords.next_cursor}`)), "已读取更早的上下文记录")}>更早记录</button>}</>}
      {contextDetail && <details open><summary>该次提供范围与实际内容</summary><p>提供 {contextDetail.packet?.provided_memory_ids?.length ?? contextDetail.memory?.items?.length ?? 0} 条记忆；延期 {contextDetail.packet?.omitted_memory_ids?.length ?? contextDetail.memory?.deferred?.length ?? 0} 条。{contextDetail.unavailable_reason}</p><p>模型是否遵循仍需核验，记录本身不授予事实支持。</p><pre style={{ maxHeight: 320, overflow: "auto", whiteSpace: "pre-wrap" }}>{JSON.stringify(contextDetail.wire ?? contextDetail.packet, null, 2)}</pre></details>}
      <button type="button" className="btn" disabled={busy || disabled} onClick={() => void act(async () => setMigration(await send(`/projects/${pid}/memory/migrate-understanding`, { apply: false })), "已检查历史理解兼容性，未调用模型")}>检查历史理解</button>
      {migration && <><p>检查 {migration.records.length} 条记录；可回查的历史观察保留为导航，不直接认证新事实。</p>
        <button type="button" className="btn" disabled={busy || disabled} onClick={() => void act(async () => setMigration(await send(`/projects/${pid}/memory/migrate-understanding`, { apply: true })), "历史理解已整理为可追溯导航，原缓存版本保留")}>保存历史理解导航</button></>}
      {migration?.applied && <details><summary>历史理解导航条目</summary><ul>{migration.records.map((row: Row) => <li key={row.cache_key}>{({ navigation_only: "可回查导航", partial_navigation: "部分可回查", current_schema: "当前结构，使用前仍需校验", unrecoverable_dependencies: "来源不足，保留原记录", corrupt_packet: "结构异常，保留原记录" } as Row)[row.state]} · {row.entries.length} 条观察 {row.entries.map((id: string) => <button key={id} className="btn" type="button" onClick={() => void act(async () => { setLegacyDetail(await api(`/projects/${pid}/memory/artifacts/${encodeURIComponent(id)}`)); setLegacyEvidence(null); }, "已读取旧观察及来源关系")}>查看旧观察</button>)}</li>)}</ul></details>}
      {legacyDetail && <details open><summary>历史模型观察，待本次重新核对</summary><p>{legacyDetail.content?.observation?.summary}</p><p>{legacyDetail.content?.compatibility}</p>{legacyDetail.content?.observation?.evidence_ids?.map((id: string) => <button type="button" className="btn" key={id} onClick={() => void act(async () => setLegacyEvidence(await api(`/projects/${pid}/evidence/${encodeURIComponent(id)}`)), "已读取该观察关联的实际原文范围")}>查看关联原文</button>)}</details>}
      {legacyEvidence && <details open><summary>关联原文与读取范围</summary><pre style={{ maxHeight: 320, overflow: "auto", whiteSpace: "pre-wrap" }}>{JSON.stringify(legacyEvidence.payload ?? legacyEvidence, null, 2)}</pre></details>}
    </details>
    <details><summary>更新已停止任务的记忆上下文</summary>
      <p>先预览影响范围，再更新受影响阶段。已完成的原始响应继续保留；未核实的远端请求会阻止更新。</p>
      <label>任务编号<input value={rebaseTaskId} onChange={e => { setRebaseTaskId(e.target.value); setRebasePlan(null); }} /></label>
      <button type="button" className="btn" disabled={busy || disabled || !rebaseTaskId.trim()} onClick={() => void act(async () => setRebasePlan(await send(`/projects/${pid}/memory/rebase-task/${encodeURIComponent(rebaseTaskId.trim())}`, { apply: false })), "已预览受影响的章节与阶段")}>预览影响范围</button>
      {rebasePlan && <><p>记忆水位 {rebasePlan.old_watermark} → {rebasePlan.new_watermark}；受影响 {rebasePlan.affected_section_ids.length} 章，保留 {rebasePlan.retained_section_ids.length} 章。</p>
        <button type="button" className="btn" disabled={busy || disabled || rebasePlan.applied} onClick={() => void act(async () => setRebasePlan(await send(`/projects/${pid}/memory/rebase-task/${encodeURIComponent(rebaseTaskId.trim())}`, { apply: true, expected_watermark: rebasePlan.new_watermark })), "已更新上下文；普通任务可从任务中心继续，原生写作会重新准备受影响阶段并沿用既有预算")}>更新受影响上下文</button></>}
    </details>
    {skills && <fieldset disabled={busy || disabled}><legend>任务技能</legend>
      <label><input type="checkbox" checked={skills.policy.enabled} onChange={e => setSkills({ ...skills, policy: { ...skills.policy, enabled: e.target.checked } })} />启用技能</label>
      <label><input type="checkbox" checked={skills.policy.automatic} onChange={e => setSkills({ ...skills, policy: { ...skills.policy, automatic: e.target.checked } })} />按操作自动选择</label>
      {skills.catalogue.map((skill: Row) => <label key={skill.id}><input type="checkbox" checked={skills.policy.selected_ids.includes(skill.id)} onChange={e => setSkills({ ...skills, policy: { ...skills.policy, selected_ids: e.target.checked ? [...skills.policy.selected_ids, skill.id] : skills.policy.selected_ids.filter((id: string) => id !== skill.id) } })} />{skill.description}</label>)}
      <button className="btn" type="button" onClick={() => void act(() => send(`/projects/${pid}/skills/policy`, skills.policy, "PUT"), "技能选择已保存，应用于新任务")}>保存技能设置</button>
    </fieldset>}
    <details><summary>全文与分层模式效果对照</summary><p>填入同一份正文、来源和记忆快照下生成的任务编号，每行一个。只读取已有记录，不调用模型；未记录的用量和人工质量指标保留为空。</p>
      <details><summary>发起真实模型配对实验</summary><p>针对所选章节分别生成全文和分层候选，使用项目已有预算，会产生模型费用。不会自动采用候选；正文或来源变化后停止，两个任务共同受本次费用上限约束。</p>
        <label>本次两个任务的总费用上限（项目币种）<input type="number" min="0.001" step="0.001" value={experimentBudget} onChange={e => setExperimentBudget(e.target.value)} /></label>
        <label>相同写作指令<textarea value={experimentInstruction} onChange={e => setExperimentInstruction(e.target.value)} /></label>
        <button className="btn" type="button" disabled={busy || disabled || !contextSectionId || !(Number(experimentBudget) > 0)} onClick={() => void act(async () => { const value = await send(`/ai-runtime/projects/${pid}/context-experiments`, { section_id: contextSectionId, budget_limit: Number(experimentBudget), instruction: experimentInstruction }); setComparisonIds(value.task_ids.join("\n")); }, "已创建两个受总预算约束的写作任务，完成后可读取对照")}>按此上限开始两个模型任务</button>
      </details>
      <label>对照任务编号<textarea rows={3} value={comparisonIds} onChange={e => setComparisonIds(e.target.value)} /></label>
      <button className="btn" type="button" disabled={busy || disabled} onClick={() => void act(async () => setComparison(await send(`/ai-runtime/projects/${pid}/compare`, { task_ids: comparisonIds.split(/[\s,，]+/).filter(Boolean), comparison_axis: "context_mode" })), "已读取上下文对照记录，未调用模型")}>对照已有任务</button>
      {comparison && <><p>{comparison.paired_input_groups.filter((row: Row) => row.ready_for_human_comparison).length} 组具备人工对照条件；来源、模型或设置不一致的任务不会配为一组。</p><table><thead><tr><th>任务</th><th>模式</th><th>接口上报输入 token</th><th>接口上报输出 token</th></tr></thead><tbody>{comparison.tasks.map((row: Row) => <tr key={row.task_id}><td>{row.task_id}</td><td>{({ full_manuscript: "全文", hierarchical_v1: "分层" } as Row)[row.group] ?? "未知"}</td><td>{row.context_observations.input_tokens ?? "未记录"}</td><td>{row.context_observations.output_tokens ?? "未记录"}</td></tr>)}</tbody></table><p>引用支持、遗漏和作者修改量需人工评定；输入减少不代表语义质量已经提高。</p></>}
      {comparison && <form onSubmit={e => { e.preventDefault(); const fields = new FormData(e.currentTarget); const row = comparison.tasks.find((item: Row) => item.task_id === fields.get("task_id")); if (!row) return; void act(async () => { await send(`/ai-runtime/projects/${pid}/context-assessments`, { task_id: row.task_id, result_hash: row.result_hash, assessor: fields.get("assessor"), supported_citations: Number(fields.get("supported_citations")), checked_citations: Number(fields.get("checked_citations")), omission_count: Number(fields.get("omission_count")), author_edit_characters: Number(fields.get("author_edit_characters")), notes: fields.get("notes") }); setComparison(await send(`/ai-runtime/projects/${pid}/compare`, { task_ids: comparison.tasks.map((item: Row) => item.task_id), comparison_axis: "context_mode" })); }, "人工评价已绑定当前候选版本保存"); }}>
        <label>人工评价任务<select name="task_id">{comparison.tasks.filter((row: Row) => row.status === "succeeded").map((row: Row) => <option key={row.task_id} value={row.task_id}>{row.task_id}</option>)}</select></label>
        <label>评价者<input name="assessor" required maxLength={200} /></label>
        <label>核对引用数<input name="checked_citations" type="number" min={0} required /></label><label>原文支持的引用数<input name="supported_citations" type="number" min={0} required /></label>
        <label>遗漏项数<input name="omission_count" type="number" min={0} required /></label><label>作者实际修改字符数<input name="author_edit_characters" type="number" min={0} required /></label>
        <label>评价说明<textarea name="notes" maxLength={8000} /></label><button className="btn" type="submit" disabled={busy || disabled}>保存人工评价</button>
        <ul>{comparison.tasks.filter((row: Row) => row.human_assessment).map((row: Row) => <li key={row.task_id}>{row.task_id}：引用支持率 {row.context_observations.human_citation_support_rate == null ? "无已核对引用" : `${Math.round(row.context_observations.human_citation_support_rate * 100)}%`}，遗漏 {row.context_observations.human_omission_count} 项，修改 {row.context_observations.human_edit_amount} 字符。</li>)}</ul>
      </form>}
    </details>
    <details><summary>上下文运行记录</summary><p>可归档至少 30 天前已完成且没有未核实请求的运行记录。项目记忆、正文、来源和费用账本继续保留。</p>
      <button className="btn" disabled={busy || disabled} type="button" onClick={() => void act(async () => setMaintenance(await api(`/projects/${pid}/context-maintenance`)), "已读取归档范围")}>查看可归档记录</button>
      {maintenance && <><p>可归档 {maintenance.task_ids.length} 个任务。</p><button className="btn" disabled={busy || disabled || !maintenance.task_ids.length} type="button" onClick={() => void act(async () => { await send(`/projects/${pid}/context-maintenance/archive`, { keep_days: 30 }); setMaintenance(await api(`/projects/${pid}/context-maintenance`)); }, "运行记录已归档，可随时恢复")}>归档已完成任务记录</button>
      <ul>{maintenance.archives.map((row: Row) => <li key={row.id}>{row.created_at} · {row.tasks} 个任务 <button className="btn" disabled={busy || disabled || row.restored} type="button" onClick={() => void act(async () => { await send(`/projects/${pid}/context-maintenance/restore/${row.id}`, {}); setMaintenance(await api(`/projects/${pid}/context-maintenance`)); }, "归档记录已恢复")}>{row.restored ? "已恢复" : "恢复记录"}</button></li>)}</ul></>}
    </details>
  </details>;
}
