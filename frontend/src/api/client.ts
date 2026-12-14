import { apiUrl } from "./paths";
import type { ApiEnvelope, Collection } from "./types";
import { resourcesForPath } from './resources';

let csrf = "";
export { apiUrl, API_BASE } from "./paths";
export class ApiError extends Error {
  constructor(message: string, public status: number, public detail: any, public requestId?: string) {
    super(message); this.name = "ApiError";
  }
  get code(): string | undefined { return this.detail?.code; }
  get unknownOutcome(): boolean { return !!this.detail?.unknown_outcome; }
}
export const setCsrf = (value: string) => { if (csrf !== value) clearReadCache(); csrf = value; };
export type ApiOptions = RequestInit & { timeout?: number; cacheTtl?: number };

type ReadFlight = { promise: Promise<ApiEnvelope<any>>; controller: AbortController; subscribers: number };
const reads = new Map<string, ReadFlight>();
const completedReads = new Map<string, { until: number; value: ApiEnvelope<any>; bytes: number }>();
let readEpoch = 0;
let completedBytes = 0;
export function clearReadCache() {
  readEpoch++;
  completedReads.clear();
  completedBytes = 0;
  reads.clear();
}
if (typeof window !== 'undefined' && window.addEventListener) {
  window.addEventListener('paper-resource-changed', clearReadCache);
  window.addEventListener('focus', clearReadCache);
}
function rememberRead(key: string, value: ApiEnvelope<any>, ttl: number) {
  const bytes = JSON.stringify(value).length * 2;
  if (bytes > 2 * 1024 * 1024) return;
  const old = completedReads.get(key);
  if (old) completedBytes -= old.bytes;
  completedReads.delete(key);
  completedReads.set(key, { until: performance.now() + Math.min(ttl, 2000), value: structuredClone(value), bytes });
  completedBytes += bytes;
  while (completedReads.size > 64 || completedBytes > 8 * 1024 * 1024) {
    const first = completedReads.keys().next().value!;
    completedBytes -= completedReads.get(first)!.bytes;
    completedReads.delete(first);
  }
}

/** Complete contract for callers that need collection/task metadata. No automatic retries. */
export function request<T = unknown>(path: string, options: ApiOptions = {}): Promise<ApiEnvelope<T>> {
  const method = (options.method ?? 'GET').toUpperCase();
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    // Reads started before a mutation must never satisfy its subsequent reload.
    clearReadCache();
    return performRequest<T>(path, options).finally(clearReadCache);
  }
  if (options.cache === 'reload' || options.cache === 'no-store') clearReadCache();
  // Custom headers/cache directives retain their own transport semantics.
  if (method !== 'GET' || Object.keys(options).some(key => !['method', 'signal', 'timeout', 'cacheTtl'].includes(key)))
    return performRequest<T>(path, options);
  if (options.signal?.aborted) return Promise.reject(options.signal.reason ?? new DOMException('Aborted', 'AbortError'));
  const key = apiUrl(path) + ':' + (options.timeout ?? 0);
  const ttl = Math.max(0, options.cacheTtl ?? 0);
  const cached = completedReads.get(key);
  if (ttl && cached && cached.until > performance.now()) return Promise.resolve(structuredClone(cached.value));
  if (cached && cached.until <= performance.now()) {
    completedReads.delete(key);
    completedBytes -= cached.bytes;
  }
  let flight = reads.get(key);
  if (!flight || flight.controller.signal.aborted) {
    const controller = new AbortController();
    flight = { controller, subscribers: 0, promise: performRequest(path, { ...options, signal: controller.signal }) };
    reads.set(key, flight);
    const current = flight;
    const clear = () => { if (reads.get(key) === current) reads.delete(key); };
    const epoch = readEpoch;
    flight.promise.then(value => {
      if (ttl && epoch === readEpoch && !controller.signal.aborted) rememberRead(key, value, ttl);
      clear();
    }, clear);
  }
  const current = flight;
  current.subscribers++;
  return new Promise<ApiEnvelope<T>>((resolve, reject) => {
    let settled = false;
    const finish = (complete: () => void) => {
      if (settled) return;
      settled = true;
      options.signal?.removeEventListener('abort', abort);
      current.subscribers--;
      if (!current.subscribers) {
        if (reads.get(key) === current) reads.delete(key);
        current.controller.abort();
      }
      complete();
    };
    const abort = () => finish(() => reject(options.signal?.reason ?? new DOMException('Aborted', 'AbortError')));
    options.signal?.addEventListener('abort', abort, { once: true });
    current.promise.then(value => finish(() => resolve(value)), error => finish(() => reject(error)));
  });
}

