import { create } from 'zustand';
import type { Patch, SlideRef, SlideView, SlideViewport, ViewState } from '../api/types';
import type { Identity } from './identity';
import { identityKey, patchSignature, stable } from './identity';

type Mode = 'patch' | 'slide';
interface Workbench {
  workspace: string | null; mode: Mode; epoch: number; detailSequence: number; restoreSequence: number;
  collection: string | null; selectedPatch: string | null; comparison: string[];
  search: string; metadataKey: string; metadataValue: string; offset: number;
  slide: SlideView | null; detail: Patch | null; detailError: string | null; restoring: boolean;
  openWorkspace: (id: string | null) => void;
  restore: (wid: string, epoch: number, view: ViewState) => void;
  finishRestore: (wid: string, sequence: number) => void;
  setMode: (mode: Mode) => void;
  selectPatch: (id: string | null) => void;
  selectSlide: (ref: SlideRef) => void;
  clearSlideView: () => void;
  reloadSlideView: () => void;
  setViewport: (viewport: SlideViewport) => void;
  setObjectivePower: (power: number | null) => void;
  setCollection: (id: string | null) => void;
  setFilter: (search: string, key?: string, value?: string) => void;
  setOffset: (offset: number) => void;
  toggleComparison: (id: string) => void;
  clearComparison: () => void;
  invalidateDetail: () => void;
  beginDetailMutation: () => Identity;
  acceptDetail: (identity: Identity, patch: Patch) => boolean;
  rejectDetail: (identity: Identity, error: string) => void;
}
const clearDetail = { detail: null, detailError: null };
export const useWorkbench = create<Workbench>((set, get) => ({
  workspace: null, mode: 'patch', epoch: 0, detailSequence: 0, restoreSequence: 0, collection: null, selectedPatch: null, comparison: [], search: '', metadataKey: '', metadataValue: '', offset: 0, slide: null, detail: null, detailError: null, restoring: false,
  openWorkspace: id => set(s => ({ workspace: id, mode: 'patch', epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, restoreSequence: s.restoreSequence + 1, collection: null, selectedPatch: null, comparison: [], search: '', metadataKey: '', metadataValue: '', offset: 0, slide: null, ...clearDetail, restoring: !!id })),
  restore: (wid, epoch, view) => {
    const s = get();
    if (s.workspace !== wid || s.epoch !== epoch || !s.restoring) return;
    const validRef = view.slide_view?.slide_ref;
    set({ mode: view.viewer_mode === 'slide' ? 'slide' : 'patch', collection: typeof view.selected_collection_id === 'string' ? view.selected_collection_id : null, selectedPatch: typeof view.selected_patch_id === 'string' ? view.selected_patch_id : null, comparison: Array.isArray(view.comparison_ids) ? [...new Set(view.comparison_ids.filter(x => typeof x === 'string'))].slice(0, 8) : [], slide: validRef?.source_id && validRef.slide_id && validRef.content_version ? view.slide_view : null, search: typeof view.search === 'string' ? view.search : '', offset: Number.isInteger(view.offset) && view.offset! >= 0 ? view.offset! : 0, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, restoring: false, ...clearDetail });
  },
  finishRestore: (wid, sequence) => { if (get().workspace === wid && get().restoreSequence === sequence) set({ restoring: false }); },
  setMode: mode => set(s => s.mode === mode ? {} : ({ mode, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail })),
  selectPatch: id => set(s => ({ selectedPatch: id, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail })),
  selectSlide: ref => set(s => ({ slide: { slide_ref: ref }, mode: 'slide', epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail })),
  clearSlideView: () => set(s => s.slide ? { slide: { ...s.slide, paused: true }, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail } : {}),
  reloadSlideView: () => set(s => s.slide ? { slide: { ...s.slide, paused: false }, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail } : {}),
  setViewport: viewport => set(s => s.slide ? { slide: { ...s.slide, viewport } } : {}),
  setObjectivePower: power => set(s => s.slide && (power === null || Number.isFinite(power) && power > 0 && power <= 1000) ? { slide: { ...s.slide, objective_power_override: power } } : {}),
  setCollection: id => set(s => ({ collection: id, selectedPatch: null, comparison: [], offset: 0, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail })),
  setFilter: (search, key = '', value = '') => set(s => ({ search, metadataKey: key, metadataValue: value, offset: 0, selectedPatch: null, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail })),
  setOffset: offset => set(s => ({ offset: Math.max(0, offset), selectedPatch: null, epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail })),
  toggleComparison: id => set(s => ({ comparison: s.comparison.includes(id) ? s.comparison.filter(x => x !== id) : s.comparison.length < 8 ? [...s.comparison, id] : s.comparison })),
  clearComparison: () => set({ comparison: [] }),
  invalidateDetail: () => set(s => ({ epoch: s.epoch + 1, detailSequence: s.detailSequence + 1, ...clearDetail })),
  beginDetailMutation: () => { set(s => ({ epoch: s.epoch + 1, ...clearDetail })); return currentIdentity(); },
  acceptDetail: (identity, patch) => {
    const s = get();
    if (identityKey(currentIdentity()) !== identityKey(identity) || s.mode !== 'patch' || s.selectedPatch !== patch.patch_id) return false;
    const changed = s.detail && patchSignature(s.detail) !== patchSignature(patch);
    set({ detail: patch, detailError: null, epoch: changed ? s.epoch + 1 : s.epoch });
    return true;
  },
  rejectDetail: (identity, error) => { if (isCurrent(identity)) set({ detailError: error, detail: null }); },
}));
export function currentIdentity(): Identity {
  const s = useWorkbench.getState(), p = s.mode === 'patch' ? s.detail : null;
  return { workspace: s.workspace, mode: s.mode, epoch: s.epoch, patchId: s.mode === 'patch' ? s.selectedPatch : null, pixelVersion: p?.current_pixel_version ?? null, bindingId: p?.current_binding?.binding_id ?? null, bindingRevision: p?.current_binding?.revision ?? null, resource: p?.pixel?.source ?? (s.mode === 'slide' ? s.slide?.slide_ref ?? null : null), slideResource: p?.location?.slide_ref ?? (s.mode === 'slide' ? s.slide?.slide_ref ?? null : null) };
}
export const isCurrent = (identity: Identity) => identityKey(currentIdentity()) === identityKey(identity);
export function serializeView(): ViewState {
  const s = useWorkbench.getState();
  return { viewer_mode: s.mode, selected_collection_id: s.collection, selected_patch_id: s.selectedPatch, comparison_ids: s.comparison, slide_view: s.slide, search: s.search, offset: s.offset };
}
export const slideKey = (ref: SlideRef | null | undefined) => stable(ref ?? null);
