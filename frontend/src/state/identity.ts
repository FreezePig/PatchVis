import type { Context, Patch, SlideRef } from '../api/types';

export interface Identity {
  workspace: string | null; mode: 'patch' | 'slide'; epoch: number; patchId: string | null;
  pixelVersion: number | null; bindingId: string | null; bindingRevision: number | null;
  resource: unknown; slideResource: SlideRef | null;
}
export function stable(value: unknown): string {
  if (value === undefined) return 'null';
  if (Array.isArray(value)) return `[${value.map(stable).join(',')}]`;
  if (value !== null && typeof value === 'object') return `{${Object.entries(value).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => `${JSON.stringify(k)}:${stable(v)}`).join(',')}}`;
  return JSON.stringify(value);
}
export const identityKey = (identity: Identity) => stable(identity);
export const sameIdentity = (a: Identity, b: Identity) => identityKey(a) === identityKey(b);
export function patchSignature(patch: Patch): string {
  return stable({ patchId: patch.patch_id, pixelVersion: patch.current_pixel_version, binding: patch.current_binding, source: patch.pixel?.source, location: patch.location, eligible: patch.context_eligible });
}
export function eligible(patch: Patch | null): boolean {
  const loc = patch?.location;
  const pointer = patch?.current_binding;
  if (!patch?.context_eligible || !loc || !pointer || loc.state !== 'bound' || loc.pixel_version !== patch.current_pixel_version || pointer.binding_id !== loc.binding_id || pointer.revision !== loc.revision) return false;
  const ref = loc.slide_ref, g = loc.geometry_l0, m = loc.patch_to_slide_l0;
  return !!(ref?.source_id && ref.slide_id && ref.content_version && g && [g.x, g.y, g.width, g.height].every(Number.isInteger) && g.x >= 0 && g.y >= 0 && g.width > 0 && g.height > 0 && m?.length === 3 && m.every(row => row.length === 3 && row.every(Number.isFinite)) && m[0][0] > 0 && m[1][1] > 0 && m[0][1] === 0 && m[1][0] === 0 && m[2][0] === 0 && m[2][1] === 0 && m[2][2] === 1);
}
export function contextMatches(context: Context, patch: Patch): boolean {
  return eligible(patch) && stable(context.slide_ref) === stable(patch.location!.slide_ref) && stable(context.geometry_l0) === stable(patch.location!.geometry_l0) && stable(context.patch_to_slide_l0) === stable(patch.location!.patch_to_slide_l0) && context.dimensions_l0?.length === 2 && context.dimensions_l0.every(n => Number.isFinite(n) && n > 0) && context.geometry_l0.x + context.geometry_l0.width <= context.dimensions_l0[0] && context.geometry_l0.y + context.geometry_l0.height <= context.dimensions_l0[1] && !!context.thumbnail_url && !!context.region_url;
}
