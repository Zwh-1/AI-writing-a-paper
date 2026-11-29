import { useState, useEffect, useRef, useCallback } from "react";
import { api } from "../client";
import { affectedResource } from "../api/resources";

export function useLoad(path: string | null, refresh = 0) {
  const [resourceEpoch, setResourceEpoch] = useState(0);
  useEffect(() => {
    let pending: ReturnType<typeof setTimeout> | undefined;
    const changed = (event: Event) => {
      if (affectedResource(path, (event as CustomEvent).detail || {})) {
        clearTimeout(pending);
        pending = setTimeout(() => setResourceEpoch((value) => value + 1), 30);
      }
    };
    window.addEventListener("paper-resource-changed", changed);
    return () => {
      clearTimeout(pending);
      window.removeEventListener("paper-resource-changed", changed);
    };
  }, [path]);
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(!!path);
  const requestVersion = useRef(0);
  const loadedPath = useRef(path);
  const lastLoad = useRef({ path, refresh, resourceEpoch });
  // A direct update is newer than any reload that was already in flight.
  const set = useCallback((next: any) => {
    requestVersion.current += 1;
    setData(next);
    setLoading(false);
  }, []);
  useEffect(() => {
    let alive = true;
    const version = ++requestVersion.current;
    const controller = new AbortController();
    setError("");
    setLoading(!!path);
    if (loadedPath.current !== path) {
      loadedPath.current = path;
      setData(null);
    }
    if (!path) {
      setData(null);
      return;
    }
    const previous = lastLoad.current;
    const force = previous.path === path && (previous.refresh !== refresh || previous.resourceEpoch !== resourceEpoch);
    lastLoad.current = { path, refresh, resourceEpoch };
    api(path, { signal: controller.signal, ...(force ? { cache: 'reload' as RequestCache } : { cacheTtl: 2000 }) })
      .then((d) => {
        if (alive && version === requestVersion.current) {
          setData(d);
          setLoading(false);
        }
      })
      .catch((e) => {
        if (alive && version === requestVersion.current) {
          setError(e.message);
          setLoading(false);
        }
      });
    return () => {
      alive = false;
      controller.abort();
    };
  }, [path, refresh, resourceEpoch]);
  const reload = useCallback(() => setResourceEpoch((value) => value + 1), []);
  return {
    data: loadedPath.current === path ? data : null,
    error,
    set,
    loading: !!path && (loadedPath.current !== path || loading),
    reload,
  };
}
