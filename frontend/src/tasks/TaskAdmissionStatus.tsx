import { useEffect, useRef, useState } from "react";
import { api, send } from "../client";
import "./taskAdmissionStatus.css";

type State = { enabled: boolean; active_tasks: number; queued_tasks: number; unresolved_requests: number; inflight_requests: number; historical_unknown_requests: number };
export default function TaskAdmissionStatus() {
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const sequence = useRef(0), changing = useRef(false);
  useEffect(() => {
    let alive = true, polling = false;
    const controller = new AbortController();
    async function load() {
      if (!alive || polling || changing.current) return;
      polling = true; const request = ++sequence.current;
      try {
        const value = await api("/runtime/drain", { timeout: 10000, signal: controller.signal });
        if (alive && request === sequence.current) { setState(value); setError(""); }
      } catch (failure) {
        if (alive && request === sequence.current) { setState(null); setError((failure as Error).message); }
      } finally { polling = false; }
    }
    void load(); const timer = window.setInterval(() => void load(), 5000);
    return () => { alive = false; sequence.current++; controller.abort(); window.clearInterval(timer); };
  }, [epoch]);
  async function restore() {
    if (changing.current) return;
    changing.current = true; const request = ++sequence.current; setBusy(true); setError("");
    try {
      const value = await send("/runtime/drain", { enabled: false }, "PUT");
      if (request === sequence.current) setState(value);
    } catch (failure) { if (request === sequence.current) setError((failure as Error).message); }
    finally { changing.current = false; setBusy(false); setEpoch(value => value + 1); }
  }
  return <section className={"task-admission-status" + (state?.enabled ? " paused" : "")} aria-label="执行器接收状态">
    <strong>{state ? state.enabled ? "执行器已暂停接收任务（维护模式）" : "执行器正常接收任务" : "正在核对执行器状态"}</strong>
    {state && <>
      <p>全局运行中 {state.active_tasks} 项 · 排队 {state.queued_tasks} 项 · 在途请求 {state.inflight_requests} 笔 · 远端结果待核实 {state.historical_unknown_requests} 笔。</p>
      <p className="muted">这里显示所有项目的执行状态；下方列表显示当前项目的任务记录。</p>
      {state.enabled && <>
        <p>{state.active_tasks === 0 && state.queued_tasks === 0 && state.unresolved_requests === 0 ? "当前没有运行、排队任务或未决请求；维护暂停开关仍然开启，因此空列表时也会拒绝新任务。" : "维护开关暂停接收新任务和领取队列；正在执行的任务继续完成。"}</p>
        <p>{state.queued_tasks > 0 ? "恢复后会继续领取现有队列，并允许提交新任务。" : "恢复后可提交新任务；已停止的论文任务仍需单独点击继续。"}</p>
        <button type="button" className="btn primary" disabled={busy} onClick={() => void restore()}>{busy ? "正在恢复…" : "恢复接收任务"}</button>
      </>}
    </>}
    {error && <p role="alert">执行器状态检查未完成：{error}</p>}
    <button type="button" className="btn" disabled={busy} onClick={() => setEpoch(value => value + 1)}>刷新执行器状态</button>
  </section>;
}
