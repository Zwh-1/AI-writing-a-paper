import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../client";

export function useWorkspaceResource<T>(path: string, tick: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const request = useRef<AbortController | null>(null);
  const load = useCallback(async (force = true) => {
    request.current?.abort();
    if (!path) { setData(null); setError(""); setLoading(false); return; }
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    try {
      const value = await api(path, { signal: controller.signal, ...(force ? { cache: 'reload' as RequestCache } : { cacheTtl: 2000 }) });
      if (!controller.signal.aborted) {
        setData(value);
        setError("");
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError((failure as Error).message);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [path]);
  useEffect(() => {
    setData(null);
    setError("");
  }, [path]);
  const lastTick = useRef({path, tick});
  useEffect(() => {
    const force = lastTick.current.path === path && lastTick.current.tick !== tick;
    lastTick.current = {path, tick};
    void load(force);
    return () => request.current?.abort();
  }, [load, tick]);
  useEffect(() => {
    const changed=(event:Event)=>{
      const pid=(event as CustomEvent).detail?.project_id;
      if(path&&(!pid||path.includes('/projects/'+pid+'/')||!path.startsWith('/projects/')))void load();
    };
    window.addEventListener('paper-resource-changed',changed);
    return()=>window.removeEventListener('paper-resource-changed',changed);
  },[path,load]);
  const reload = useCallback(() => load(true), [load]);
  return { data, error, loading, load: reload };
}
