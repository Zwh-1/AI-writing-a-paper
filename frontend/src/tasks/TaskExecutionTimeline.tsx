import { useEffect, useState } from "react";
import { api } from "../client";
import type { Row } from "../core/presentation";

const stages: Record<string,string> = {
  queue_wait: "排队", queue: "排队", context_build: "上下文准备", context_ready: "上下文就绪",
  model_gateway: "模型请求", provider_response_headers: "接口响应", first_model_content: "首段正文",
  tcp_connect: "TCP连接", tls_handshake: "TLS握手", saving: "保存", validation: "结果校验", result_validation: "任务结果校验", save_candidate: "候选结果保存",
  write: "写作", draft: "起草", review: "复核", task_total: "任务总耗时", worker_elapsed: "工作进程执行",
};
const kinds: Record<string,string> = {
  queue: "排队等待", stage: "阶段", validation: "校验", save: "保存", http_client: "HTTP客户端", tcp_connect: "TCP连接",
  tls_handshake: "TLS握手", provider_response_headers: "响应头", first_model_content: "首段输出",
  model_gateway: "模型调用", task_total: "任务总耗时", worker_elapsed: "工作进程执行",
};
const duration = (n: unknown) => typeof n === "number" ? (n < 1000 ? `${Math.round(n)} 毫秒` : `${(n / 1000).toFixed(2)} 秒`) : "—";
const stamp = (v: unknown) => typeof v === "string" ? new Date(v).toLocaleString() : "—";

export default function TaskExecutionTimeline({ pid, taskId }: { pid: string; taskId: string }) {
  const [data,setData] = useState<Row|null>(null);
  const [error,setError] = useState("");
  useEffect(() => {
    let active=true;
    setData(null); setError("");
    api(`/ai-runtime/projects/${encodeURIComponent(pid)}/tasks/${encodeURIComponent(taskId)}/execution`, { timeout: 10000 })
      .then(value => { if(active)setData(value); })
      .catch(reason => { if(active)setError(reason instanceof Error ? reason.message : "无法读取任务耗时记录"); });
    return () => { active=false; };
  },[pid,taskId]);
  const events: Row[] = data?.attempt_timing?.events ?? [];
  const metricEvents: Row[] = data?.metrics?.stages ?? [];
  return <details className="mt">
    <summary>本次任务的 AI 阶段时间线</summary>
    {error && <p className="muted">{error}</p>}
    {data && <>
      <p className="muted">任务状态：{data.task?.status ?? "未知"} · 尝试代数：{data.task?.attempt ?? 0} · 本任务遥测事件：{data.metrics?.total_events ?? 0}</p>
      {events.length > 0 ? <div className="table-wrap"><table className="data-table"><thead><tr><th>时间</th><th>阶段</th><th>事件</th><th>结果</th><th>耗时</th><th>尝试/章节</th><th>安全诊断</th></tr></thead><tbody>
        {events.map((event,index) => <tr key={`${event.attempt_id}:${event.run_id}:${index}`}>
          <td>{stamp(event.created_at)}</td><td>{stages[event.stage] ?? event.stage ?? "—"}</td>
          <td>{kinds[event.event_kind] ?? event.event_kind ?? "—"}</td><td>{event.status === "completed" ? "完成" : event.status === "failed" ? "失败" : event.status ?? "—"}</td>
          <td>{duration(event.duration_ms)}</td><td>{String(event.attempt_id ?? "—").slice(0,8)}{event.section_id ? ` · ${String(event.section_id).slice(0,8)}` : ""}</td>
          <td>{event.error_phase ? `错误阶段：${event.error_phase}` : event.streamed ? "流式" : event.client_hit !== undefined ? (event.client_hit ? "复用连接" : "新建连接") : ""}{event.output_characters ? ` · ${event.output_characters} 字符` : ""}{event.usage_source ? ` · 用量来源：${event.usage_source}` : ""}</td>
        </tr>)}
      </tbody></table></div> : <p className="muted">当前任务没有可展示的 attempt 级遥测；旧任务或未启用遥测的任务可能只有任务状态记录。</p>}
      {data.attempt_timing?.truncated && <p className="muted">事件超过单次展示上限，当前列表已截断。</p>}
      {metricEvents.length > 0 && <p className="muted">阶段耗时可能重叠，不应相加作为总耗时；不记录提示词、正文或密钥。</p>}
    </>}
  </details>;
}
