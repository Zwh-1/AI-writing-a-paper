import { useRef, useState } from 'react';
import { api, apiUrl, send } from '../client';
import { base, TaskStatus, useStudioTask, type Row } from '../research/shared';
import ProductPicker from '../products/ProductPicker';
import type { SourceRef } from '../workspace/WorkspaceContext';

export default function PythonFigures({ pid, sectionId, onInsert, onSaved }: {
  pid: string; sectionId?: string; onInsert?: (node: Row, asset: Row) => Promise<boolean>; onSaved: () => void;
}) {
  const [inputs, setInputs] = useState<SourceRef[]>([]), [code, setCode] = useState('');
  const [result, setResult] = useState<Row | null>(null), [caption, setCaption] = useState(''), [notice, setNotice] = useState('');
  const panel = useRef<HTMLDetailsElement>(null);
  const insertionIds = useRef<Record<string, string>>({});
  const task = useStudioTask(value => {
    if (value && 'exit_code' in value) {
      setResult(value); onSaved();
      if (panel.current) panel.current.open = true;
    }
  }, `${pid}:writing-python:${sectionId || 'project'}`);
  return <details ref={panel} className="workspace-details">
    <summary><strong>Python 数据分析与论文绘图</strong><span>使用项目资料，结果可插入正文</span></summary>
    <section aria-label="论文 Python 绘图">
      <p>选择项目数据、文献归纳或研究产物，使用已配置的隔离运行引擎执行代码。图片与输入来源一同保存，核对后可插入当前章节。</p>
      <ProductPicker pid={pid} value={inputs} onChange={setInputs} purpose="execute" disabled={task.busy} />
      <p className="muted">所选产物清单在 /input/products.json；文件路径为 /input/ 加清单中的 filename。使用 matplotlib 的 plt.show() 收集图片，或将 PNG 保存到 /output。</p>
      <label>Python 分析与绘图代码<textarea aria-label="论文 Python 绘图代码" rows={9} value={code} disabled={task.busy} onChange={event => setCode(event.target.value)} placeholder="根据所选真实资料编写代码，例如读取 CSV 数据并用 matplotlib 绘图。" /></label>
      <TaskStatus task={task} />
      {notice && <p role="status">{notice}</p>}
      <button className="btn primary" disabled={task.busy || !code.trim()} onClick={() => void task.run(async () => {
        setNotice(''); setResult(null);
        const health = await api(base(pid) + '/execution/health');
        if (health.ready === false || health.image_ready === false) throw new Error(health.message || '请先在文档与绘图设置中准备运行环境。');
        return send(base(pid) + '/execution', { code, timeout_seconds: 60, product_refs: inputs, ...(sectionId ? { section_id: sectionId } : {}) });
      })}>执行分析并生成论文图片</button>
      {result && <div className="studio-card">
        <p>退出状态：{result.exit_code} · 已保存 {result.artifacts?.length || 0} 张图片</p>
        {result.stdout && <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{result.stdout}</pre>}
        {result.stderr && <pre role="status" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{result.stderr}</pre>}
        {result.timed_out_or_output_limited && <p role="alert">运行达到时间或输出上限，请缩小分析范围。</p>}
        <label>正文图题<input aria-label="Python 图片图题" value={caption} onChange={event => setCaption(event.target.value)} disabled={task.busy} /></label>
        {result.artifacts?.map((item: Row) => <figure key={item.artifact_id}>
          <img className="studio-output-image" src={apiUrl(item.preview_url)} alt={item.name} />
          <figcaption>{item.name} · 输入资料及代码已随图片存入项目资产</figcaption>
          {onInsert && sectionId && <button className="btn" disabled={task.busy || result.exit_code !== 0} onClick={() => void task.run(async () => {
            const asset = await api(base(pid) + `/assets/${item.artifact_id}/metadata`);
            const nodeId = insertionIds.current[asset.id] ||= crypto.randomUUID();
            const node = { type: 'figure', attrs: { artifactId: asset.id, assetVersionId: asset.asset_version_id, caption: caption.trim() || item.name, nodeId } };
            if (!await onInsert(node, asset)) throw new Error('图片已保存，正文插入未完成，请检查正文保存状态。');
            onSaved(); setNotice('Python 图片已插入当前章节。');
          })}>将 Python 图片插入当前章节</button>}
        </figure>)}
      </div>}
    </section>
  </details>;
}