async function performRequest<T = unknown>(path: string, options: ApiOptions = {}): Promise<ApiEnvelope<T>> {
  const { timeout, cacheTtl: _cacheTtl, ...rest } = options;
  const headers = new Headers(rest.headers);
  if (!(rest.body instanceof FormData) && rest.body != null && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (csrf && !headers.has("X-CSRF-Token")) headers.set("X-CSRF-Token", csrf);
  if (!headers.has("X-Request-Id")) headers.set("X-Request-Id", "req_" + crypto.randomUUID());
  const controller = timeout ? new AbortController() : null;
  const abort = () => controller?.abort(rest.signal?.reason);
  if (rest.signal?.aborted) abort();
  else rest.signal?.addEventListener("abort", abort, { once: true });
  let timedOut = false;
  const timer = controller ? setTimeout(() => { timedOut = true; controller.abort(); }, timeout) : null;
  try {
    const response = await fetch(apiUrl(path, rest.method ?? "GET"), { ...rest, headers, signal: controller?.signal ?? rest.signal, credentials: "same-origin" });
    const rid = response.headers.get("X-Request-Id") ?? undefined;
    if (response.status === 204) return { data: undefined as T, meta: { api_version: "v2", request_id: rid ?? "", service: "workbench", generated_at: "" } };
    let value: any;
    try { value = await response.json(); }
    catch (error) {
      if (controller?.signal.aborted || rest.signal?.aborted) throw error;
      throw new ApiError("服务器未返回有效数据", response.status, null, rid);
    }
    if (!response.ok) {
      const error = value.error ?? value.detail ?? value;
      throw new ApiError(typeof error === "string" ? error : error?.message ?? JSON.stringify(error), response.status, error, rid);
    }
    // Accepts legacy/mock replies during the migration period as well.
    return value?.meta?.api_version === "v2" && "data" in value ? value : { data: value, meta: { api_version: "v2", request_id: rid ?? "", service: "workbench", generated_at: "" } };
  } catch (error) {
    if (timedOut) throw new ApiError("请求超时，执行结果请在任务中心核对", 0, { code: "CLIENT_TIMEOUT", unknown_outcome: !["GET", "HEAD"].includes(rest.method ?? "GET") }, headers.get("X-Request-Id") ?? undefined);
    throw error;
  } finally {
    if (timer) clearTimeout(timer);
    rest.signal?.removeEventListener("abort", abort);
  }
}

/** Existing components retain their original data shape. */
export async function api<T = any>(path: string, options: ApiOptions = {}): Promise<T> {
  const envelope = await request<any>(path, options);
  if (envelope.meta.kind === "collection") return envelope.data.items;
  if (envelope.meta.kind === "task") return { ...envelope.data.task, resource_type: "task" };
  return envelope.data;
}
export async function collection<T>(path: string, options: ApiOptions = {}): Promise<Collection<T>> {
  const envelope = await request<Collection<T> | T[]>(path, options);
  if (Array.isArray(envelope.data)) return {items: envelope.data, next_cursor: null, total: envelope.data.length};
  if (!envelope.data || !Array.isArray(envelope.data.items)) throw new ApiError('服务器未返回有效列表', 200, {code:'INVALID_COLLECTION'});
  return envelope.data;
}
export function send<T = any>(path: string, body: unknown = {}, method = "POST", headers?: HeadersInit) {
  return api<T>(path, { method, headers, body: JSON.stringify(body) }).then(value=>{
    const pid=path.match(/\/projects\/([^/]+)/)?.[1];
    window.dispatchEvent(new CustomEvent('paper-resource-changed',{detail:{project_id:pid,path,resources:resourcesForPath(path)}}));
    return value;
  });
}

/** Keep binary POST requests on the same authenticated transport as JSON calls. */
export async function downloadPost(path: string, body: unknown, filename: string) {
  const response = await fetch(apiUrl(path, "POST"), {
    method: "POST", credentials: "same-origin", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Request-Id": "req_" + crypto.randomUUID() },
  });
  if (!response.ok || !response.headers.get("content-type")?.includes("application/zip")) {
    const value = await response.json().catch(() => null);
    throw new Error(value?.error?.message || value?.detail || "阅读包生成失败");
  }
  const anchor = document.createElement("a");
  anchor.href = URL.createObjectURL(await response.blob());
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(anchor.href), 60000);
}
