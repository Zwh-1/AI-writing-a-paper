import { useCallback, useEffect, useState } from "react";
import { api, send } from "./client";
import type { Row } from "./workspace/types";
import { navigateWorkspace } from "./workspace/WorkspaceContext";

import { normalizeInvestigation } from "./investigationSession";

export type InvestigationGoal = "quick_write" | "full_article" | "research";
const eventName = "paper-investigation-changed";
const key = (pid: string) => `paper-investigation:${pid}`;
const pending = new Map<string, Promise<Row>>();

export function activeInvestigation(pid: string) {
  return localStorage.getItem(key(pid)) || "";
}
export function selectInvestigation(pid: string, id: string) {
  if (id) localStorage.setItem(key(pid), id);
  else localStorage.removeItem(key(pid));
  window.dispatchEvent(new CustomEvent(eventName, { detail: { pid } }));
}
export function investigationRequest(session: Row) {
  return { investigation_id: session.id, investigation_revision: session.revision };
}
export function openInvestigationMode(pid: string, goal: InvestigationGoal, session: Row) {
  const sid = normalizeInvestigation(session).data.section_id;
  if (sid) localStorage.setItem("paper_section", sid);
  navigateWorkspace(pid, { page: goal === "research" ? "studio" : "editor",
    ...(sid ? { sectionId: sid } : {}), ...(goal === "research" ? { view: "chat" } : {}) });
}

/** Existing generate/send actions establish a session on first use. */
export async function ensureInvestigation(pid: string, defaults: Row, preferredId?: string): Promise<Row> {
  const id = preferredId || activeInvestigation(pid);
  if (id) {
    const session = normalizeInvestigation(await api(`/projects/${pid}/investigations/${encodeURIComponent(id)}`));
    if (activeInvestigation(pid) !== id) selectInvestigation(pid, id);
    return session;
  }
  if (pending.has(pid)) return pending.get(pid)!;
  const request = (async () => {
    const session = normalizeInvestigation(await send(`/projects/${pid}/investigations`, {
      ...defaults, topic: (String(defaults.topic || "").trim() || "继续当前项目的研究与写作").slice(0, 6000),
    }));
    selectInvestigation(pid, session.id);
    return session;
  })();
  pending.set(pid, request);
  try { return await request; } finally { pending.delete(pid); }
}

export function useInvestigation(pid: string) {
  const [selection, setSelection] = useState(() => ({ pid, id: activeInvestigation(pid) }));
  const id = selection.pid === pid ? selection.id : activeInvestigation(pid);
  const [result, setResult] = useState<{ pid: string; id: string; session: Row | null; error: string; loading: boolean }>(
    () => ({ pid, id, session: null, error: "", loading: Boolean(id) }),
  );
  const [epoch, setEpoch] = useState(0);
  const current = result.pid === pid && result.id === id;
  useEffect(() => {
    setSelection({ pid, id: activeInvestigation(pid) });
    const changed = (event: Event) => {
      if ((event as CustomEvent).detail?.pid !== pid) return;
      setSelection({ pid, id: activeInvestigation(pid) }); setEpoch(value => value + 1);
    };
    window.addEventListener(eventName, changed);
    return () => window.removeEventListener(eventName, changed);
  }, [pid]);
  useEffect(() => {
    let active = true;
    setResult(previous => ({ pid, id, session: previous.pid === pid && previous.id === id ? previous.session : null, error: "", loading: Boolean(id) }));
    if (id) api(`/projects/${pid}/investigations/${encodeURIComponent(id)}`)
      .then(session => { if (active) setResult({ pid, id, session: normalizeInvestigation(session), error: "", loading: false }); })
      .catch(failure => { if (active) setResult({ pid, id, session: null, error: failure.message, loading: false }); });
    return () => { active = false; };
  }, [pid, id, epoch]);
  const refresh = useCallback(() => setEpoch(value => value + 1), []);
  return { id, session: current ? result.session : null, error: current ? result.error : "",
    loading: Boolean(id) && (!current || result.loading), refresh };
}
