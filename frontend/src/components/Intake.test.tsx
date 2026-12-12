import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { DirectoryScan, ServiceInfo } from '../api/types';
import { resetWorkbench } from '../test/fixtures';
import { Intake } from './Intake';

beforeEach(() => { vi.restoreAllMocks(); resetWorkbench(); });
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } }), close = vi.fn();
  render(<QueryClientProvider client={client}><Intake close={close} importedWorkspace={vi.fn()} showJobs={vi.fn()} /></QueryClientProvider>);
  return { client, close };
}
function service(supported: boolean): ServiceInfo {
  return { status: 'ok', service_id: 'local', name: 'PatchVis', capabilities: { directory_browser: true, directory_workspaces: true, patch_workspaces: supported, slide_extensions: ['.svs'] } };
}
it('starts from Slide and coordinates and publishes an explicit directory reread', async () => {
  vi.spyOn(api, 'serviceInfo').mockResolvedValue(service(true));
  const scan: DirectoryScan = { job_id: 'scan-1', state: 'queued', processed: 0, registered: 0, failed: 0, total: null, errors: [], input_format: 'patchvis-workspace/1.0' };
  const rescan = vi.spyOn(api, 'startDiscovery').mockResolvedValue(scan);
  const { client, close } = mount();
  expect(screen.getByRole('tab', { name: 'Slide ＋ 坐标' })).toHaveAttribute('aria-selected', 'true');
  fireEvent.click(screen.getByRole('button', { name: '重新读取工作目录' }));
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(rescan).toHaveBeenCalledWith('w-1');
  expect(client.getQueryData(['directory-discovery', 'w-1'])).toEqual(scan);
});
it('does not silently use legacy slide scanning when the chosen service lacks patch workspace support', async () => {
  vi.spyOn(api, 'serviceInfo').mockResolvedValue(service(false));
  const rescan = vi.spyOn(api, 'startDiscovery');
  const { close } = mount();
  fireEvent.click(screen.getByRole('button', { name: '重新读取工作目录' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('请先升级该服务');
  expect(rescan).not.toHaveBeenCalled(); expect(close).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '上传独立 patch 图片' }));
  expect(screen.getByRole('tab', { name: '上传文件' })).toHaveAttribute('aria-selected', 'true');
});
