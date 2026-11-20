import { useState, useEffect, useRef, useCallback } from "react";
import { api } from "../client";
import { affectedResource } from '../api/resources';

export function useLoad(path: string | null, refresh = 0) {
  const [resourceEpoch,setResourceEpoch]=useState(0);
  useEffect(()=>{
    let pending: ReturnType<typeof setTimeout> | undefined;
    const changed=(event:Event)=>{if(affectedResource(path,(event as CustomEvent).detail || {})){
      clearTimeout(pending);pending=setTimeout(()=>setResourceEpoch(value=>value+1),30);
    }};
    window.addEventListener('paper-resource-changed',changed);
    return()=>{clearTimeout(pending);window.removeEventListener('paper-resource-changed',changed);};
  },[path]);
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState("");
  const requestVersion = useRef(0);
  const loadedPath = useRef(path);
  // A direct update is newer than any reload that was already in flight.
  const set = useCallback((next: any) => {
    requestVersion.current += 1;
    setData(next);
  }, []);
  useEffect(() => {
    let alive = true;
    const version = ++requestVersion.current;
    const controller = new AbortController();
    setError("");
    if (loadedPath.current !== path) {
      loadedPath.current = path;
      setData(null);
    }
    if (!path) {
      setData(null);
      return;
    }
    api(path, { signal: controller.signal })
      .then((d) => {
        if (alive && version === requestVersion.current) setData(d);
      })
      .catch((e) => {
        if (alive && version === requestVersion.current) setError(e.message);
      });
    return () => {
      alive = false;
      controller.abort();
    };
  }, [path, refresh,resourceEpoch]);
  return { data, error, set };
}
