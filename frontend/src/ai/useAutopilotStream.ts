import { useEffect, useRef, useState } from "react";
import { apiUrl } from "../client";
import type { Row } from "../workspace/types";

export type LiveOutput = { run_id: string; phase: string; text: string; trimmed: boolean; status?: string };
export type AutopilotLive = {
  task: Row; waiting_message: string; quiet_seconds: number; queue_wait_seconds?: number; blocker?: Row | null; inflight: Row[]; material_workers?: { limit: number; total: number; checked: number; active: Row[]; phase_finished?: boolean; task_finished?: boolean; not_checked?: number } | null; run_states?: Row[];
};
const MAX_TEXT = 24000;
export function useAutopilotStream(pid: string, taskId: string | undefined, onDone: () => void) {
  const [snapshot, setSnapshot] = useState<AutopilotLive | null>(null);
  const [outputs, setOutputs] = useState<LiveOutput[]>([]);
  const [steps, setSteps] = useState<Row[]>([]);
  const [connection, setConnection] = useState("connecting");
  const done = useRef(onDone);
  done.current = onDone;
  useEffect(() => {
    setSnapshot(null); setOutputs([]); setSteps([]); setConnection("connecting");
    if (!taskId) return;
    let alive = true;
    const source = new EventSource(apiUrl(`/projects/${encodeURIComponent(pid)}/ai-autopilot/tasks/${encodeURIComponent(taskId)}/events`));
    const listen = (kind: string, handler: (value: Row) => void) => source.addEventListener(kind, event => {
      if (!alive) return;
      try { handler(JSON.parse((event as MessageEvent).data)); }
      catch { setConnection("invalid"); }
    });
    source.onopen = () => { if (alive) setConnection("connected"); };
    source.onerror = () => { if (alive) setConnection("reconnecting"); };
    const states = new Map<string, string>();
    listen("snapshot", value => {
      for (const run of value.run_states ?? []) states.set(run.id, run.status);
      setSnapshot(value as AutopilotLive);
      setOutputs(items => items.map(item => ({ ...item, status: states.get(item.run_id) ?? item.status })));
    });
    listen("progress", value => {
      if (!value.phase) return;
      setSteps(items => [...items, value].slice(-30));
      if (value.task_id === taskId) setSnapshot(previous => previous && ["queued", "running"].includes(previous.task.status) ? {
        ...previous, task: { ...previous.task, phase: value.phase, progress: value.progress },
        material_workers: value.detail?.material_workers ?? previous.material_workers,
      } : previous);
    });
    listen("delta", value => setOutputs(items => {
      const index = items.findIndex(item => item.run_id === value.run_id);
      const previous = index < 0 ? { run_id: value.run_id, phase: value.phase || value.stage || "模型输出", text: "", trimmed: false } : items[index];
      const text = previous.text + (value.text ?? "");
      const next = { ...previous, status: states.get(value.run_id) ?? value.run_status, text: text.slice(-MAX_TEXT), trimmed: previous.trimmed || text.length > MAX_TEXT };
      return (index < 0 ? [...items, next] : items.map((item, i) => i === index ? next : item)).slice(-6);
    }));
    listen("done", value => { source.close(); setConnection("done");
      setSnapshot(previous => previous ? { ...previous, task: { ...previous.task, status: value.status } } : previous);
      done.current(); });
    return () => { alive = false; source.close(); };
  }, [pid, taskId]);
  return { snapshot, outputs, steps, connection };
}
