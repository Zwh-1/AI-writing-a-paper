import { useEffect, useState } from "react";
import { useWorkspaceResource } from "../workspace/useWorkspaceResource";
import type { Row } from "../workspace/types";

const labels: Record<string, string> = {
  covered: "原文单元已登记处理去向",
  needs_resolution: "仍需补充整理",
  historical_unverified: "历史完成记录待补覆盖核对",
  remote_unknown: "旧请求结果待核实",
  knowledge: "知识与方法指导", heading: "标题", noise: "无关内容",
  example: "正例", counterexample: "反例", uncertain: "待判断",
};

export default function RuleCoveragePanel({ pid, tick }: { pid: string; tick: number }) {
  const [offset, setOffset] = useState(0);
  const [onlyPending, setOnlyPending] = useState(true);
  useEffect(() => setOffset(0), [pid, onlyPending]);
  const state = useWorkspaceResource<Row>(
    `/projects/${pid}/rules/source-accounting?offset=${offset}&limit=20&only_pending=${onlyPending}`, tick,
  );
  const data = state.data;
  const summary = data?.summary;
  return <section className="panel" aria-label="原文整理覆盖核对">
    <h3>原文整理覆盖核对</h3>
    <p>逐项保留条款、知识指导、示例与待判断内容。覆盖记录表示给定文字有处理去向，语义正确性仍需核对。</p>
    {summary && <p role="status">规范资料 {summary.files} 份 · 原文来源 {summary.sources} 个 · 已登记处理去向 {summary.covered_sources} 个 · 仍待处理 {summary.pending_sources} 个</p>}
    {summary?.unavailable_files > 0 && <p role="alert">另有 {summary.unavailable_files} 份资料尚不可读，需要先修复解析。</p>}
    {summary?.unread_visual_pages > 0 && <details>
      <summary>另有 {summary.unread_visual_pages} 页原图尚无可读取文字</summary>
      {(data?.reading_gaps ?? []).map((gap: Row) => <p key={gap.page_id}>{gap.file_name} · 第 {gap.page} 页：{gap.reason}</p>)}
    </details>}
    {state.error && <p role="alert">{state.error}</p>}
    <div className="actions">
      <label><input type="checkbox" checked={onlyPending} onChange={(e) => setOnlyPending(e.target.checked)} />仅显示待处理内容</label>
      <button className="btn" onClick={() => void state.load()}>刷新覆盖核对</button>
    </div>
    {(data?.items ?? []).map((item: Row) => <details key={item.source_id}>
      <summary>{item.file_name} · 第 {item.page ?? "—"} 页 · {labels[item.status] ?? item.status}</summary>
      {item.original_image_review_required && <p>此来源是图片文字观察，完整文字仍需对照原图核对。</p>}
      {item.underlying_source_count > 0 && <p>已合并读取 {item.underlying_source_count} 个历史存储片段，历史编号保留。</p>}
      {item.error && <p>{item.error}</p>}
      {item.missing_units?.map((unit: Row) => <blockquote key={unit.unit_id}>{unit.text}</blockquote>)}
      {item.dispositions?.map((entry: Row) => <div key={entry.unit_id}>
        <strong>{labels[entry.kind] ?? entry.kind}</strong>
        <p>{entry.reason}</p><blockquote>{entry.text}</blockquote>
      </div>)}
    </details>)}
    {data && <div className="actions">
      <button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>
      <span>{data.total ? `${offset + 1}–${Math.min(offset + 20, data.total)} / ${data.total}` : "当前筛选无记录"}</span>
      <button className="btn" disabled={offset + 20 >= data.total} onClick={() => setOffset(offset + 20)}>下一页</button>
    </div>}
  </section>;
}
