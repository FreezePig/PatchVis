import { act, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, expect, it, vi } from 'vitest';
import { createApi } from '../api/client';
import type { ApiClient } from '../api/client';
import type { ViewState } from '../api/types';
import { createViewQueue, ServiceContext } from '../api/service-context';
import type { ViewQueue } from '../api/service-context';
import { useWorkbench } from '../state/workbench';
import { deferred, resetWorkbench } from '../test/fixtures';
import { useWorkbenchLifecycle } from './useWorkbenchLifecycle';

function Harness() {
  const { viewError } = useWorkbenchLifecycle();
  const state = useWorkbench();
  return <><p>{state.workspace}:{state.restoring ? 'restoring' : 'ready'}</p>{viewError && <p role="alert">{viewError}</p>}</>;
}
function mount(api: ApiClient, queue: ViewQueue) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><ServiceContext.Provider value={{ api, viewQueue: queue, server: { server_id: api.base, name: '测试服务', kind: 'remote' } }}><Harness /></ServiceContext.Provider></QueryClientProvider>);
}
function prepare(id: string) {
  const api = createApi('/api/v1/servers/' + id + '/proxy');
  vi.spyOn(api, 'view').mockResolvedValue({});
  vi.spyOn(api, 'jobs').mockResolvedValue({ items: [] });
  return api;
}
beforeEach(() => { resetWorkbench(); });

it('finishes late and queued view writes on the old service after switching owners', async () => {
  const old = prepare('old'), next = prepare('new'), first = deferred<ViewState>();
  const oldSave = vi.spyOn(old, 'saveView').mockResolvedValue({}).mockReturnValueOnce(first.promise);
  const nextSave = vi.spyOn(next, 'saveView').mockResolvedValue({});
  const oldPage = mount(old, createViewQueue());
  await waitFor(() => expect(oldSave).toHaveBeenCalledTimes(1));
  act(() => useWorkbench.getState().setFilter('latest old-owner edit'));
  oldPage.unmount();
  act(() => useWorkbench.getState().openWorkspace('w-2'));
  mount(next, createViewQueue());
  await screen.findByText('w-2:ready');
  act(() => useWorkbench.getState().setFilter('new-owner edit'));
  await waitFor(() => expect(nextSave).toHaveBeenCalled());
  await act(async () => first.resolve({}));
  await waitFor(() => expect(oldSave).toHaveBeenLastCalledWith('w-1', expect.objectContaining({ search: 'latest old-owner edit' })));
  expect(nextSave.mock.calls.every(([wid]) => wid === 'w-2')).toBe(true);
  expect(useWorkbench.getState().workspace).toBe('w-2');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('retains an offline service view queue and restores it when that service is revisited', async () => {
  const owner = prepare('offline'), queue = createViewQueue();
  let online = false;
  const save = vi.spyOn(owner, 'saveView').mockImplementation(async () => { if (!online) throw new Error('offline'); return {}; });
  useWorkbench.getState().setFilter('unsaved owner view');
  const first = mount(owner, queue);
  await screen.findByRole('alert');
  first.unmount();
  act(() => useWorkbench.getState().openWorkspace(null));
  online = true;
  act(() => useWorkbench.getState().openWorkspace('w-1'));
  mount(owner, queue);
  await screen.findByText('w-1:ready');
  expect(useWorkbench.getState().search).toBe('unsaved owner view');
  await waitFor(() => expect(save).toHaveBeenLastCalledWith('w-1', expect.objectContaining({ search: 'unsaved owner view' })));
});
