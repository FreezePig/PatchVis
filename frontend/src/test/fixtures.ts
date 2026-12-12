import type { Context, Patch } from '../api/types';
import { useWorkbench } from '../state/workbench';

export function makePatch(overrides: Partial<Patch> = {}): Patch {
  return {
    patch_id: 'p-1', external_patch_id: 'image-001', collection_id: 'c-1', current_pixel_version: 1,
    current_binding: { binding_id: 'binding-a', revision: 1 }, input_provenance: {}, metadata: { existing_label: 'region-a' },
    pixel: { patch_id: 'p-1', pixel_version: 1, pixel_size_px: [256, 256], source: { type: 'asset', asset_ref: { source_id: 'local', asset_id: 'asset-1', content_version: 'av-1' } }, recipe: { color_policy: 'srgb-v1' } },
    location: { binding_id: 'binding-a', revision: 1, pixel_version: 1, state: 'bound', slide_ref: { source_id: 'remote', slide_id: 'slide-1', content_version: 'sv-1' }, geometry_l0: { x: 100, y: 200, width: 1024, height: 1024 }, patch_to_slide_l0: [[4, 0, 100], [0, 4, 200], [0, 0, 1]] },
    location_status: 'bound', location_issues: [], context_eligible: true,
    ...overrides,
  };
}
export function makeContext(patch = makePatch()): Context {
  return { slide_ref: patch.location!.slide_ref, geometry_l0: patch.location!.geometry_l0, patch_to_slide_l0: patch.location!.patch_to_slide_l0, dimensions_l0: [40000, 30000], thumbnail_url: '/thumbnail/old', region_url: '/region/old' };
}
export function resetWorkbench(patch: Patch | null = null) {
  useWorkbench.setState({ workspace: 'w-1', mode: 'patch', epoch: 1, detailSequence: 1, restoreSequence: 0, collection: null, selectedPatch: patch?.patch_id ?? null, comparison: [], search: '', metadataKey: '', metadataValue: '', offset: 0, slide: null, detail: patch, detailError: null, restoring: false });
}
export function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
