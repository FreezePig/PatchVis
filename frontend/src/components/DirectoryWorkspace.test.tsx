import { StrictMode } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, expect, it, vi } from 'vitest';
import { api, createApi } from '../api/client';
import { LOCAL_SERVER, ServiceContext } from '../api/service-context';
import type { CoordinateCanvasProps } from './CoordinateCanvas';
import { CoordinateWorkbench } from './CoordinateWorkbench';
import App from '../App';

vi.mock('./CoordinateCanvas', () => ({ CoordinateCanvas: (props: CoordinateCanvasProps) =>
  <>{props.heading}{props.children}<output data-testid="url">{props.url}</output></> }));

const workspace = { workspace_id: 'w', state: 'ready', directory_source_id: 'source', name: '项目', directory: '/data' };
const roots = [{ name: '项目', path: '/data' }];
const slide = (name: string) => ({ kind: 'slide', source_id: 'source', slide_id: name, content_version: 'v', relative_locator: name, metadata: {} });
const collection = (id: string) => ({ collection_id: id, name: id, slide_ref: slide(id), attrs: {}, warning_count: 0 });
const button = (name: string | RegExp) => screen.getByRole('button', { name });
const click = (name: string | RegExp) => fireEvent.click(button(name));
const post = (route: string) => requests.filter(r => r.path.endsWith(route) && r.body).map(r => r.body);
const requests: { path: string; body: unknown }[] = [];
beforeEach(() => { localStorage.clear(); requests.length = 0; });

function mount({ remote = false, direct = true, existing = false, manifest = false, forbidden = false, duplicateNames = false } = {}) {
  const server = remote ? { server_id: 'remote', kind: 'remote' as const, service_id: 'owner', name: 'server211' } : LOCAL_SERVER;
  const bound = remote ? createApi('/api/v1/servers/remote/proxy') : api;
  const choose = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const workspaces = existing ? [workspace] : [];
  if (duplicateNames) workspaces.push({ ...workspace, workspace_id: 'other', directory: '/second' },
    { ...workspace, workspace_id: 'unique', name: '其他', directory: '/another' });
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit) => {
    const url = new URL(input, 'http://test'), path = url.pathname, folder = url.searchParams.get('path');
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ path, body });
    const json = (value: unknown) => Response.json(value);
    if (path.endsWith('/service')) return json({ service_id: 'owner', capabilities: { coordinate_collections: true, direct_open: direct, native_picker: true } });
    if (path.endsWith('/workspaces')) return json({ items: workspaces });
    if (path.endsWith('/filesystem/pick')) return json(null);
    if (path.endsWith('/filesystem/directories') || path.endsWith('/filesystem/inputs')) {
      if (forbidden && folder) return Response.json({ detail: '目录不在允许范围内' }, { status: 403 });
      const nested = folder === '/data/sub';
      return json({ roots, path: folder, parent: nested ? '/data' : null,
        directories: nested ? [] : [{ name: 'sub', path: '/data/sub' }],
        files: !folder ? [] : nested ? [{ name: 'B.h5', path: '/data/sub/B.h5', kind: 'h5' }] :
          [{ name: 'B.tif', path: '/data/B.tif', kind: 'slide' }, { name: 'A.h5', path: '/data/A.h5', kind: 'h5' }] });
    }
    if (path.endsWith('/workspaces/open') || path.endsWith('/workspaces/from-directory')) {
      if (!workspaces.length) workspaces.push(workspace);
      return json({ workspace, wsi: body.wsi?.slice(6) ?? null, h5: body.h5?.map((p: string) => p.slice(6)) ?? [] });
    }
    if (path.endsWith('/coordinate-files')) return json({ path: '', parent: null, directories: [], files: [
      { name: 'B.tif', path: 'B.tif', kind: 'slide' },
      ...(manifest ? [{ name: 'patchvis.json', path: 'patchvis.json', kind: 'manifest' }] : []),
    ] });
    if (path.endsWith('/discovery')) return json({ state: 'completed', registered: 2 });
    if (path.endsWith('/resources')) return json(body ? slide(body.relative_locator) : { items: [slide('A.tif'), slide('B.tif')] });
    if (path.endsWith('/metadata')) return json(slide(path.includes('/B.tif/') ? 'B.tif' : 'A.tif'));
    if (path.endsWith('/coordinate-collections')) return json({ items: [collection('之前'), collection('已选')] });
    if (path.endsWith('/coordinate-collections/open') || path.endsWith('/discover')) {
      return json({ state: 'completed', operation_id: 'job', result: { collections: [collection('已选')] } });
    }
    if (path.endsWith('/rows')) return json({ items: [], total: 0 });
    if (path.endsWith('/close-session')) return json({ closed: true });
    return json(collection(decodeURIComponent(path.split('/').at(-1)!)));
  }));
  render(<StrictMode><ServiceContext.Provider value={{ api: bound, server }}><QueryClientProvider client={client}>
    <CoordinateWorkbench server={server} chooseService={choose} />
  </QueryClientProvider></ServiceContext.Provider></StrictMode>);
  return choose;
}
async function browse(intent: '打开文件' | '打开工作区') {
  await waitFor(() => expect(button(intent)).toBeEnabled());
  click(intent);
  const dialog = within(screen.getByRole('dialog', { name: intent }));
  expect(dialog.queryByLabelText('工作区名称')).toBeNull();
  fireEvent.click(await dialog.findByTestId('directory-root'));
  return dialog;
}

