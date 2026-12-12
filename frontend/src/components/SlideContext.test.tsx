import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as client from '../api/client';
import type { Context } from '../api/types';
import { identityKey } from '../state/identity';
import { currentIdentity, useWorkbench } from '../state/workbench';
import { deferred, makeContext, makePatch, resetWorkbench } from '../test/fixtures';
import { SlideContext } from './SlideContext';

function CurrentContext() {
  const patch = useWorkbench(s => s.detail);
  return patch ? <SlideContext patch={patch} /> : null;
}
function mount(query = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  render(<QueryClientProvider client={query}><CurrentContext /></QueryClientProvider>);
  return query;
}
beforeEach(() => {
  resetWorkbench(makePatch());
  vi.spyOn(client, 'imageBlob').mockResolvedValue(new Blob(['image'], { type: 'image/png' }));
});
describe('conditional context rendering', () => {
  it('does not request or render slide images when view eligibility is false', async () => {
    resetWorkbench(makePatch({ context_eligible: false }));
    const context = vi.spyOn(client.api, 'context').mockResolvedValue(makeContext());
    mount();
    expect(screen.queryByTestId('slide-context')).not.toBeInTheDocument();
    expect(context).not.toHaveBeenCalled(); expect(client.imageBlob).not.toHaveBeenCalled();
  });
  it('discards a response that arrives after switching mode', async () => {
    const response = deferred<Context>(); vi.spyOn(client.api, 'context').mockReturnValue(response.promise);
    mount(); expect(screen.getByTestId('slide-context')).toBeInTheDocument();
    act(() => useWorkbench.getState().setMode('slide'));
    await act(async () => response.resolve(makeContext()));
    expect(screen.queryByTestId('slide-context')).not.toBeInTheDocument(); expect(client.imageBlob).not.toHaveBeenCalled();
  });
  it('does not reuse cached results when the current patch is ineligible', () => {
    resetWorkbench(makePatch({ context_eligible: false }));
    const query = new QueryClient();
    query.setQueryData(['context', identityKey(currentIdentity())], { identity: currentIdentity(), context: makeContext() });
    const context = vi.spyOn(client.api, 'context').mockResolvedValue(makeContext());
    mount(query); expect(screen.queryByTestId('slide-context')).not.toBeInTheDocument(); expect(context).not.toHaveBeenCalled();
  });
  it('rejects old revision 1 context after delete and recreation with a new binding ID', async () => {
    const old = deferred<Context>(), next = deferred<Context>();
    const request = vi.spyOn(client.api, 'context').mockImplementation((_wid, patch) => patch.current_binding!.binding_id === 'binding-a' ? old.promise : next.promise);
    mount(); await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
    act(() => {
      const token = useWorkbench.getState().beginDetailMutation();
      useWorkbench.getState().acceptDetail(token, makePatch({ current_binding: null, location: null, context_eligible: false }));
    });
    expect(screen.queryByTestId('slide-context')).not.toBeInTheDocument();
    act(() => {
      const token = useWorkbench.getState().beginDetailMutation();
      useWorkbench.getState().acceptDetail(token, makePatch({ current_binding: { binding_id: 'binding-new', revision: 1 }, location: { ...makePatch().location!, binding_id: 'binding-new' } }));
    });
    await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
    await act(async () => next.resolve({ ...makeContext(), thumbnail_url: '/thumbnail/new', region_url: '/region/new' }));
    await waitFor(() => expect(client.imageBlob).toHaveBeenCalledWith('/region/new', expect.any(AbortSignal)));
    await act(async () => old.resolve(makeContext()));
    expect(vi.mocked(client.imageBlob).mock.calls.some(([url]) => url.includes('/old'))).toBe(false);
  });
  it('rejects context from a different complete resource reference', async () => {
    vi.spyOn(client.api, 'context').mockResolvedValue({ ...makeContext(), slide_ref: { source_id: 'other', slide_id: 'slide-1', content_version: 'sv-1' } });
    mount(); await screen.findByText('当前位置与返回资源不一致，请刷新详情'); expect(client.imageBlob).not.toHaveBeenCalled();
  });
  it('draws the footprint only after a guarded thumbnail load, and removes it on selection change', async () => {
    vi.spyOn(client.api, 'context').mockResolvedValue(makeContext());
    mount();
    const image = await screen.findByAltText('关联 slide 全图');
    expect(screen.queryByTestId('patch-overlay')).not.toBeInTheDocument();
    fireEvent.load(image); expect(screen.getByTestId('patch-overlay')).toBeInTheDocument();
    act(() => useWorkbench.getState().selectPatch('other'));
    fireEvent.load(image); expect(screen.queryByTestId('patch-overlay')).not.toBeInTheDocument();
  });
});
