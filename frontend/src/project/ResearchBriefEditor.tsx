import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Sparkles, Save } from 'lucide-react';
import { send } from '../client';
import { useCommand } from '../tasks/useCommand';
import { remembered } from '../tasks/taskRepository';
import { useWorkspaceResource } from '../workspace/useWorkspaceResource';
import './researchBrief.css';

const researchFields = [['研究问题', 'question'], ['研究目标', 'objective'], ['采用的方法', 'method'], ['研究范围与限制', 'scope']];
const personalFields = [['作者', 'author'], ['学校', 'school'], ['专业', 'major'], ['指导教师', 'supervisor']];
const labels = Object.fromEntries([...researchFields, ...personalFields, ['论文题目', 'title']].map(([label, key]) => [key, label]));
const genericTitles = new Set(['我的毕业论文', '毕业论文', '新建论文', '未命名论文', '新项目']);
const creatingTasks = new Set<string>();
type Draft = Record<string, string>;
type Pending = { start: Draft; draft: Draft; replace: boolean; taskId?: string };
type Catalog = { files: { id: string; name: string; allowed: boolean; recommended: boolean; status: string }[]; snapshot: { id: string; created_at: string } | null; repository_bound: boolean };
type Evidence = { id: string; name: string; page?: number; line_start?: number; line_end?: number; quote: string };
type Generated = { brief: Draft; title?: string; gaps: string[]; warnings: string[]; provisional_fields: string[]; field_evidence: Record<string, Evidence[]> };

function pendingDraft(key: string): Pending | null {
  try { return JSON.parse(sessionStorage.getItem(key) || 'null'); }
  catch { return null; }
}