it('offers two distinct entries before a workspace exists, leaves no records on cancel and keeps native picking local', async () => {
  const choose = mount();
  await waitFor(() => expect(button('打开文件')).toBeEnabled());
  expect(button('打开工作区')).toBeEnabled();
  click('打开文件');
  expect(screen.getByText(/同一文件夹/)).toBeVisible();
  click('从本机选择文件');
  await waitFor(() => expect(button('取消')).toBeEnabled());
  expect(post('/filesystem/pick')).toEqual([{ kind: 'files' }]);
  click('取消');
  const dialog = await browse('打开工作区');
  expect(await dialog.findByTestId('use-directory')).toBeEnabled();
  fireEvent.click(dialog.getByRole('button', { name: '切换来源' }));
  expect(choose).toHaveBeenCalledOnce();
  expect(post('/workspaces/open')).toEqual([]);
  expect(post('/from-directory')).toEqual([]);
});

it('opens exactly the selected WSI even if the workspace already shows another slide and a manifest exists', async () => {
  mount({ existing: true, manifest: true });
  await screen.findByRole('heading', { name: '之前' });
  click('切片模式');
  await screen.findByRole('heading', { name: 'A.tif' });
  const dialog = await browse('打开文件');
  fireEvent.click(await dialog.findByRole('radio', { name: /B.tif/ }));
  click('打开 WSI');
  await screen.findByRole('heading', { name: 'B.tif' });
  expect(screen.getByTestId('url')).toHaveTextContent('/slides/B.tif/');
  expect(post('/workspaces/open')).toEqual([{ wsi: '/data/B.tif', h5: [] }]);
  expect(post('/resources')).toEqual([{ kind: 'slide', relative_locator: 'B.tif' }]);
  expect(requests.some(r => r.path.endsWith('/coordinate-files') || r.path.endsWith('/discover'))).toBe(false);
});

it('preserves H5 selections across folders and submits relative paths only to the chosen remote workspace', async () => {
  mount({ remote: true, existing: true, manifest: true });
  await screen.findByRole('heading', { name: '之前' });
  const dialog = await browse('打开文件');
  expect(dialog.queryByText(/从本机选择/)).toBeNull();
  expect(dialog.getByText(/server211/)).toBeVisible();
  fireEvent.click(await dialog.findByRole('radio', { name: /B.tif/ }));
  fireEvent.click(dialog.getByRole('checkbox', { name: /A.h5/ }));
  click(/文件夹.*sub/);
  fireEvent.click(await dialog.findByRole('checkbox', { name: /B.h5/ }));
  fireEvent.change(dialog.getByLabelText('异常坐标处理'), { target: { value: 'keep' } });
  click('打开坐标集（2）');
  await screen.findByRole('heading', { name: '已选' });
  expect(post('/workspaces/open')).toEqual([{ wsi: '/data/B.tif', h5: ['/data/A.h5', '/data/sub/B.h5'] }]);
  expect(post('/coordinate-collections/open')).toEqual([{ wsi: 'B.tif', h5: ['A.h5', 'sub/B.h5'], anomaly_policy: 'keep' }]);
  expect(post('/discover')).toEqual([]);
  expect(requests.every(r => r.path.startsWith('/api/v1/servers/remote/proxy/'))).toBe(true);
});

