import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { api, createApi } from '../api/client';
import { LOCAL_SERVER, ServiceContext } from '../api/service-context';
import type { ApiClient } from '../api/client';
import type { DirectoryWorkspace, ServerProfile } from '../api/types';
import { NewDirectoryWorkspace } from './DirectoryWorkspace';

const localPath = 'C:/slides';
function result(directory: string): DirectoryWorkspace {
  return { workspace: { workspace_id: 'created', name: '检查目录', owner_service_id: 'owner', state: 'ready', directory, directory_source_id: 'workspace-directory' },
    source: { source_id: 'workspace-directory', name: 'slides', kind: 'filesystem', connected: true },
    discovery: { job_id: 'scan-1', state: 'queued', total: null, processed: 0, registered: 0, failed: 0, errors: [] } };
}
function mount(clientApi: ApiClient = api, server: ServerProfile = LOCAL_SERVER) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  function Wrapper({ children }: { children: ReactNode }) { return <QueryClientProvider client={client}><ServiceContext.Provider value={{ api: clientApi, server }}>{children}</ServiceContext.Provider></QueryClientProvider>; }
  const created = vi.fn().mockResolvedValue(undefined);
  render(<NewDirectoryWorkspace close={vi.fn()} created={created} />, { wrapper: Wrapper });
  return created;
}
beforeEach(() => { vi.restoreAllMocks(); });

it('requires a verified directory as well as a name before creating a workspace', async () => {
  vi.spyOn(api, 'directories').mockImplementation(async path => ({ path: path ?? null, parent: null, roots: [{ name: 'slides', path: localPath }], directories: [] }));
  const create = vi.spyOn(api, 'createDirectoryWorkspace').mockResolvedValue(result(localPath));
  const created = mount();
  fireEvent.change(screen.getByLabelText('工作区名称'), { target: { value: '检查目录' } });
  expect(screen.getByRole('button', { name: '创建工作区' })).toBeDisabled();
  fireEvent.submit(screen.getByLabelText('工作区名称').closest('form')!);
  await screen.findByRole('alert');
  expect(create).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByTestId('directory-root'));
  fireEvent.click(await screen.findByTestId('use-directory'));
  expect(screen.getByLabelText('工作目录')).toHaveValue(localPath);
  fireEvent.click(screen.getByRole('button', { name: '创建工作区' }));
  await waitFor(() => expect(create).toHaveBeenCalledWith('检查目录', localPath));
  await waitFor(() => expect(created).toHaveBeenCalledWith(result(localPath)));
});

it('browses and creates on the chosen remote service without reading local directories', async () => {
  const remote = createApi('/api/v1/servers/remote/proxy'), remotePath = '/data/slides';
  const localRead = vi.spyOn(api, 'directories');
  const read = vi.spyOn(remote, 'directories').mockImplementation(async path => ({ path: path ?? null, parent: null, roots: [{ name: 'slides', path: remotePath }], directories: [] }));
  const create = vi.spyOn(remote, 'createDirectoryWorkspace').mockResolvedValue(result(remotePath));
  mount(remote, { server_id: 'remote', name: 'server211', kind: 'remote', endpoint: 'http://127.0.0.1:18011' });
  expect(screen.getByRole('region', { name: 'server211目录浏览' })).toBeInTheDocument();
  fireEvent.click(await screen.findByTestId('directory-root'));
  fireEvent.click(await screen.findByTestId('use-directory'));
  fireEvent.change(screen.getByLabelText('工作区名称'), { target: { value: '检查目录' } });
  fireEvent.click(screen.getByRole('button', { name: '创建工作区' }));
  await waitFor(() => expect(create).toHaveBeenCalledWith('检查目录', remotePath));
  expect(read).toHaveBeenCalledWith(remotePath, expect.any(AbortSignal));
  expect(localRead).not.toHaveBeenCalled();
});

it('does not allow selection of an inaccessible directory', async () => {
  vi.spyOn(api, 'directories').mockImplementation(async path => {
    if (path) throw new Error('目录不在允许范围内');
    return { path: null, parent: null, roots: [{ name: 'slides', path: localPath }], directories: [] };
  });
  const create = vi.spyOn(api, 'createDirectoryWorkspace');
  mount();
  fireEvent.click(await screen.findByTestId('directory-root'));
  expect(await screen.findByRole('alert')).toHaveTextContent('目录不在允许范围内');
  expect(screen.queryByTestId('use-directory')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '创建工作区' })).toBeDisabled();
  expect(create).not.toHaveBeenCalled();
});
