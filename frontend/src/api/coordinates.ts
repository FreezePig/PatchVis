import { enc, request, type ApiClient } from './client';
import type { Resource, SlideRef } from './types';

export interface CoordinateRow {
  patch_id: string;
  x: number;
  y: number;
  source_row: number | null;
  grid_indices: [number, number];
  tissue_fraction: number;
  parent_rows: Record<string, number>;
  warning: string | null;
}
export interface CoordinateCollection {
  collection_id: string;
  name: string;
  slide_ref: SlideRef;
  slide_name: string;
  source_h5: string | null;
  attrs: Record<string, string | number | boolean>;
  count: number;
  source_count: number;
  skipped_count: number;
  warning_count: number;
  warnings: { patch_id: string; reason: string }[];
  width: number;
  height: number;
  undo_available: boolean;
  extension_reasons: string[];
}
export interface CoordinateFiles {
  path: string;
  parent: string | null;
  directories: { name: string; path: string }[];
  files: { name: string; path: string; kind: 'slide' | 'h5' | 'manifest' }[];
}
export interface CoordinateOperation {
  operation_id: string;
  state: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  processed: number;
  total: number | null;
  phase?: 'tissue' | 'windows';
  result: { collections?: CoordinateCollection[]; collection?: CoordinateCollection; errors?: { path: string; message: string }[]; filename?: string; download_url?: string; saved_path?: string; skipped_count?: number } | null;
  error: string | null;
}
export interface SplitOptions {
  slide_ref: SlideRef;
  native_level: number;
  reference_size: number;
  native_mpp?: number;
  image_uid?: string;
  tissue_threshold: number;
  stride?: number;
  overlap?: number;
  roi?: { x: number; y: number; width: number; height: number };
  name?: string;
}
const body = (value: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(value) });
export function coordinateApi(api: ApiClient) {
  const root = (wid: string) => `${api.workspacePath(wid)}/coordinate-collections`;
  const collection = (wid: string, cid: string) => `${root(wid)}/${enc(cid)}`;
  return {
    files: (wid: string, path = '', signal?: AbortSignal) => request<CoordinateFiles>(`${api.workspacePath(wid)}/coordinate-files?path=${enc(path)}`, { signal }),
    collections: (wid: string, signal?: AbortSignal) => request<{ items: CoordinateCollection[] }>(root(wid), { signal }),
    collection: (wid: string, cid: string, signal?: AbortSignal) => request<CoordinateCollection>(collection(wid, cid), { signal }),
    deleteCollection: (wid: string, cid: string) => request<{ deleted: boolean }>(collection(wid, cid), { method: 'DELETE' }),
    rows: (wid: string, cid: string, offset = 0, signal?: AbortSignal, limit = 10000) => request<{ items: CoordinateRow[]; total: number }>(`${collection(wid, cid)}/rows?offset=${offset}&limit=${limit}`, { signal }),
    row: (wid: string, cid: string, pid: string, signal?: AbortSignal) => request<CoordinateRow>(`${collection(wid, cid)}/rows/${enc(pid)}`, { signal }),
    open: (wid: string, wsi: string, h5: string[], anomaly_policy: 'skip' | 'keep') => request<CoordinateOperation>(`${root(wid)}/open`, body({ wsi, h5, anomaly_policy })),
    batch: (wid: string, anomaly_policy: 'skip' | 'keep') => request<CoordinateOperation>(`${root(wid)}/discover`, body({ anomaly_policy })),
    split: (wid: string, options: SplitOptions) => request<CoordinateOperation>(`${root(wid)}/split`, body(options)),
    operation: (id: string, signal?: AbortSignal) => request<CoordinateOperation>(`${api.base}/coordinate-operations/${enc(id)}`, { signal }),
    cancel: (id: string) => request<CoordinateOperation>(`${api.base}/coordinate-operations/${enc(id)}/cancel`, body({})),
    add: (wid: string, cid: string, x: number, y: number) => request<CoordinateRow>(`${collection(wid, cid)}/rows`, body({ x, y })),
    remove: (wid: string, cid: string, ids: string[]) => request<CoordinateCollection>(`${collection(wid, cid)}/delete`, body({ ids })),
    undo: (wid: string, cid: string) => request<CoordinateCollection>(`${collection(wid, cid)}/undo`, body({})),
    closeSession: (wid: string, cid: string) => request<{ closed: boolean }>(`${collection(wid, cid)}/close-session`, body({})),
    export: (wid: string, cid: string, options: { filename: string; save: boolean; skip_anomalies: boolean; extended: boolean; parents?: Record<string, string> }) => request<CoordinateOperation>(`${collection(wid, cid)}/export`, body(options)),
    imageUrl: (wid: string, cid: string, pid: string, preview = false) => `${collection(wid, cid)}/rows/${enc(pid)}/image${preview ? '?max_size=512' : ''}`,
    slideUrl: (wid: string, ref: SlideRef) => `${api.slidePath(wid, ref)}/zoom.dzi`,
    thumbnailUrl: (wid: string, ref: SlideRef) => `${api.slidePath(wid, ref)}/thumbnail?max_size=512`,
  };
}
export type CoordinatesApi = ReturnType<typeof coordinateApi>;
export type CoordinateSlide = { ref: SlideRef; resource: Resource };
