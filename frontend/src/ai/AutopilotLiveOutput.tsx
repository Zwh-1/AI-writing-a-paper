import { useEffect, useRef } from "react";
import { taskStatusLabels, useAIAutopilot } from "./useAIAutopilot";

export default function AutopilotLiveOutput() {
  const c = useAIAutopilot();
  const { snapshot, outputs, steps, connection } = c.live;
  const scroll = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const task = snapshot?.task;
  const active = task && ["queued", "running"].includes(task.status);
  useEffect(() => {
    if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [outputs, steps]);
  if (!c.data?.tasks.length) return null;
  const connectionLabel = ({ connecting: "正在连接实时输出", connected: "实时连接已建立", reconnecting: "连接中断，正在自动重连；进度定时刷新", done: "本轮已结束，输出已保存", invalid: "输出数据异常，进度定时刷新" } as Record<string, string>)[connection];
  return <section className="autopilot-live" aria-label="AI 托管实时输出">
    <div className="autopilot-live-heading"><strong>实时处理与输出</strong><span role="status">{connectionLabel}</span></div>
    {task && <p className="autopilot-live-phase" role="status">{task.pause_kind === "runtime_update" ? "等待运行版本更新" : taskStatusLabels[task.status] ?? task.status} · {active ? task.phase || snapshot?.waiting_message || "准备处理" : task.pause_reason || task.phase || "本轮已结束"}</p>}
    {snapshot?.waiting_message && task?.phase && <p>{snapshot.waiting_message}</p>}
    {snapshot?.material_workers && <div className="autopilot-file-workers" aria-label="资料并发状态">
      <strong>{active && !snapshot.material_workers.phase_finished ? `文件并发上限 ${snapshot.material_workers.limit} · 正在处理 ${snapshot.material_workers.active.length} 份` : "文件预处理阶段已结束"} · 本轮已检查 {snapshot.material_workers.checked}/{snapshot.material_workers.total}</strong>
      {!!snapshot.material_workers.not_checked && <span>本轮有 {snapshot.material_workers.not_checked} 份尚未检查；已保存的结果会保留，等待原因见上方。</span>}
      <span>当前接口请求 {snapshot.inflight.length} 个；文件与分段共享请求并发和预算。</span>
      {active && snapshot.material_workers.active.map(file => <div className="autopilot-file-worker" key={file.file_id}><strong>{file.name}</strong><span>{file.phase}</span><progress max={100} value={file.progress} aria-label={`${file.name}处理进度`} /></div>)}
    </div>}
    {task?.status === "queued" && snapshot?.blocker?.kind === "parse" && <div className="autopilot-parser-wait" role="status">
      <strong>前置任务：{snapshot.blocker.phase || "正在处理资料"}</strong>
      {snapshot.blocker.last_progress?.created_at && <span>最近检查：{new Date(snapshot.blocker.last_progress.created_at).toLocaleTimeString()}</span>}
      <p>AI 尚未开始生成。解析等待会保存原作业并让出执行位置；本轮先处理其他已就绪资料，未完成解析的文件会保留待处理状态。</p>
    </div>}
    {active && snapshot && snapshot.quiet_seconds >= 120 && <p className="autopilot-live-wait">{task?.status === "queued" ? "前置任务" : "当前任务"}已 {Math.floor(snapshot.quiet_seconds / 60)} 分钟没有新的处理消息。{snapshot.inflight.length ? "请求已发送，正在等待接口返回；返回片段后会逐步显示。" : "尚未收到模型输出，请查看上方等待原因。"}</p>}
    <div className="autopilot-live-body" ref={scroll} onScroll={() => {
      const el = scroll.current;
      if (el) follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
    }}>
      {steps.length > 0 && <ol className="autopilot-live-steps">{steps.map((step, index) => <li key={index}><time>{new Date(step.created_at).toLocaleTimeString()}</time> {step.phase}</li>)}</ol>}
      {outputs.map(output => <article key={output.run_id}>
        <strong>{output.phase.replace(/ · 正在接收模型输出$/, "")} · {output.status === "completed" ? "响应已保存" : output.status === "outcome_unknown" ? "结果待核实" : active && ["pending", "sent"].includes(output.status ?? "") ? "正在接收模型输出" : "历史输出"}</strong>
        {output.status === "completed" && /^\s*\{\s*"rules"\s*:\s*\[\s*\]\s*\}\s*$/.test(output.text) && <small>该批模型未返回规则；是否完成仍以原文校验结果为准。</small>}
        {output.trimmed && <small>显示最近的输出片段，完整记录已保存在任务中。</small>}
        <pre>{output.text}</pre>
      </article>)}
      {!outputs.length && <p className="autopilot-live-empty">{task?.status === "queued" ? "任务排队期间会实时更新等待原因，开始生成后逐步显示输出。" : task?.status === "running" ? "正在准备资料或等待首个输出片段，收到后会立即显示。" : "本轮没有可显示的流式片段。"}</p>}
    </div>
    {outputs.length > 0 && <small>以上为模型处理中的原始输出，资料与规则通过校验后才计入完成率。</small>}
  </section>;
}
