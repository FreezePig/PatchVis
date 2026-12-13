import type { Context, ErrorBody, Job, Page, Patch, Resource, SlideRef, Source, ViewState, Workspace, Collection, ServerProfile, ServiceInfo, DirectoryListing, DirectoryScan, DirectoryWorkspace, InputListing, OpenKind, OpenResult } from './types';

const LOCAL_BASE = '/api/v1';
export const enc = encodeURIComponent;
function paths(base: string) {
  const workspacePath = (wid: string) => `${base}/workspaces/${enc(wid)}`;
  const patchPath = (wid: string, pid: string) => `${workspacePath(wid)}/patches/${enc(pid)}`;
  const slidePath = (wid: string, ref: SlideRef) => `${workspacePath(wid)}/sources/${enc(ref.source_id)}/slides/${enc(ref.slide_id)}/versions/${enc(ref.content_version)}`;
  const pixelUrl = (wid: string, patch: Pick<Patch, 'patch_id' | 'current_pixel_version'>, maxSize?: number) => `${patchPath(wid, patch.patch_id)}/pixels/${enc(String(patch.current_pixel_version))}/image${maxSize ? `?max_size=${maxSize}` : ''}`;
  return { workspacePath, patchPath, slidePath, pixelUrl };
}
export const { workspacePath, patchPath, slidePath, pixelUrl } = paths(LOCAL_BASE);

export class ApiError extends Error {
  constructor(public status: number, public detail: ErrorBody) { super(detail.message); this.name = 'ApiError'; }
}
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return `${error.detail.message} (${error.detail.code})${error.detail.retryable ? ' · 可重试' : ''}`;
  return error instanceof Error ? error.message : String(error);
}
export async function request<T>(path: string, options: RequestInit & { timeoutMs?: number } = {}): Promise<T> {
  const { timeoutMs, ...init } = options;
  const controller = timeoutMs ? new AbortController() : null;
  let timedOut = false;
  const abort = () => controller?.abort();
  if (init.signal?.aborted) abort();
  init.signal?.addEventListener('abort', abort, { once: true });
  const timer = timeoutMs ? setTimeout(() => { timedOut = true; controller?.abort(); }, timeoutMs) : null;
  try {
    const response = await fetch(path, { ...init, signal: controller?.signal ?? init.signal, headers: { ...(init.body && !(init.body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}), ...init.headers } });
    if (!response.ok) {
      let detail: ErrorBody = { code: `http_${response.status}`, message: `请求失败 (${response.status})`, retryable: response.status >= 500 };
      try { const json = await response.json(); if (json.error) detail = json.error; else if (json.detail) detail.message = typeof json.detail === 'string' ? json.detail : JSON.stringify(json.detail); } catch { /* Non-JSON gateway response: retain HTTP failure. */ }
      throw new ApiError(response.status, detail);
    }
    if (response.status === 204) return undefined as T;
    return await response.json() as T;
  } catch (error) {
    if (timedOut && !init.signal?.aborted) throw new ApiError(0, { code: 'service_timeout', message: '后端服务响应超时，请检查服务状态后重试', retryable: true });
    if (error instanceof ApiError || error instanceof SyntaxError) throw error;
    if (error && typeof error === 'object' && 'name' in error && error.name === 'AbortError') throw error;
    throw new ApiError(0, { code: 'service_unavailable', message: '无法连接服务，请确认后端服务仍在运行', retryable: true });
  } finally {
    if (timer) clearTimeout(timer);
    init.signal?.removeEventListener('abort', abort);
  }
}
export async function imageBlob(path: string, signal: AbortSignal, cache?: RequestCache): Promise<Blob> {
  let response: Response;
  try { response = await fetch(path, cache ? { signal, cache } : { signal }); }
  catch (error) {
    if (error && typeof error === 'object' && 'name' in error && error.name === 'AbortError') throw error;
    throw new ApiError(0, { code: 'service_unavailable', message: '图像服务无法连接', retryable: true });
  }
  if (!response.ok) {
    let detail: ErrorBody = { code: `http_${response.status}`, message: `图像读取失败 (${response.status})` };
    try { const json = await response.json(); if (json.error) detail = json.error; } catch { /* Show HTTP error when proxy has no JSON. */ }
    throw new ApiError(response.status, detail);
  }
  if (!response.headers.get('content-type')?.startsWith('image/')) throw new Error('图像服务返回了非图像内容');
  return response.blob();
}
const json = (method: string, body?: unknown): RequestInit => ({ method, ...(body !== undefined ? { body: JSON.stringify(body) } : {}) });

