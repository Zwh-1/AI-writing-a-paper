import { useEffect, useState } from "react";
import { api } from "../client";
import "./paperOperations.css";

type Row = Record<string, any>;
const modes: Record<string, string> = {
  queued: "等待执行", waiting_remote: "等待模型正文", receiving_content: "正在接收正文",
  local_processing: "本地准备或校验", stopped: "本轮执行已停止",
};
const money = (value: unknown) => typeof value === "number" && Number.isFinite(value)
  ? value.toLocaleString("zh-CN", { maximumFractionDigits: 6 }) : "未知";
const age = (seconds: unknown) => typeof seconds !== "number" ? "尚无记录"
  : seconds < 60 ? `${Math.floor(seconds)} 秒前`
    : seconds < 3600 ? `${Math.floor(seconds / 60)} 分钟前` : `${(seconds / 3600).toFixed(1)} 小时前`;

export default function PaperOperations({ pid, task }: { pid: string; task: Row }) {
  const [data, setData] = useState<Row | null>(null);
  const [error, setError] = useState("");
  const [runtime, setRuntime] = useState<Row | null>(null);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setData(null); setError("");
    const poll = async () => {
      let delay = 5000;
      try {
        const next = await api(`/projects/${pid}/paper-writing/${task.id}/operations`, { timeout: 10000 });
        if (!active) return;
        setData(next); setError("");
        delay = ["queued", "running"].includes(next.status) ? 5000 : 15000;
      } catch (failure) {
        if (!active) return;
        setError((failure as Error).message); delay = 10000;
      }
      if (active) timer = setTimeout(() => void poll(), delay);
    };
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [pid, task.id, task.status, task.result?.paper_hash]);
  useEffect(() => {
    let active = true;
    setRuntime(null);
    api("/runtime/status", { timeout: 10000 }).then((value) => { if (active) setRuntime(value); }).catch(() => undefined);
    return () => { active = false; };
  }, [pid, task.id, task.status]);

  const coverage = data?.coverage;
  const budget = data?.budget;
  const transport = data?.transport;
  const amounts = budget?.amounts ?? {};
  const labels: [string, string][] = [
    ["recorded_estimates", "已有金额记录"], ["inflight_reserved", "在途预留"],
    ["unknown_reserved", "执行未知预留"], ["unpriced_reserved", "未计价预留"],
    ["unverified_closure", "未核实结转"],
  ];
  const runtimeIssues: Record<string, string> = {
    source_changed_since_start: "当前源码尚未被运行进程加载",
    server_worker_build_mismatch: "服务与工作进程版本不一致", worker_unavailable: "工作进程尚未就绪",
  };

  return <section className="paper-operations" aria-label="论文执行与审查状态">
    <div className="paper-operations-head"><strong>执行与审查状态</strong>
      {data && <span>{modes[transport?.mode] ?? data.phase}</span>}
    </div>
    {error && <p className="paper-op-warning" role="status">状态读取暂未完成：{error}。已保存的任务继续保留。</p>}
    {!data && !error && <p className="muted" role="status">正在读取已保存进度…</p>}
    {data?.delivery?.enabled && <div className="paper-op-activity" aria-label="整篇交付时限">
      <strong>一天模式</strong>
      <span>已用 {(data.delivery.elapsed_seconds / 3600).toFixed(1)} 小时</span>
      <span>剩余 {(data.delivery.remaining_seconds / 3600).toFixed(1)} 小时</span>
      <span>待核验候选 {data.delivery.pending_section_ids.length} 个</span>
      <span>截止 {new Date(data.delivery.deadline_at).toLocaleString("zh-CN")}</span>
      {data.delivery.completed && <p className="paper-note">模型审查草稿和Word/PDF已生成，全部页面自动检查已完成；作者人工复核仍待完成。</p>}
      {data.delivery.export?.status === "queued" && <p className="paper-note">正在排队生成本次模型审查草稿的Word/PDF。</p>}
      {["blocked", "needs_attention"].includes(data.delivery.export?.status) && <p className="paper-op-warning">交付仍需处理：{data.delivery.export.reason}</p>}
      {!!data.delivery.export?.documents?.length && <p>{data.delivery.export.documents.map((row: Row) =>
        <a key={row.name} href={row.download_url} target="_blank" rel="noreferrer">{row.name} </a>)}</p>}
      {data.delivery.closing_only && <p className="paper-note">进入收尾窗口，优先处理必要核验与阻塞，保留原有质量要求。</p>}
      {data.delivery.deadline_exceeded && <p className="paper-op-warning">交付时限已到，候选和已有回执均已保存；未将待审稿计为完成。</p>}
    </div>}
    {coverage && <>
      <dl className="paper-op-metrics">
        <div><dt>候选内容</dt><dd>{coverage.saved_sections} / {coverage.planned_sections} 部分</dd></div>
        <div><dt>已提供审查</dt><dd>{coverage.blocks_provided} / {coverage.blocks_total} 块</dd></div>
        <div><dt>有效覆盖回执</dt><dd>{coverage.blocks_reviewed} / {coverage.blocks_total} 块</dd></div>
        <div><dt>跨章核对</dt><dd>{coverage.cross_check_complete ? "已完成" : "待完成"}</dd></div>
      </dl>
      <p className="paper-note">{coverage.delivery_level === "model_reviewed_draft" ? "全文模型审查已完成；仍需人工复核。"
        : coverage.delivery_level === "adopted_unverified_draft" ? "已作为未核实草稿写入；保留人工复核要求。"
          : "当前为生成候选。内容齐备、已提供审查和审查完成分别记录。"}
        {coverage.hard_blockers > 0 && ` 仍有 ${coverage.hard_blockers} 项硬阻塞。`}
        {coverage.coverage_declared === null && " 当前版本尚无明确的完整覆盖声明。"}
      </p>
      <details><summary>查看各部分进度</summary>
        <div className="table-wrap"><table className="data-table"><thead><tr><th>章节</th><th>候选</th><th>有效审查回执</th></tr></thead>
          <tbody>{coverage.sections.map((row: Row) => <tr key={row.section_id}>
            <td>{row.title}</td><td>{row.candidate_saved ? "已保存候选" : "待生成"}
              {row.latest_repair_accepted === false && <small className="paper-op-warning">新修订未接受，仍保留上一版候选。{row.latest_repair_reason}</small>}
            </td>
            <td>{row.candidate_saved ? `${row.reviewed_blocks} / ${row.blocks} 块` : "—"}</td>
          </tr>)}</tbody></table></div>
      </details>
    </>}
    {transport && <div className="paper-op-activity">
      <span>在途请求 {transport.inflight_requests} 笔</span>
      <span>最近网络活动：{age(transport.last_transport_age_seconds)}</span>
      <span>本次正文增量：{age(transport.last_content_age_seconds)}</span>
      <span>最近完整响应：{age(transport.last_completed_response_age_seconds)}</span>
      {transport.stalled && <p className="paper-op-warning">较长时间未取得正文进展；当前请求和费用记录保留，连接活动不代表审查完成。</p>}
    </div>}
    {data?.connection_health?.state === "cooldown" && <p className="paper-op-warning" role="status">
      当前连接连续出现结果未知，已暂停新请求，约 {data.connection_health.retry_after_seconds} 秒后可从检查点继续；原预留保留。
    </p>}
    {budget && <>
      <dl className="paper-op-metrics paper-op-budget">
        <div><dt>论文关联任务总上限</dt><dd>{money(budget.limit)} {budget.currency}</dd></div>
        <div><dt>当前占用（含预留）</dt><dd>{money(budget.occupied)} {budget.currency}</dd></div>
        <div><dt>剩余额度</dt><dd>{money(budget.remaining)} {budget.currency}</dd></div>
      </dl>
      <details><summary>费用构成与剩余工作预测</summary>
        <dl className="paper-op-breakdown">{labels.map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{money(amounts[key])} {budget.currency}</dd></div>)}
          <div><dt>汇总账单及工具占用</dt><dd>{money(budget.groups_and_tools_occupation)} {budget.currency}</dd></div>
        </dl>
        <p className="paper-note">预算占用包含未核实预留；本地用量估算与服务商最终账单分别记录。</p>
        {data?.forecast?.stages?.map((stage: Row) => <p key={stage.stage} className="paper-note">
          {stage.stage === "draft" ? "剩余起草" : "剩余翻译"}：{stage.remaining_units} 个单元，历史估算 {money(stage.estimate)} {budget.currency}（{stage.sample_count} 个已完成样本）。
        </p>)}
        <p className="paper-note">{data?.forecast?.note}</p>
      </details>
    </>}
    {runtime && <p className={runtime.readiness?.ready ? "paper-note" : "paper-op-warning"}>
      运行版本：{runtime.server?.version} · 服务 {String(runtime.server?.source_fingerprint ?? "").slice(0, 8)}
      {runtime.readiness?.issues?.length > 0 ? ` · ${runtime.readiness.issues.map((value: string) => runtimeIssues[value] ?? value).join("；")}`
        : " · 服务与工作进程已就绪"}
    </p>}
  </section>;
}
