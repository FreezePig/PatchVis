import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { ViewState } from '../api/types';
import { useWorkbench } from '../state/workbench';
import { deferred, resetWorkbench } from '../test/fixtures';
import { useWorkbenchLifecycle } from './useWorkbenchLifecycle';

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
function Wrapper({ children }: { children: ReactNode }) { return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>; }
function Lifecycle() {
  const { viewError, retryView } = useWorkbenchLifecycle();
  const restoring = useWorkbench(s => s.restoring), workspace = useWorkbench(s => s.workspace);
  return <><div>{workspace}:{restoring ? 'restoring' : 'ready'}</div>{viewError && <p role="alert">{viewError}</p>}<button onClick={() => { void retryView(); }}>retry view</button></>;
}
beforeEach(() => {
  resetWorkbench();
  queryClient.clear();
  vi.spyOn(api, 'view').mockResolvedValue({});
  vi.spyOn(api, 'jobs').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'saveView').mockResolvedValue({});
  vi.spyOn(api, 'patch').mockRejectedValue(new Error('unused'));
});
it('requests and completes restore when the same workspace is reopened', async () => {
  const view = vi.spyOn(api, 'view').mockResolvedValue({ selected_collection_id: 'saved-collection' });
  useWorkbench.getState().openWorkspace('w-1');
  render(<Lifecycle />, { wrapper: Wrapper });
  await screen.findByText('w-1:ready');
  expect(view).toHaveBeenCalledTimes(1);
  act(() => useWorkbench.getState().openWorkspace('w-1'));
  await waitFor(() => expect(view).toHaveBeenCalledTimes(2));
  await screen.findByText('w-1:ready');
  expect(useWorkbench.getState().collection).toBe('saved-collection');
});
it('a late first restore cannot complete or overwrite a newer open of the same workspace', async () => {
  const first = deferred<ViewState>(), second = deferred<ViewState>();
  const view = vi.spyOn(api, 'view').mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
  useWorkbench.getState().openWorkspace('w-1');
  render(<Lifecycle />, { wrapper: Wrapper });
  await waitFor(() => expect(view).toHaveBeenCalledTimes(1));
  act(() => useWorkbench.getState().openWorkspace('w-1'));
  await waitFor(() => expect(view).toHaveBeenCalledTimes(2));
  await act(async () => first.resolve({ selected_collection_id: 'obsolete' }));
  expect(screen.getByText('w-1:restoring')).toBeInTheDocument();
  expect(useWorkbench.getState().collection).toBeNull();
  await act(async () => second.resolve({ selected_collection_id: 'current' }));
  await screen.findByText('w-1:ready'); expect(useWorkbench.getState().collection).toBe('current');
});
it('finishRestore only applies to the current workspace opening', () => {
  useWorkbench.getState().openWorkspace('w-1'); const old = useWorkbench.getState().restoreSequence;
  useWorkbench.getState().openWorkspace('w-1'); useWorkbench.getState().finishRestore('w-1', old);
  expect(useWorkbench.getState().restoring).toBe(true);
  useWorkbench.getState().finishRestore('w-1', useWorkbench.getState().restoreSequence);
  expect(useWorkbench.getState().restoring).toBe(false);
});

it('retains a failed save and retries the latest local viewport without reopening the workspace', async () => {
  const save = vi.mocked(api.saveView).mockRejectedValueOnce(new Error('offline'));
  useWorkbench.getState().selectSlide({ source_id: 's', slide_id: 'slide', content_version: 'v' });
  render(<Lifecycle />, { wrapper: Wrapper });
  await screen.findByRole('alert');
  expect(save).toHaveBeenCalledTimes(1);
  const viewport = { x: .2, y: .1, width: .3, height: .2 };
  act(() => useWorkbench.getState().setViewport(viewport));
  fireEvent.click(screen.getByText('retry view'));
  await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  expect(save).toHaveBeenLastCalledWith('w-1', expect.objectContaining({ viewer_mode: 'slide', slide_view: expect.objectContaining({ viewport }) }));
  expect(useWorkbench.getState().slide?.viewport).toEqual(viewport);
  expect(useWorkbench.getState().restoring).toBe(false);
});

it('serializes view writes and never discards a newer edit when an older PUT completes', async () => {
  const first = deferred<ViewState>();
  const save = vi.mocked(api.saveView).mockReturnValueOnce(first.promise);
  render(<Lifecycle />, { wrapper: Wrapper });
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  act(() => useWorkbench.getState().setFilter('latest local selection'));
  // Force a flush while the original PUT is still running.
  fireEvent.click(screen.getByText('retry view'));
  expect(save).toHaveBeenCalledTimes(1);
  await act(async () => first.resolve({}));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  expect(save).toHaveBeenLastCalledWith('w-1', expect.objectContaining({ search: 'latest local selection' }));
});

it('does not overwrite the saved view after a failed initial restore and provides a working retry', async () => {
  vi.mocked(api.view).mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ viewer_mode: 'slide', selected_collection_id: 'saved' });
  useWorkbench.getState().openWorkspace('w-1');
  render(<Lifecycle />, { wrapper: Wrapper });
  expect(await screen.findByRole('alert')).toHaveTextContent('视图恢复失败');
  expect(screen.getByText('w-1:restoring')).toBeInTheDocument();
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 550)); });
  expect(api.saveView).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('retry view'));
  await screen.findByText('w-1:ready');
  expect(useWorkbench.getState().collection).toBe('saved');
  expect(useWorkbench.getState().mode).toBe('slide');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('keeps an offline workspace view when switching away and back', async () => {
  let connected = false;
  vi.mocked(api.saveView).mockImplementation(async (id) => {
    if (id === 'w-1' && !connected) throw new Error('offline');
    return {};
  });
  useWorkbench.getState().setFilter('unsaved w-1');
  render(<Lifecycle />, { wrapper: Wrapper });
  await screen.findByRole('alert');
  act(() => useWorkbench.getState().openWorkspace('w-2'));
  await screen.findByText('w-2:ready');
  act(() => useWorkbench.getState().openWorkspace('w-1'));
  await screen.findByText('w-1:ready');
  expect(useWorkbench.getState().search).toBe('unsaved w-1');
  connected = true;
  fireEvent.click(screen.getByText('retry view'));
  await waitFor(() => expect(api.saveView).toHaveBeenLastCalledWith('w-1', expect.objectContaining({ search: 'unsaved w-1' })));
});

it('ignores a late save failure from a different workspace', async () => {
  const first = deferred<ViewState>();
  vi.mocked(api.saveView).mockReturnValueOnce(first.promise);
  render(<Lifecycle />, { wrapper: Wrapper });
  await waitFor(() => expect(api.saveView).toHaveBeenCalledTimes(1));
  act(() => useWorkbench.getState().openWorkspace('w-2'));
  await screen.findByText('w-2:ready');
  act(() => useWorkbench.getState().setFilter('new workspace edit'));
  await act(async () => first.reject(new Error('old workspace offline')));
  await waitFor(() => expect(api.saveView).toHaveBeenLastCalledWith('w-2', expect.anything()));
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});