export default function ResearchBriefEditor({ project, onSave }: { project: any; onSave: (data: any) => Promise<boolean> }) {
  const pid = project.id, scope = 'brief-ai:' + pid, storageKey = 'paper-brief-draft:' + pid;
  const initial = useRef(pendingDraft(storageKey));
  const [draft, setDraft] = useState<Draft>(() => initial.current?.draft || {
    title: project.title, ...Object.fromEntries([...researchFields, ...personalFields].map(([, key]) => [key, project.brief?.[key] || ''])),
    target_words: String(project.target_words), budget: String(project.budget),
  });
  const current = useRef(draft), pending = useRef<Pending | null>(initial.current);
  const [replace, setReplace] = useState(initial.current?.replace || false), [selected, setSelected] = useState<string[]>([]), [includeRepo, setIncludeRepo] = useState(true);
  const [result, setResult] = useState<Generated | null>(null), [notice, setNotice] = useState(''), [saving, setSaving] = useState(false);
  const [awaitingHandle, setAwaitingHandle] = useState(!!initial.current && !initial.current.taskId && creatingTasks.has(pid));
  const [submissionError, setSubmissionError] = useState('');
  const initialized = useRef(false);
  const { data: catalog, error: sourceError, loading, load } = useWorkspaceResource<Catalog>(`/projects/${pid}/brief-generation/sources`, 0);
  useEffect(() => {
    if (catalog && !initialized.current) {
      initialized.current = true;
      setSelected(catalog.files.filter(f => f.recommended).map(f => f.id));
    }
  }, [catalog]);
  const persist = (value: Pending | null) => {
    try { if (value) sessionStorage.setItem(storageKey, JSON.stringify(value)); else sessionStorage.removeItem(storageKey); } catch { /* Editing remains available if browser storage is full. */ }
  };
  const change = (key: string, value: string) => {
    const next = { ...current.current, [key]: value };
    current.current = next; setDraft(next);
    if (pending.current) { pending.current.draft = next; persist(pending.current); }
  };
  const command = useCommand((value: Generated) => {
    const baseline = pending.current;
    if (!baseline || !value?.brief) return;
    const next = { ...current.current }, applied: string[] = [], kept: string[] = [];
    for (const [key, text] of Object.entries({ ...value.brief, ...(value.title ? { title: value.title } : {}) })) {
      if (!labels[key] || typeof text !== 'string' || !text.trim()) continue;
      const unchanged = next[key] === baseline.start[key];
      const replaceable = key === 'title' ? genericTitles.has(next.title.trim()) : (baseline.replace && researchFields.some(([, field]) => field === key)) || !next[key]?.trim();
      if (unchanged && replaceable) { next[key] = text; applied.push(labels[key]); }
      else kept.push(labels[key]);
    }
    current.current = next; setDraft(next); setResult(value);
    setNotice((applied.length ? `已填写${applied.join('、')}。` : '生成完成，现有填写内容已保留。') + (kept.length ? `已保留${kept.join('、')}的现有内容。` : '') + '核对后点击“保存简报”生效。');
    pending.current = null; persist(null);
  }, scope);
  useEffect(() => {
    if (command.taskId && pending.current) {
      pending.current.taskId = command.taskId; persist(pending.current);
    }
  }, [command.taskId]);
  useEffect(() => {
    // The observer may finish while the dialog is closed; retain its result handle.
    const id = initial.current?.taskId;
    if (id && !remembered(scope)) void command.run(() => Promise.resolve({ type: 'task', task_id: id }));
  }, [scope, command.run]);
  useEffect(() => {
    const ready = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (detail?.pid !== pid) return;
      setAwaitingHandle(false);
      if (detail.error) { pending.current = null; setSubmissionError(detail.error); return; }
      if (pending.current && detail.taskId) {
        pending.current.taskId = detail.taskId;
        void command.run(() => Promise.resolve({ type: 'task', task_id: detail.taskId }));
      }
    };
    window.addEventListener('paper-brief-task-ready', ready);
    return () => window.removeEventListener('paper-brief-task-ready', ready);
  }, [pid, command.run]);

  const generate = async () => {
    pending.current = { start: { ...current.current }, draft: { ...current.current }, replace }; persist(pending.current);
    setResult(null); setNotice(''); setSubmissionError('');
    await command.run(async () => {
      creatingTasks.add(pid);
      try {
        const task = await send(`/projects/${pid}/brief-generation`, {
          title: current.current.title,
          brief: Object.fromEntries([...researchFields, ...personalFields].map(([, key]) => [key, current.current[key]])),
          file_ids: selected, snapshot_id: includeRepo ? catalog?.snapshot?.id || null : null,
        });
        // Keep the handle even if this dialog closed before the POST returned.
        const retained = pendingDraft(storageKey) || pending.current;
        if (retained) persist({ ...retained, taskId: task.id });
        window.dispatchEvent(new CustomEvent('paper-brief-task-ready', { detail: { pid, taskId: task.id } }));
        return task;
      } catch (error) {
        pending.current = null; persist(null);
        window.dispatchEvent(new CustomEvent('paper-brief-task-ready', { detail: { pid, error: (error as Error).message } }));
        throw error;
      } finally { creatingTasks.delete(pid); }
    });
  };
  const save = async (event: FormEvent) => {
    event.preventDefault(); if (saving || command.busy || awaitingHandle) return;
    setSaving(true);
    try {
      const ok = await onSave({ title: draft.title, target_words: Number(draft.target_words), budget: Number(draft.budget),
        brief: { ...project.brief, ...Object.fromEntries([...researchFields, ...personalFields].map(([, key]) => [key, draft[key]])) } });
      if (ok) persist(null);
    } finally { setSaving(false); }
  };

  return <form className="research-brief-editor" onSubmit={save}>
    <section className="brief-ai-panel" aria-label="AI 整理研究简报" aria-busy={command.busy || awaitingHandle}>
      <div className="brief-ai-heading"><strong>根据论文资料自动整理</strong><button type="button" className="btn primary" disabled={command.busy || awaitingHandle || saving || loading || !!sourceError || !draft.title.trim()} onClick={() => void generate()}><Sparkles size={15} />{command.busy || awaitingHandle ? '正在生成…' : 'AI 生成并填写'}</button></div>
      <p>结合论文题目、开题报告、开发文档和毕业项目生成可编辑草稿。作者等信息仅从原文提取。</p>
      <details><summary>{loading ? '正在读取可用资料…' : `选择生成依据 · ${selected.length} 份资料${includeRepo && catalog?.snapshot ? ' + 毕业项目快照' : ''}`}</summary>
        {sourceError && <p role="alert">{sourceError}<button type="button" className="btn" onClick={() => void load()}>重新读取</button></p>}
        {catalog && <div className="brief-source-list">{catalog.files.length === 0 && <p>暂无资料。可先在资料中心上传并解析开题报告、开发文档。</p>}
          {catalog.files.map(file => <label key={file.id}><input type="checkbox" disabled={!file.allowed || command.busy} checked={selected.includes(file.id)} onChange={event => setSelected(value => event.target.checked ? [...value, file.id] : value.filter(id => id !== file.id))} /><span>{file.name}{!file.allowed && <small>（{file.status !== 'ready' ? '尚未解析完成' : '仅限本地，不能用于远端 AI'}）</small>}</span></label>)}
          {catalog.snapshot ? <label><input type="checkbox" checked={includeRepo} disabled={command.busy} onChange={event => setIncludeRepo(event.target.checked)} /><span>毕业项目快照中的开发文档与代码片段<small>采集于 {new Date(catalog.snapshot.created_at).toLocaleString()}；可在“项目联动”更新快照。</small></span></label> : <p>{catalog.repository_bound ? '毕业项目尚无允许外发的可用快照，请在项目联动完成采集并检查外发设置。' : '尚未绑定毕业项目，可在项目联动绑定并采集，或上传开发文档。'}</p>}
        </div>}
      </details>
      <label className="brief-choice"><input type="checkbox" checked={replace} disabled={command.busy} onChange={event => setReplace(event.target.checked)} />重新整理已有研究内容（默认只补齐空白项）</label>
      <small>使用已配置的主模型并计入项目 API 费用；目标字数和预算由你填写。</small>
      {command.busy && <div className="brief-ai-status" role="status">{command.phase}<button type="button" className="btn" disabled={!command.taskId} onClick={() => void command.cancel()}>取消生成</button></div>}
      {awaitingHandle && <p role="status">正在创建 AI 任务…</p>}
      {(command.error || submissionError) && <p role="alert">{command.error || submissionError}</p>}
    </section>
    {notice && <p className="notice" role="status">{notice}</p>}
    {result && <div className="brief-generation-notes">
      {result.provisional_fields?.length > 0 && <p>以下内容是根据题目或已有简报拟定的方案，仍需确认：{result.provisional_fields.map(key => labels[key] || key).join('、')}。</p>}
      {[...(result.warnings || []), ...(result.gaps || [])].map((text, index) => <p key={index}>{text.replace(/question|objective|method|scope|author|school|major|supervisor/g, key => labels[key])}</p>)}
      <details><summary>查看生成依据</summary>{Object.entries(result.field_evidence || {}).map(([key, refs]) => <div key={key}><strong>{labels[key] || key}</strong>{refs.map((ref, i) => <blockquote key={i}><small>{ref.name}{ref.page ? ` · 第 ${ref.page} 页` : ref.line_start ? ` · 第 ${ref.line_start}–${ref.line_end} 行（片段）` : ''}</small><p>{ref.quote}</p></blockquote>)}</div>)}</details>
    </div>}
    <label className="field"><span>论文题目</span><input name="title" required maxLength={300} value={draft.title} onChange={event => change('title', event.target.value)} /></label>
    <div className="form-grid">{researchFields.map(([label, key]) => <label className="field" key={key}><span>{label}</span><textarea aria-label={label} name={key} rows={4} value={draft[key]} onChange={event => change(key, event.target.value)} /></label>)}</div>
    <div className="form-grid">{personalFields.map(([label, key]) => <label className="field" key={key}><span>{label}</span><input name={key} value={draft[key]} onChange={event => change(key, event.target.value)} /></label>)}
      <label className="field"><span>目标字数</span><input type="number" name="target_words" value={draft.target_words} onChange={event => change('target_words', event.target.value)} /></label>
      <label className="field"><span>API 项目预算</span><input type="number" step="0.01" name="budget" value={draft.budget} onChange={event => change('budget', event.target.value)} /></label>
    </div>
    <button className="btn primary" type="submit" disabled={saving || command.busy || awaitingHandle}><Save size={15} />{saving ? '正在保存…' : '保存简报'}</button>
  </form>;
}
