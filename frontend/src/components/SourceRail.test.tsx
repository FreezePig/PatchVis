import { act, render, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { DirectoryScan } from '../api/types';
import { resetWorkbench } from '../test/fixtures';
import { SourceRail } from './SourceRail';

beforeEach(() => { vi.restoreAllMocks(); resetWorkbench(); });

it('batches scan list refreshes while publishing the first result and completion immediately', async () => {
  let now = 10000;
  vi.spyOn(Date, 'now').mockImplementation(() => now);
  let scan: DirectoryScan = { job_id: 'scan-1', state: 'queued', processed: 0, registered: 0, failed: 0, total: 6, errors: [] };
  vi.spyOn(api, 'discovery').mockImplementation(async () => scan);
  vi.spyOn(api, 'sources').mockResolvedValue({ items: [{ source_id: 'workspace-directory', name: 'LSCC', kind: 'filesystem', connected: true }] });
  vi.spyOn(api, 'collections').mockResolvedValue({ items: [] });
  const resources = vi.spyOn(api, 'resources').mockResolvedValue({ items: [] });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
  const page = render(<QueryClientProvider client={client}><SourceRail directory="/slides/LSCC" directorySourceId="workspace-directory" onUpload={vi.fn()} onAsset={vi.fn()} /></QueryClientProvider>);
  const idle = () => waitFor(() => expect(client.getQueryState(['resources', 'w-1', 'workspace-directory'])?.fetchStatus).toBe('idle'));
  await waitFor(() => expect(client.getQueryState(['directory-discovery', 'w-1'])?.status).toBe('success'));
  await idle();
  const initial = resources.mock.calls.length;
  const update = async (registered: number, state: DirectoryScan['state'], time: number) => {
    now = time;
    scan = { ...scan, registered, processed: registered, state };
    await act(async () => { client.setQueryData(['directory-discovery', 'w-1'], scan); });
  };
  await update(1, 'running', 11000);
  await waitFor(() => expect(resources).toHaveBeenCalledTimes(initial + 1));
  await idle();
  for (const [count, time] of [[2, 12000], [3, 13000], [4, 14000]]) await update(count, 'running', time);
  expect(resources).toHaveBeenCalledTimes(initial + 1);
  await update(5, 'running', 16001);
  await waitFor(() => expect(resources).toHaveBeenCalledTimes(initial + 2));
  await idle();
  await update(6, 'completed', 16100);
  await waitFor(() => expect(resources).toHaveBeenCalledTimes(initial + 3));
  page.unmount();
  client.clear();
});
