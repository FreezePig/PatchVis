import { beforeEach, describe, expect, it } from 'vitest';
import { contextMatches, eligible, identityKey, stable } from './identity';
import { currentIdentity, isCurrent, serializeView, useWorkbench } from './workbench';
import { makeContext, makePatch, resetWorkbench } from '../test/fixtures';

beforeEach(() => resetWorkbench(makePatch()));
describe('complete rendering identity', () => {
  it('rejects a late detail response after selection changes, including reselecting the same patch', () => {
    const identity = currentIdentity();
    useWorkbench.getState().selectPatch('p-2'); useWorkbench.getState().selectPatch('p-1');
    expect(useWorkbench.getState().acceptDetail(identity, makePatch())).toBe(false);
    expect(useWorkbench.getState().detail).toBeNull();
  });
  it('invalidates old context on binding delete and recreation at revision 1', () => {
    const old = currentIdentity();
    const cleared = makePatch({ current_binding: null, location: null, location_status: 'unbound', context_eligible: false });
    const token = useWorkbench.getState().beginDetailMutation();
    expect(useWorkbench.getState().detail).toBeNull();
    expect(isCurrent(old)).toBe(false);
    expect(useWorkbench.getState().acceptDetail(token, cleared)).toBe(true);
    const next = makePatch({ current_binding: { binding_id: 'binding-new', revision: 1 }, location: { ...makePatch().location!, binding_id: 'binding-new', revision: 1 } });
    const recreate = useWorkbench.getState().beginDetailMutation();
    expect(useWorkbench.getState().acceptDetail(recreate, next)).toBe(true);
    expect(currentIdentity().bindingRevision).toBe(1);
    expect(currentIdentity().bindingId).toBe('binding-new');
    expect(isCurrent(old)).toBe(false);
    expect(currentIdentity().epoch).toBeGreaterThan(old.epoch);
  });
  it('clears detail on mode and workspace switches', () => {
    const old = currentIdentity(); useWorkbench.getState().setMode('slide');
    expect(useWorkbench.getState().detail).toBeNull(); expect(isCurrent(old)).toBe(false);
    useWorkbench.getState().openWorkspace('w-2'); expect(isCurrent(old)).toBe(false);
  });
  it.each(['source_id', 'slide_id', 'content_version'] as const)('invalidates context when the full slide ref %s changes', field => {
    const old = currentIdentity(), patch = makePatch();
    patch.location = { ...patch.location!, slide_ref: { ...patch.location!.slide_ref, [field]: 'changed' } };
    expect(useWorkbench.getState().acceptDetail(old, patch)).toBe(true);
    expect(isCurrent(old)).toBe(false);
    expect(currentIdentity().slideResource?.[field]).toBe('changed');
  });
  it('includes full pixel AssetRef and increments on pixel resource changes', () => {
    const old = currentIdentity(), patch = makePatch();
    patch.pixel = { ...patch.pixel, source: { type: 'asset', asset_ref: { source_id: 'another', asset_id: 'asset-1', content_version: 'av-1' } } };
    useWorkbench.getState().acceptDetail(old, patch);
    expect(isCurrent(old)).toBe(false); expect(identityKey(currentIdentity())).toContain('another');
  });
  it('increments the epoch for pixel version changes', () => {
    const old = currentIdentity(); useWorkbench.getState().acceptDetail(old, makePatch({ current_pixel_version: 2 }));
    expect(isCurrent(old)).toBe(false); expect(currentIdentity().pixelVersion).toBe(2);
  });
  it('tracks independent slide resource changes without creating or selecting patches', () => {
    useWorkbench.getState().selectSlide({ source_id: 's', slide_id: 'slide', content_version: 'v1' });
    const old = currentIdentity(); useWorkbench.getState().selectSlide({ source_id: 's', slide_id: 'slide', content_version: 'v2' });
    expect(isCurrent(old)).toBe(false); expect(currentIdentity().patchId).toBeNull(); expect(useWorkbench.getState().detail).toBeNull();
  });
});
describe('view eligibility and cache validation', () => {
  it('requires server eligibility even when a binding and cached context exist', () => {
    const patch = makePatch({ context_eligible: false }); expect(eligible(patch)).toBe(false); expect(contextMatches(makeContext(), patch)).toBe(false);
  });
  it('rejects mismatched pixel, pointer, unsupported transform and invalid geometry', () => {
    expect(eligible(makePatch({ current_pixel_version: 2 }))).toBe(false);
    expect(eligible(makePatch({ current_binding: { binding_id: 'other', revision: 1 } }))).toBe(false);
    const patch = makePatch(); patch.location!.patch_to_slide_l0 = [[0, 4, 1], [4, 0, 1], [0, 0, 1]]; expect(eligible(patch)).toBe(false);
    patch.location = { ...makePatch().location!, geometry_l0: { x: -1, y: 0, width: 1, height: 1 } }; expect(eligible(patch)).toBe(false);
  });
  it('validates response resource, geometry and transform before drawing', () => {
    const patch = makePatch(), context = makeContext(); expect(contextMatches(context, patch)).toBe(true);
    expect(contextMatches({ ...context, slide_ref: { ...context.slide_ref, content_version: 'wrong' } }, patch)).toBe(false);
    expect(contextMatches({ ...context, geometry_l0: { ...context.geometry_l0, x: 99 } }, patch)).toBe(false);
    expect(contextMatches({ ...context, dimensions_l0: [0, 0] }, patch)).toBe(false);
  });
  it('canonicalizes identity objects independent of property order', () => expect(stable({ b: 2, a: 1 })).toBe(stable({ a: 1, b: 2 })));
});
describe('persisted view state', () => {
  it('restores slide and gallery selections with independent viewport state', () => {
    useWorkbench.getState().openWorkspace('restored'); const epoch = useWorkbench.getState().epoch;
    const slide = { slide_ref: { source_id: 'remote', slide_id: 'slide-1', content_version: 'v1' }, viewport: { x: .2, y: .1, width: .4, height: .3 } };
    useWorkbench.getState().restore('restored', epoch, { viewer_mode: 'slide', selected_patch_id: 'p-1', selected_collection_id: 'c', comparison_ids: ['p-1', 'p-2'], slide_view: slide, offset: 100 });
    expect(serializeView()).toMatchObject({ viewer_mode: 'slide', selected_patch_id: 'p-1', selected_collection_id: 'c', comparison_ids: ['p-1', 'p-2'], slide_view: slide, offset: 100 });
    useWorkbench.getState().setMode('patch'); expect(useWorkbench.getState().selectedPatch).toBe('p-1'); expect(useWorkbench.getState().slide).toEqual(slide);
  });
  it('discards stale restore results after user interaction or workspace switch', () => {
    useWorkbench.getState().openWorkspace('w-1'); const epoch = useWorkbench.getState().epoch;
    useWorkbench.getState().setMode('slide'); useWorkbench.getState().restore('w-1', epoch, { viewer_mode: 'patch', selected_patch_id: 'stale' });
    expect(useWorkbench.getState().mode).toBe('slide'); expect(useWorkbench.getState().selectedPatch).toBeNull();
    useWorkbench.getState().openWorkspace('w-2'); useWorkbench.getState().restore('w-1', useWorkbench.getState().epoch, { selected_patch_id: 'stale' }); expect(useWorkbench.getState().selectedPatch).toBeNull();
  });
});
