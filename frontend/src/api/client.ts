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
export const setCsrf = (value: string) => { csrf = value; };
export type ApiOptions = RequestInit & { timeout?: number };

type ReadFlight = { promise: Promise<ApiEnvelope<any>>; controller: AbortController; subscribers: number };
const reads = new Map<string, ReadFlight>();

/** Complete contract for callers that need collection/task metadata. No automatic retries. */
export function request<T = unknown>(path: string, options: ApiOptions = {}): Promise<ApiEnvelope<T>> {
  const method = (options.method ?? 'GET').toUpperCase();
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    // Reads started before a mutation must never satisfy its subsequent reload.
    reads.clear();
    return performRequest<T>(path, options).finally(() => reads.clear());
  }
  // Custom headers/cache directives retain their own transport semantics.
  if (method !== 'GET' || Object.keys(options).some(key => !['method', 'signal', 'timeout'].includes(key)))
    return performRequest<T>(path, options);
  if (options.signal?.aborted) return Promise.reject(options.signal.reason ?? new DOMException('Aborted', 'AbortError'));
  const key = apiUrl(path) + ':' + (options.timeout ?? 0);
  let flight = reads.get(key);
  if (!flight || flight.controller.signal.aborted) {
    const controller = new AbortController();
    flight = { controller, subscribers: 0, promise: performRequest(path, { ...options, signal: controller.signal }) };
    reads.set(key, flight);
    const current = flight;
    const clear = () => { if (reads.get(key) === current) reads.delete(key); };
    flight.promise.then(clear, clear);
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
  const { timeout, ...rest } = options;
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
    if (timedOut) throw new ApiError("请求超时，执行结果请在任务中心核对", 0, { code: "CLIENT_TIMEOUT", unknown_outcome: !["GET", "HEAD"].includes(rest.method ?? "GET") });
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
export function send<T = any>(path: string, body: unknown = {}, method = "POST") {
  return api<T>(path, { method, body: JSON.stringify(body) }).then(value=>{
    const pid=path.match(/\/projects\/([^/]+)/)?.[1];
    window.dispatchEvent(new CustomEvent('paper-resource-changed',{detail:{project_id:pid,path,resources:resourcesForPath(path)}}));
    return value;
  });
}
