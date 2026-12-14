import { useEffect, useState } from "react";
import { api, send } from "./client";
import { openInvestigationMode, selectInvestigation, useInvestigation } from "./investigationContext";
import { PaperWritingButton } from "./paper/PaperWriting";
import type { Row, WorkspaceAction } from "./workspace/types";
import { normalizeInvestigation } from "./investigationSession";
import "./investigationPanel.css";

const kinds: Record<string, string> = { write: "普通写作", write_paper: "整篇写作", studio: "研究助手" };
const states: Record<string, string> = { queued: "排队中", running: "执行中", succeeded: "已完成", failed: "失败", cancelled: "已取消", incomplete: "待恢复", budget_blocked: "预算待核对", outcome_unknown: "状态待核对" };

export default function InvestigationPanel({ pid, act, onChanged, onTaskOpen }: {
  pid: string; act: WorkspaceAction; onChanged: () => void; onTaskOpen: (task: Row) => Promise<void>;
}) {
  const investigation = useInvestigation(pid);
  const [open, setOpen] = useState(false);
  const [sessions, setSessions] = useState<Row[]>([]);
  const [sections, setSections] = useState<Row[]>([]);
  const [files, setFiles] = useState<Row[]>([]);
  const [topic, setTopic] = useState("");
  const [sid, setSid] = useState("");
  const [fileIds, setFileIds] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api(`/projects/${pid}/investigations`).then(rows => { if (active) setSessions(rows.map(normalizeInvestigation)); }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [pid, investigation.id, investigation.session?.revision]);
  useEffect(() => {
    if (!open) return;
    let active = true;
    Promise.all([api(`/projects/${pid}/sections`), api(`/projects/${pid}/files`)])
      .then(([chapters, materials]) => { if (active) { setSections(chapters); setFiles(materials); } })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [pid, open]);
  useEffect(() => {
    setTopic(investigation.session?.data.topic || "");
    setSid(investigation.session?.data.section_id || "");
    setFileIds(investigation.session?.data.file_ids || []);
  }, [investigation.session?.id, investigation.session?.revision]);
  useEffect(() => {
    if (!open || !investigation.id) return;
    investigation.refresh();
    const timer = setInterval(investigation.refresh, 5000);
    return () => clearInterval(timer);
  }, [open, investigation.id, investigation.refresh]);
  async function save() {
    setBusy(true); setError("");
    try {
      const current = investigation.session;
      const session = await send(`/projects/${pid}/investigations${current ? `/${current.id}` : ""}`, {
        topic: topic.trim(), section_id: sid || null, file_ids: fileIds, goal: current?.data.goal || "quick_write",
        ...(current ? { revision: current.revision } : {}),
      }, current ? "PATCH" : "POST");
      selectInvestigation(pid, session.id);
    } catch (failure) { setError((failure as Error).message); }
    finally { setBusy(false); }
  }
  function newSession() {
    selectInvestigation(pid, ""); setTopic(""); setSid(""); setFileIds([]); setError("");
  }
  const session = investigation.session;
  return <details className="investigation-panel" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><strong>当前研究主题</strong><span>{session?.data.topic || "主题、资料、会话与任务历史"}</span><small>{session ? `${session.data.file_ids?.length ?? 0} 份资料 · ${session.tasks?.length || 0} 个任务` : "首次生成或发送时自动建立会话"}</small></summary>
    <section className="investigation-panel-body" aria-label="共享调查与任务历史">
      {(error || investigation.error) && <p role="alert">{error || investigation.error}</p>}
      <div className="investigation-panel-controls">
        <label>继续调查<select aria-label="继续调查会话" value={investigation.id} disabled={busy} onChange={event => selectInvestigation(pid, event.target.value)}>
          <option value="">开始新的调查</option>{sessions.map(row => <option key={row.id} value={row.id}>{row.data.topic}</option>)}
        </select></label>
        <button className="btn" disabled={busy} onClick={newSession}>新建调查</button>
      </div>
      <label>共享主题<textarea aria-label="共享调查主题" rows={2} maxLength={6000} value={topic} onChange={event => setTopic(event.target.value)} placeholder="三种模式持续围绕同一个主题工作"/></label>
      <label>关联章节<select aria-label="共享调查关联章节" value={sid} onChange={event => setSid(event.target.value)}>
        <option value="">整个项目</option>{sections.filter(row => row.state !== "archived").map(row => <option key={row.id} value={row.id}>{row.title}</option>)}
      </select></label>
      <details className="investigation-panel-materials"><summary>优先资料（已选 {fileIds.length}/20）</summary>
        {files.map(file => <label key={file.id}><input type="checkbox" checked={fileIds.includes(file.id)} disabled={file.egress === "local_only" || file.status !== "ready" || (!fileIds.includes(file.id) && fileIds.length >= 20)} onChange={event => setFileIds(ids => event.target.checked ? [...ids, file.id] : ids.filter(id => id !== file.id))}/>{file.name}{file.egress === "local_only" ? " · 仅本地" : file.status !== "ready" ? " · 尚未就绪" : ""}</label>)}
        {!files.length && <p>可在资料库导入项目资料。</p>}
      </details>
      <div className="investigation-panel-actions"><button className="btn" disabled={busy || investigation.loading || Boolean(investigation.error) || !topic.trim()} onClick={() => void save()}>{busy ? "保存中…" : "保存共享内容"}</button>
        <span>保存不调用模型。原有生成和发送按钮会使用已保存的主题与资料。</span>
      </div>
      {session && <div className="investigation-panel-actions" aria-label="继续当前调查">
        <button className="btn" onClick={() => openInvestigationMode(pid, "quick_write", session)}>普通写作</button>
        <PaperWritingButton pid={pid} act={act} onChanged={onChanged}/>
        <button className="btn" onClick={() => openInvestigationMode(pid, "research", session)}>研究助手</button>
      </div>}
      <div className="investigation-panel-history"><div><h3>本次调查任务</h3><button className="btn" disabled={!investigation.id || investigation.loading} onClick={investigation.refresh}>刷新任务历史</button></div>
        {session?.tasks?.length ? session.tasks.map((task: Row) => <button className="investigation-history-task" key={task.id} onClick={() => void onTaskOpen(task)}><span>{kinds[task.kind] || task.kind}</span><strong>{states[task.status] || task.status}</strong><small>{new Date(task.created_at).toLocaleString("zh-CN")}</small></button>) : <p>当前会话的普通写作、整篇写作和助手任务会统一显示在这里。</p>}
      </div>
    </section>
  </details>;
}