it.each([false, true])('opens the same directory without prompting for files and processes a manifest only if present (%s)', async manifest => {
  mount({ existing: true, manifest });
  await screen.findByRole('heading', { name: '之前' });
  const dialog = await browse('打开工作区');
  fireEvent.click(await dialog.findByTestId('use-directory'));
  await screen.findByRole('heading', { name: manifest ? '已选' : 'A.tif' });
  expect(post('/workspaces/open')).toEqual([{ directory: '/data' }]);
  expect(post('/discover')).toEqual(manifest ? [{ anomaly_policy: 'skip' }] : []);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByRole('option', { name: '新建工作区' })).toBeNull();
});

it('does not allow selection of an inaccessible directory and explains how to proceed', async () => {
  mount({ forbidden: true, remote: true });
  const dialog = await browse('打开工作区');
  expect(await dialog.findByRole('alert')).toHaveTextContent('目录不在允许范围内');
  expect(dialog.getByText(/联系.*管理员/)).toBeVisible();
  expect(dialog.queryByTestId('use-directory')).toBeNull();
  expect(post('/workspaces/open')).toEqual([]);
});

it.each([false, true])('uses only legacy routes and reuses the current workspace on an older server (%s)', async existing => {
  mount({ existing, remote: true, direct: false, manifest: true });
  if (existing) await screen.findByRole('heading', { name: '之前' });
  await waitFor(() => expect(button('打开文件')).toBeEnabled());
  click('打开文件');
  if (!existing) {
    fireEvent.click(await screen.findByTestId('directory-root'));
    fireEvent.click(await screen.findByRole('button', { name: '在此目录选文件' }));
  }
  fireEvent.click(await screen.findByRole('radio', { name: /B.tif/ }));
  click('打开 WSI');
  await screen.findByRole('heading', { name: 'B.tif' });
  expect(post('/from-directory')).toEqual(existing ? [] : [{ name: 'data', directory: '/data' }]);
  expect(post('/discover')).toEqual([]);
  expect(requests.some(r => /\/filesystem\/(inputs|pick)|\/workspaces\/open/.test(r.path))).toBe(false);
});

it('distinguishes duplicate workspace names and switches without opening a directory or running a batch', async () => {
  mount({ existing: true, duplicateNames: true });
  const picker = await screen.findByTestId('workspace-select');
  expect(within(picker).getAllByRole('option').map(option => option.textContent)).toEqual(['项目 · /data', '项目 · /second', '其他']);
  fireEvent.change(picker, { target: { value: 'other' } });
  await screen.findByText('/second');
  expect(post('/workspaces/open')).toEqual([]);
  expect(post('/discover')).toEqual([]);
});

it('waits for the remembered remote profile before verifying its identity after a reload', async () => {
  localStorage.setItem('patchvis.active-service', 'remote');
  let resolve!: (result: Response) => void;
  const profiles = new Promise<Response>(done => { resolve = done; });
  const fetch = vi.fn(async (path: string) => {
    if (path.endsWith('/servers')) return profiles;
    if (path.endsWith('/service')) return Response.json({ service_id: 'owner', capabilities: { coordinate_collections: true } });
    return Response.json({ items: [] });
  });
  vi.stubGlobal('fetch', fetch);
  render(<QueryClientProvider client={new QueryClient()}><App /></QueryClientProvider>);
  expect(fetch.mock.calls.map(([path]) => path)).toEqual(['/api/v1/servers']);
  resolve(Response.json({ items: [{ server_id: 'remote', service_id: 'owner', kind: 'remote', name: 'server211' }] }));
  await waitFor(() => expect(button('打开文件')).toBeEnabled());
  expect(screen.getByTestId('service-button')).toHaveTextContent('server211');
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([
    '/api/v1/servers', '/api/v1/servers/remote/proxy/service', '/api/v1/servers/remote/proxy/workspaces',
  ]);
});
