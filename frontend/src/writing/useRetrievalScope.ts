import { useCallback, useEffect, useRef } from "react";

/** Fence delayed work across project, snapshot, query, ABA and unmount changes. */
export function useRetrievalScope(key: string) {
  const state = useRef({ key, generation: 0, request: 0, mounted: true });
  if (state.current.key !== key) {
    state.current = { ...state.current, key, generation: state.current.generation + 1 };
  }
  useEffect(() => {
    state.current.mounted = true;
    return () => {
      state.current.mounted = false;
      state.current.generation += 1;
    };
  }, []);
  return useCallback(() => {
    const generation = state.current.generation;
    const request = ++state.current.request;
    return () => state.current.mounted && generation === state.current.generation && request === state.current.request;
  }, []);
}
