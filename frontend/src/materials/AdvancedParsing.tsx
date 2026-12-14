import { useEffect, useState } from 'react';
import { api, send } from '../client';
import { base, TaskStatus, useStudioTask, type Row } from '../research/shared';
import { useWorkspaceResource } from '../workspace/useWorkspaceResource';

export default function AdvancedParsing({ pid, file, role, tick = 0, onAdopted }: {
  pid: string; file?: Row; role?: string; tick?: number; onAdopted?: () => void | Promise<void>;
}) {
  const [open, setOpen] = useState(false), [fid, setFid] = useState(file?.id || '');
  const [selected, setSelected] = useState(''), [offset, setOffset] = useState(0), [notice, setNotice] = useState('');
  const files = useWorkspaceResource<Row[]>(open && !file ? `/projects/${pid}/files` : '', tick);
  const records = useWorkspaceResource<Row[]>(open && fid ? base(pid) + `/records?kind=parse_result&owner=${fid}` : '', tick);
  const preview = useWorkspaceResource<Row>(open && selected ? base(pid) + `/parse-results/${selected}?offset=${offset}&limit=20` : '', tick);
  const task = useStudioTask(async value => {
    await records.load(); await preview.load();
    if (value?.kind === 'parse_result' && value.owner_id === fid) {
      setSelected(value.id); setOffset(0); setNotice('解析已完成，请预览并采用。');
    }
  }, `${pid}:material-advanced:${fid || role || 'all'}`);
  const supported = (row: Row) => row.active !== 0 && /\.(pdf|pptx|docx)$/i.test(row.extension || row.name) && (!role || row.role === role);
  const options = file ? [file].filter(supported) : (files.data || []).filter(supported);
  useEffect(() => { if (file) setFid(file.id); }, [file?.id]);
  useEffect(() => { setSelected(''); setOffset(0); setNotice(''); }, [fid]);
  if (file && !supported(file)) return null;
  return <details className="workspace-details" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><strong>高级解析与流程采用</strong><span>资料识别 · 规则整理 · 文献归纳 · 写作检索</span></summary>
    {open && <section aria-label="项目高级文档解析">
      <p>使用设置中保存的解析服务。预览并采用后，后续规则整理、文献归纳和写作证据检索会读取该解析版本；已有总结与正文保留，需重新生成或核对。</p>
      <TaskStatus task={task} />
      {[files.error, records.error, preview.error].filter(Boolean).map((error, i) => <p key={i} role="alert">{error}</p>)}
      {notice && <p role="status">{notice}</p>}
      <div className="studio-toolbar">
        {file ? <strong>{file.name}</strong> : <label>需要识别的资料<select aria-label="项目高级解析文件" value={fid} disabled={task.busy} onChange={event => setFid(event.target.value)}>
          <option value="">选择 PDF、PPTX 或 DOCX</option>
          {options.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select></label>}
        <button className="btn" disabled={task.busy || !fid} onClick={() => void task.run(async () => {
          setNotice('');
          const status = await api(base(pid) + '/parsing/health');
          if (status.ready === false || status.configured === false) throw new Error(status.message || '请先在文档与绘图设置中配置解析服务。');
          const value = await send(base(pid) + `/parsing/${fid}`, { workflow: 'material' });
          return value;
        })}>使用高级解析识别</button>
        <button className="btn" disabled={task.busy || !fid} onClick={() => void task.run(records.load)}>刷新识别结果</button>
      </div>
      {records.data?.map(row => <div className="studio-card" key={row.id}>
        <span>{row.data.provider} · {row.data.status === 'completed' ? `${row.data.pages} 页 · ${row.data.blocks} 个结构块` : row.data.status === 'failed' ? '解析失败' : '正在识别'}</span>
        {row.data.error && <p role="alert">{row.data.error}</p>}
        <button className="btn" disabled={task.busy || !['completed','partial'].includes(row.data.status)} onClick={() => { setSelected(row.id); setOffset(0); }}>预览与采用解析</button>
      </div>)}
      {preview.data?.record.id === selected && preview.data.record.owner_id === fid && <div className="studio-card" aria-label="高级解析原文预览">
        <h4>{preview.data.file_name} · 解析原文</h4>
        {preview.data.structure_upgrade_available && <p role="status">这份原文可更新标题层级与上下文关系；更新后保留原件和历史解析版本。</p>}
        {preview.data.blocks.map((block: Row, index: number) => <article key={offset + index}>
          <small>第 {block.page} 页 · {block.type} · 阅读顺序 {block.order}</small>{block.image_asset?.sha256 && <img alt={`第${block.page}页解析图块，需与原件核对`} src={`/api/v1/projects/${pid}/core-research/parse-results/${selected}/images/${block.image_asset.sha256}`} style={{maxWidth:'100%'}} />}<p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{block.text}</p>
        </article>)}
        <div className="studio-toolbar">
          <button className="btn" disabled={offset === 0 || task.busy} onClick={() => setOffset(value => Math.max(0, value - 20))}>上一组原文</button>
          <span>{offset + 1}–{Math.min(offset + 20, preview.data.total)} / {preview.data.total} 个结构块</span>
          <button className="btn" disabled={offset + 20 >= preview.data.total || task.busy} onClick={() => setOffset(value => value + 20)}>下一组原文</button>
          <button className="btn primary" disabled={task.busy || (preview.data.adopted && !preview.data.structure_upgrade_available) || preview.data.can_adopt === false} onClick={() => void task.run(async () => {
            await send(base(pid) + `/parse-results/${selected}/adopt`, { revision: preview.data!.record.revision });
            await onAdopted?.();
            setNotice('已采用。后续规则整理、文献归纳和写作检索将读取这份解析原文。');
          })}>{preview.data.can_adopt === false ? '解析缺页，需补齐后采用' : preview.data.structure_upgrade_available ? '更新解析结构并用于项目流程' : preview.data.adopted ? '已用于项目流程' : '采用并用于项目流程'}</button>
        </div>
      </div>}
    </section>}
  </details>;
}