// Each mounted workbench keeps its own bound client. Late saves and image URLs
// remain attached to their original service when the user switches servers.
export function createApi(base = LOCAL_BASE) {
  const routes = paths(base), { workspacePath, patchPath } = routes;
  const ownerUrl = (url: string) => {
    if (base === LOCAL_BASE) return url;
    if (!url.startsWith(LOCAL_BASE + '/')) throw new Error('图像地址不属于当前工作区服务');
    return base + url.slice(LOCAL_BASE.length);
  };
  return {
    base, ...routes,
    health: (signal?: AbortSignal) => request<{ status: string; service_id: string }>(`${base}/health`, { signal, timeoutMs: 5000 }),
    serviceInfo: (signal?: AbortSignal) => request<ServiceInfo>(`${base}/service`, { signal, timeoutMs: 10000 }),
    session: (token: string) => request<{ authenticated: boolean }>(`${base}/session`, json('POST', { token })),
    directories: (path?: string, signal?: AbortSignal) => request<DirectoryListing>(`${base}/filesystem/directories${path ? `?path=${enc(path)}` : ''}`, { signal, timeoutMs: 15000 }),
    inputs: (path?: string, signal?: AbortSignal) => request<InputListing>(`${base}/filesystem/inputs${path ? `?path=${enc(path)}` : ''}`, { signal, timeoutMs: 15000 }),
    openWorkspace: (input: { directory: string } | { wsi: string; h5: string[] }) => request<OpenResult>(`${base}/workspaces/open`, json('POST', input)),
    createDirectoryWorkspace: (name: string, directory: string) => request<DirectoryWorkspace>(`${base}/workspaces/from-directory`, { ...json('POST', { name, directory }), timeoutMs: 30000 }),
    discovery: (wid: string, signal?: AbortSignal) => request<DirectoryScan>(`${workspacePath(wid)}/discovery`, { signal, timeoutMs: 10000 }),
    startDiscovery: (wid: string) => request<DirectoryScan>(`${workspacePath(wid)}/discovery`, { ...json('POST'), timeoutMs: 10000 }),
    clearCache: () => request<{ cleared: boolean; native_cleared: boolean }>(`${base}/cache?include_native=true`, { method: 'DELETE', timeoutMs: 30000 }),
    workspaces: (signal?: AbortSignal) => request<{ items: Workspace[] }>(`${base}/workspaces`, { signal, timeoutMs: 10000 }),
    workspace: (wid: string, signal?: AbortSignal) => request<Workspace>(workspacePath(wid), { signal, timeoutMs: 10000 }),
    createWorkspace: (name: string) => request<Workspace>(`${base}/workspaces`, json('POST', { name })),
    collections: (wid: string, signal?: AbortSignal) => request<{ items: Collection[] }>(`${workspacePath(wid)}/collections`, { signal }),
    createCollection: (wid: string, name: string) => request<Collection>(`${workspacePath(wid)}/collections`, json('POST', { name })),
    sources: (wid: string, signal?: AbortSignal) => request<{ items: Source[] }>(`${workspacePath(wid)}/sources`, { signal }),
    createSource: (wid: string, body: unknown) => request<Source>(`${workspacePath(wid)}/sources`, json('POST', body)),
    rebindSource: (wid: string, sid: string, body: unknown) => request<Source>(`${workspacePath(wid)}/sources/${enc(sid)}`, json('PUT', body)),
    resources: (wid: string, sid: string, signal?: AbortSignal) => request<{ items: Resource[] }>(`${workspacePath(wid)}/sources/${enc(sid)}/resources`, { signal }),
    slideMetadata: (wid: string, ref: SlideRef, signal?: AbortSignal) => request<Resource>(`${routes.slidePath(wid, ref)}/metadata`, { signal }),
    register: (wid: string, sid: string, body: unknown) => request<Resource>(`${workspacePath(wid)}/sources/${enc(sid)}/resources`, json('POST', body)),
    discover: (wid: string, sid: string) => request<{ items: Resource[]; errors: unknown[] }>(`${workspacePath(wid)}/sources/${enc(sid)}/discover`, json('POST')),
    upload: (wid: string, kind: string, file: File) => { const body = new FormData(); body.append('file', file); return request<Resource>(`${workspacePath(wid)}/uploads?kind=${enc(kind)}`, { method: 'POST', body }); },
    patches: (wid: string, body: unknown, signal?: AbortSignal) => request<Page<Patch>>(`${workspacePath(wid)}/patches/query`, { ...json('POST', body), signal }),
    patch: (wid: string, pid: string, signal?: AbortSignal) => request<Patch>(patchPath(wid, pid), { signal }),
    context: async (wid: string, patch: Patch, signal?: AbortSignal) => {
      const data = await request<Context>(`${patchPath(wid, patch.patch_id)}/context?${new URLSearchParams({ binding_id: patch.current_binding!.binding_id, revision: String(patch.current_binding!.revision), pixel_version: String(patch.current_pixel_version) })}`, { signal });
      return base === LOCAL_BASE ? data : { ...data, thumbnail_url: ownerUrl(data.thumbnail_url), region_url: ownerUrl(data.region_url) };
    },
    location: (wid: string, pid: string, body: unknown, remove = false) => request<Patch>(`${patchPath(wid, pid)}/location`, json(remove ? 'DELETE' : 'PUT', body)),
    regenerate: (wid: string, pid: string, body: unknown) => request<Patch>(`${patchPath(wid, pid)}/pixel-versions`, json('POST', body)),
    importManifest: (wid: string, manifest: unknown) => request<Job>(`${workspacePath(wid)}/imports`, json('POST', manifest)),
    importCsv: (wid: string, body: unknown) => request<Job>(`${workspacePath(wid)}/imports/csv`, json('POST', body)),
    jobs: (wid: string, signal?: AbortSignal) => request<{ items: Job[] }>(`${workspacePath(wid)}/jobs`, { signal }),
    job: (jid: string, signal?: AbortSignal) => request<Job>(`${base}/jobs/${enc(jid)}`, { signal }),
    cancelJob: (jid: string) => request<Job>(`${base}/jobs/${enc(jid)}/cancel`, json('POST')),
    resumeJob: (jid: string, mode: 'continue' | 'retry_errors') => request<Job>(`${base}/jobs/${enc(jid)}/resume`, json('POST', { mode })),
    view: (wid: string, signal?: AbortSignal) => request<ViewState>(`${workspacePath(wid)}/view-state`, { signal, timeoutMs: 10000 }),
    saveView: (wid: string, view: ViewState) => request<ViewState>(`${workspacePath(wid)}/view-state`, { ...json('PUT', view), timeoutMs: 10000 }),
    export: (wid: string) => request<unknown>(`${workspacePath(wid)}/export`, json('POST')),
    importSnapshot: (snapshot: unknown) => request<Workspace>(`${base}/workspaces/import`, json('POST', snapshot)),
  };
}
export type ApiClient = ReturnType<typeof createApi>;
export const api = createApi();
// A desktop dialog can only be requested from this computer, never a proxy.
export const pickLocal = (kind: OpenKind) => request<OpenResult | null>(`${LOCAL_BASE}/filesystem/pick`, json('POST', { kind }));
export const serversApi = {
  list: (signal?: AbortSignal) => request<{ items: ServerProfile[] }>(`${LOCAL_BASE}/servers`, { signal, timeoutMs: 10000 }),
  save: (body: { name: string; endpoint: string; token?: string }, id?: string) => request<ServerProfile>(`${LOCAL_BASE}/servers${id ? `/${enc(id)}` : ''}`, { ...json(id ? 'PUT' : 'POST', body), timeoutMs: 20000 }),
};
