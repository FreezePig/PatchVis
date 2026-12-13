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
const defaultRoots = [{ name: '项目', path: '/data' }];
const slide = (name: string) => ({ kind: 'slide', source_id: 'source', slide_id: name, content_version: 'v2', relative_locator: name, metadata: {} });
const collection = (id: string) => ({ collection_id: id, name: id, slide_ref: slide(id === '之前' ? 'A.tif' : 'B.tif'), attrs: {}, warning_count: 0, extension_reasons: [] });
const button = (name: string | RegExp) => screen.getByRole('button', { name });
const click = (name: string | RegExp) => fireEvent.click(button(name));
const post = (route: string) => requests.filter(r => r.path.endsWith(route) && r.body).map(r => r.body);
const requests: { path: string; body: unknown }[] = [];
beforeEach(() => { localStorage.clear(); requests.length = 0; });

interface Fixtures {
  remote?: boolean; direct?: boolean; existing?: boolean; manifest?: boolean; forbidden?: boolean; duplicateNames?: boolean;
  native?: boolean; proxied?: boolean; roots?: typeof defaultRoots;
  pick?: () => Response | Promise<Response>;
  register?: () => Promise<Response>;
  blockedChild?: boolean;
  h5Poll?: Promise<Response>;
  failFirstBatch?: boolean;
  getResources?: () => Response | Promise<Response>;
  directorySlides?: string[];
  registered?: string[];
  discovery?: () => Response | Promise<Response>;
}

function mount({ remote = false, direct = true, existing = false, manifest = false, forbidden = false, duplicateNames = false,
  native = remote, proxied = remote, roots = defaultRoots, pick, register, blockedChild,
  h5Poll, failFirstBatch, getResources, directorySlides = ['B.tif'], registered = ['A.tif', 'B.tif'], discovery }: Fixtures = {}) {
  const server = remote ? { server_id: 'remote', kind: 'remote' as const, service_id: 'owner', name: 'server211' } : LOCAL_SERVER;
  const bound = proxied ? createApi('/api/v1/servers/remote/proxy') : api;
  const choose = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const workspaces = existing ? [workspace] : [];
  const collections = new Set(['之前', '已选']);
  if (duplicateNames) workspaces.push({ ...workspace, workspace_id: 'other', directory: '/second' },
    { ...workspace, workspace_id: 'unique', name: '其他', directory: '/another' });
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit) => {
    const url = new URL(input, 'http://test'), path = url.pathname, folder = url.searchParams.get('path');
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ path, body });
    const json = (value: unknown) => Response.json(value);
    if (path.endsWith('/service')) return json({ service_id: 'owner', capabilities: { coordinate_collections: true, coordinate_collection_delete: true, direct_open: direct, native_picker: native } });
    if (path.endsWith('/workspaces')) return json({ items: workspaces });
    if (path.endsWith('/filesystem/pick')) return pick?.() ?? json(null);
    if (path.endsWith('/filesystem/directories') || path.endsWith('/filesystem/inputs')) {
      if (forbidden && folder) return Response.json({ detail: '目录不在允许范围内' }, { status: 403 });
      const nested = folder === '/data/sub';
      if (nested && blockedChild) return Response.json({ error: { code: 'directory_limit', message: 'too many' } }, { status: 422 });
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
      ...directorySlides.map(name => ({ name, path: name, kind: 'slide' })),
      ...(manifest ? [{ name: 'patchvis.json', path: 'patchvis.json', kind: 'manifest' }] : []),
    ] });
    if (path.endsWith('/discovery')) return discovery?.() ?? json({ state: 'completed', registered: directorySlides.length });
    if (path.endsWith('/resources') && body && register) return register();
    if (path.endsWith('/resources') && !body && getResources) return getResources();
    if (path.endsWith('/resources')) return json(body ? slide(body.relative_locator) : { items: registered.map(slide) });
    if (path.endsWith('/metadata')) return json(slide(path.includes('/B.tif/') ? 'B.tif' : 'A.tif'));
    if (init.method === 'DELETE') return json({ deleted: collections.delete(decodeURIComponent(path.split('/').at(-1)!)) });
    if (path.endsWith('/coordinate-collections')) return json({ items: [...collections].map(collection) });
    if (failFirstBatch && path.endsWith('/discover') && post('/discover').length === 1) {
      return json({ operation_id: 'failed', state: 'failed', error: '批量读取失败' });
    }
    if (h5Poll && (path.endsWith('/coordinate-collections/open') || path.endsWith('/discover'))) return json({ operation_id: 'job', state: 'queued', processed: 0, total: 1 });
    if (h5Poll && path.endsWith('/coordinate-operations/job')) return h5Poll.then(response => response.clone());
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
  expect(dialog.queryByRole('textbox')).toBeNull();
  expect(dialog.queryByText(/输入目录路径|跳转/)).toBeNull();
  return dialog;
}

const advanced = '跨目录选择与 H5 高级选项';

it.each([false, true])('picks files or a directory on the first click and leaves the current view intact on cancel (existing=%s)', async existing => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const choose = mount({ existing, native: true, pick: () => pending.then(result => result.clone()) });
  if (existing) await screen.findByRole('heading', { name: '之前' });
  await waitFor(() => expect(button('打开文件')).toBeEnabled());
  const source = screen.getByTestId('service-button');
  expect(post('/filesystem/pick')).toEqual([]);
  click('打开文件');
  expect(post('/filesystem/pick')).toEqual([{ kind: 'files' }]);
  expect(screen.queryByRole('dialog')).toBeNull();
  for (const item of [button('打开文件'), button('打开工作区'), button(advanced), source]) {
    expect(item).toBeDisabled();
    fireEvent.click(item);
  }
  if (existing) expect(screen.getByTestId('workspace-select')).toBeDisabled();
  expect(choose).not.toHaveBeenCalled();
  finish(Response.json(null));
  await waitFor(() => expect(button('打开工作区')).toBeEnabled());
  click('打开工作区');
  await waitFor(() => expect(source).toBeEnabled());
  expect(post('/filesystem/pick')).toEqual([{ kind: 'files' }, { kind: 'directory' }]);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getByRole('heading', { name: existing ? '之前' : '浏览切片与坐标' })).toBeVisible();
  expect(requests.filter(r => r.body && !r.path.endsWith('/filesystem/pick'))).toEqual([]);
  expect(requests.some(r => /filesystem\/(inputs|directories)|coordinate-files/.test(r.path))).toBe(false);
  expect(localStorage.getItem('patchvis.coordinate-workspace.local')).toBeNull();
});

it.each(['cancel', 'failure', 'success'])('blocks H5 export throughout native selection and slide registration (%s)', async outcome => {
  let select!: (response: Response) => void, register!: (response: Response) => void;
  const picking = new Promise<Response>(resolve => { select = resolve; });
  const registering = new Promise<Response>(resolve => { register = resolve; });
  mount({ existing: true, native: true, pick: () => picking, register: () => registering });
  const save = within(await screen.findByRole('group', { name: '管理坐标集合 之前' })).getByRole('button', { name: '保存 H5' });
  await waitFor(() => expect(button('点选')).toBeEnabled());
  expect(save).toBeEnabled();
  const locked = () => {
    fireEvent.click(save);
    expect(screen.queryByRole('dialog', { name: '导出 H5' })).toBeNull();
    expect(save.closest('main')).toHaveAttribute('inert');
    expect(save).toBeDisabled();
  };
  click('打开文件');
  locked();
  if (outcome === 'cancel') {
    select(Response.json(null));
  } else {
    select(Response.json({ workspace, wsi: 'B.tif', h5: [] }));
    await waitFor(() => expect(post('/resources')).toHaveLength(1));
    locked();
    if (outcome === 'success') {
      register(Response.json(slide('B.tif')));
      await screen.findByRole('heading', { name: 'B.tif' });
      expect(save).not.toBeInTheDocument();
    } else {
      register(Response.json({ detail: '无法登记切片' }, { status: 409 }));
      const fallback = within(await screen.findByRole('dialog', { name: '打开文件' }));
      expect(fallback.getByRole('button', { name: '从本机选择文件' })).toBeEnabled();
      expect(await fallback.findByRole('radio', { name: /B.tif/ })).toBeEnabled();
      fireEvent.click(fallback.getByRole('button', { name: '取消' }));
    }
  }
  await waitFor(() => expect(button('打开文件')).toBeEnabled());
  expect(screen.getByRole('main')).not.toHaveAttribute('inert');
  if (outcome !== 'success') {
    fireEvent.click(save);
    expect(await screen.findByRole('dialog', { name: '导出 H5' })).toBeVisible();
  }
});

it('submits a native WSI and multiple H5 files once without reading the manifest and supports a custom policy', async () => {
  mount({ native: true, manifest: true, pick: () => Response.json({ workspace, wsi: 'B.tif', h5: ['A.h5', 'B.h5'] }) });
  await waitFor(() => expect(button('打开文件')).toBeEnabled());
  click('打开文件');
  await screen.findByRole('heading', { name: '已选' });
  expect(requests.some(r => r.path.endsWith('/coordinate-files') || r.path.endsWith('/discover'))).toBe(false);
  click(advanced);
  expect(post('/filesystem/pick')).toHaveLength(1);
  fireEvent.click(screen.getByText('H5 高级选项'));
  fireEvent.change(screen.getByLabelText('异常坐标处理'), { target: { value: 'keep' } });
  click('从本机选择文件');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(post('/coordinate-collections/open')).toEqual(['skip', 'keep'].map(anomaly_policy => ({
    wsi: 'B.tif', h5: ['A.h5', 'B.h5'], anomaly_policy,
  })));
  expect(post('/workspaces/open')).toEqual([]);
});

it('keeps an in-app browser and a native retry after an OS picker fails', async () => {
  let failed = true;
  mount({ native: true, manifest: true, pick: () => failed
    ? Response.json({ error: { code: 'picker_unavailable', message: 'failed' } }, { status: 503 })
    : Response.json({ workspace, wsi: null, h5: [] }) });
  await waitFor(() => expect(button('打开工作区')).toBeEnabled());
  click('打开工作区');
  const dialog = within(await screen.findByRole('dialog', { name: '打开工作区' }));
  expect(dialog.getByRole('alert')).toHaveTextContent(/无法使用系统窗口/);
  expect(await dialog.findByTestId('use-directory')).toBeEnabled();
  expect(dialog.queryByRole('textbox')).toBeNull();
  failed = false;
  click('从本机选择文件夹');
  await screen.findByRole('heading', { name: '已选' });
  expect(post('/filesystem/pick')).toEqual([{ kind: 'directory' }, { kind: 'directory' }]);
  expect(post('/discover')).toEqual([{ anomaly_policy: 'skip' }]);
  expect(post('/workspaces/open')).toEqual([]);
});

it('opens files graphically on a proxied client even if both the source and advertised picker look local', async () => {
  const choose = mount({ native: true, proxied: true });
  const dialog = await browse('打开文件');
  expect(await dialog.findByRole('radio', { name: /B.tif/ })).toBeVisible();
  expect(dialog.queryByText(/从本机选择/)).toBeNull();
  expect(screen.queryByRole('button', { name: advanced })).toBeNull();
  expect(dialog.queryByRole('button', { name: /打开目录|打开此目录/ })).toBeNull();
  fireEvent.click(dialog.getByRole('button', { name: '切换来源' }));
  expect(choose).toHaveBeenCalledOnce();
  expect(requests.every(r => r.path.includes('/proxy/') && !r.body)).toBe(true);
});

it('shows the only allowed root immediately, lets users browse without committing and opens a child directly', async () => {
  mount();
  const dialog = await browse('打开工作区');
  const sub = await dialog.findByRole('button', { name: /文件夹.*sub/ });
  expect(dialog.queryByRole('radio')).toBeNull();
  expect(dialog.queryByRole('checkbox')).toBeNull();
  fireEvent.click(sub);
  await dialog.findByText(/没有子目录/);
  expect(dialog.getByText(/\/data\/sub/)).toBeVisible();
  click('上级目录');
  await dialog.findByRole('button', { name: /文件夹.*sub/ });
  click('数据目录');
  await waitFor(() => expect(dialog.getByTestId('directory-root')).toBeEnabled());
  fireEvent.click(dialog.getByTestId('directory-root'));
  const open = await dialog.findByRole('button', { name: '打开目录 sub' });
  expect(post('/workspaces/open')).toEqual([]);
  fireEvent.click(open);
  await screen.findByRole('heading', { name: 'B.tif' });
  expect(post('/workspaces/open')).toEqual([{ directory: '/data/sub' }]);
});

it('distinguishes allowed roots with identical names by path and opens only the requested root', async () => {
  const roots = ['/A/data', '/B/data'].map(path => ({ name: 'data', path }));
  mount({ roots, remote: true });
  const dialog = await browse('打开工作区');
  expect(await dialog.findAllByTestId('directory-root')).toHaveLength(2);
  expect(dialog.queryByTestId('use-directory')).toBeNull();
  for (const { path } of roots) expect(dialog.getByRole('button', { name: `打开目录 ${path}` })).toBeVisible();
  click('打开目录 /B/data');
  await screen.findByRole('heading', { name: 'B.tif' });
  expect(post('/workspaces/open')).toEqual([{ directory: '/B/data' }]);
});

it('recovers from an unreadable child using its known parent and keeps the selected file', async () => {
  mount({ blockedChild: true, remote: true });
  const dialog = await browse('打开文件');
  fireEvent.click(await dialog.findByRole('radio', { name: /B.tif/ }));
  click(/文件夹.*sub/);
  expect(await dialog.findByRole('alert')).not.toHaveTextContent(/输入|跳转/);
  expect(dialog.getByText(/\/data\/sub/)).toBeVisible();
  click('上级目录');
  expect(await dialog.findByRole('radio', { name: /B.tif/ })).toBeChecked();
  click('取消');
  expect(post('/workspaces/open')).toEqual([]);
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

  click('图块模式');
  expect(button(/^之前/)).toHaveAttribute('aria-pressed', 'false');
  expect(screen.getByTestId('url')).not.toHaveTextContent('/slides/A.tif/');
  expect(screen.queryByRole('button', { name: /删除所选/ })).toBeNull();
  click('切片模式');
  expect(screen.getByTestId('url')).toHaveTextContent('/slides/B.tif/');
  click('图块模式');
  click(/^已选/);
  await screen.findByRole('heading', { name: '已选' });
  expect(screen.getByTestId('url')).toHaveTextContent('/slides/B.tif/');
  fireEvent.click(within(screen.getByRole('group', { name: '管理坐标集合 已选' })).getByRole('button', { name: '删除集合' }));
  click('确认删除集合');
  await screen.findByText('已删除坐标集合「已选」。');
  expect(button(/^之前/)).toHaveAttribute('aria-pressed', 'false');
  await waitFor(() => expect(button(/^之前/)).toBeEnabled());
  click(/^之前/);
  await screen.findByRole('heading', { name: '之前' });
  expect(screen.getByTestId('url')).toHaveTextContent('/slides/A.tif/');
});

it('never falls back to an unrelated draft while H5 loading is pending or after it fails', async () => {
  let finish!: (response: Response) => void;
  const h5Poll = new Promise<Response>(resolve => { finish = resolve; });
  mount({ existing: true, h5Poll });
  await screen.findByRole('heading', { name: '之前' });
  const dialog = await browse('打开文件');
  fireEvent.click(await dialog.findByRole('radio', { name: /B.tif/ }));
  fireEvent.click(dialog.getByRole('checkbox', { name: /A.h5/ }));
  click('打开坐标集（1）');
  await screen.findByRole('progressbar');
  expect(button(/^之前/)).toBeDisabled();
  expect(button(/^之前/)).toHaveAttribute('aria-pressed', 'false');
  expect(screen.queryByRole('button', { name: /删除所选/ })).toBeNull();
  finish(Response.json({ state: 'failed', operation_id: 'job', error: 'H5 打开失败' }));
  await screen.findByText('H5 打开失败');
  expect(button(/^之前/)).toHaveAttribute('aria-pressed', 'false');
  expect(screen.queryByRole('button', { name: /删除所选/ })).toBeNull();
  click('切片模式');
  await screen.findByRole('heading', { name: 'B.tif' });
  click('图块模式');
  expect(screen.getByTestId('url')).not.toHaveTextContent('/slides/A.tif/');
});

it.each([true, false])('waits for the registered WSI version after a queued open, even if all H5 files fail (success=%s)', async success => {
  let finish!: (response: Response) => void, publish!: () => void;
  const h5Poll = new Promise<Response>(resolve => { finish = resolve; });
  const refreshed = new Promise<void>(resolve => { publish = resolve; });
  let completed = false;
  const older = { ...slide('B.tif'), content_version: 'v1' };
  const getResources = () => completed
    ? refreshed.then(() => Response.json({ items: [slide('A.tif'), slide('B.tif')] }))
    : Response.json({ items: success ? [slide('A.tif'), older] : [slide('A.tif')] });
  mount({ existing: true, h5Poll, getResources });
  await screen.findByRole('heading', { name: '之前' });
  const dialog = await browse('打开文件');
  fireEvent.click(await dialog.findByRole('radio', { name: /B.tif/ }));
  fireEvent.click(dialog.getByRole('checkbox', { name: /A.h5/ }));
  click('打开坐标集（1）');
  await screen.findByRole('progressbar');
  completed = true;
  const result = success ? { collections: [collection('已选')] } : {
    collections: [], errors: [{ path: 'A.h5', message: 'H5 结构错误' }],
  };
  finish(Response.json({ state: 'completed', operation_id: 'job', result }));
  if (success) await screen.findByRole('heading', { name: '已选' });
  else await screen.findByText(/H5 结构错误/);
  await waitFor(() => expect(button('切片模式')).toBeEnabled());
  click('切片模式');
  expect(screen.getByTestId('url')).not.toHaveTextContent('/versions/v1/');
  publish();
  await screen.findByRole('heading', { name: 'B.tif' });
  expect(screen.getByTestId('url')).toHaveTextContent('/slides/B.tif/versions/v2/');
  const reads = requests.filter(request => request.path.endsWith('/metadata'));
  expect(reads.length).toBeGreaterThan(0);
  expect(reads.every(request => request.path.includes('/slides/B.tif/versions/v2/'))).toBe(true);
});

it.each(['directory', 'reload', 'retry', 'all-errors', 'added-manifest'])('publishes the new nested WSI only after manifest processing (%s)', async scenario => {
  let finish!: (response: Response) => void, publish!: () => void;
  const h5Poll = new Promise<Response>(resolve => { finish = resolve; });
  const refreshed = new Promise<void>(resolve => { publish = resolve; });
  const nested = { ...slide('B.tif'), relative_locator: 'slides/B.tif' };
  const old = { ...nested, content_version: 'v1' };
  let completed = false;
  const getResources = vi.fn(() => completed
    ? refreshed.then(() => Response.json({ items: scenario === 'all-errors' ? [nested] : [slide('A.tif'), nested] }))
    : Response.json({ items: scenario === 'added-manifest' ? [slide('A.tif'), old] : [old] }));
  mount({ existing: true, manifest: scenario !== 'added-manifest', directorySlides: scenario === 'added-manifest' ? ['A.tif'] : [],
    h5Poll, getResources, failFirstBatch: scenario === 'retry' });
  await screen.findByRole('heading', { name: '之前' });
  if (scenario === 'directory' || scenario === 'all-errors') {
    const dialog = await browse('打开工作区');
    fireEvent.click(await dialog.findByTestId('use-directory'));
    expect(post('/workspaces/open')).toEqual([{ directory: '/data' }]);
  } else {
    if (scenario === 'added-manifest') {
      const dialog = await browse('打开工作区');
      fireEvent.click(await dialog.findByTestId('use-directory'));
      await screen.findByRole('heading', { name: 'A.tif' });
      click('图块模式');
      await screen.findByRole('heading', { name: '之前' });
      requests.length = 0;
    }
    const policy = screen.getByLabelText('批量导入时的 H5 越界坐标处理');
    fireEvent.change(policy, { target: { value: 'keep' } });
    click('重读批量清单');
    if (scenario === 'retry') {
      await screen.findByText('批量读取失败');
      fireEvent.change(policy, { target: { value: 'skip' } });
      click('重试');
    }
    expect(post('/workspaces/open')).toEqual([]);
    expect(post('/discover')).toEqual(Array(scenario === 'retry' ? 2 : 1).fill({ anomaly_policy: 'keep' }));
  }
  await screen.findByRole('progressbar');
  completed = true;
  const beforeRefresh = getResources.mock.calls.length;
  const result = scenario === 'all-errors'
    ? { collections: [], errors: [{ path: 'B.h5', message: 'H5 结构错误' }] }
    : { collections: [collection('已选'), collection('之前')] };
  finish(Response.json({ operation_id: 'job', state: 'completed', result }));
  if (scenario === 'all-errors') await screen.findByText(/H5 结构错误/);
  else await screen.findByRole('heading', { name: '已选' });
  await waitFor(() => expect(button('切片模式')).toBeEnabled());
  click('切片模式');
  expect(screen.getByTestId('url')).not.toHaveTextContent('/versions/v1/');
  publish();
  if (scenario === 'all-errors') {
    // The manifest errors only name H5 files. An unrelated historical WSI has no proven association.
    await waitFor(() => expect(getResources.mock.calls.length).toBeGreaterThan(beforeRefresh));
    await screen.findByText(/目录中没有直属 WSI/);
    expect(screen.getByTestId('url')).toBeEmptyDOMElement();
    expect(screen.queryByText('slides/B.tif')).toBeNull();
    return;
  }
  await waitFor(() => expect(screen.getByTestId('url')).toHaveTextContent('/slides/B.tif/versions/v2/'));
  const reads = requests.filter(request => request.path.endsWith('/metadata'));
  expect(reads.length).toBeGreaterThan(0);
  expect(reads.every(request => request.path.includes('/slides/B.tif/versions/v2/'))).toBe(true);
});

it('waits for the current scan after an empty manifest even when the cached and final counts match', async () => {
  let phase = 'previous';
  const reads: string[] = [];
  const directorySlides = ['A.tif', 'bad.tif'];
  const discovery = () => Response.json({
    job_id: phase === 'previous' ? 'old' : 'current', state: phase === 'running' ? 'running' : 'completed',
    registered: 1, failed: 1, errors: [{ relative_locator: 'bad.tif', message: '文件已损坏' }],
  });
  const getResources = () => {
    reads.push(phase);
    const current = { ...slide('A.tif'), content_version: phase === 'done' ? 'v2' : 'v1' };
    return Response.json({ items: [slide('moved.tif'), slide('sub/old.tif'), slide('bad.tif'), current] });
  };
  const h5Poll = Promise.resolve(Response.json({ state: 'completed', operation_id: 'job', result: { collections: [], errors: [] } }));
  mount({ existing: true, manifest: true, directorySlides, discovery, getResources, h5Poll });
  await screen.findByRole('heading', { name: '之前' });
  expect(reads).toContain('previous');
  const dialog = await browse('打开工作区');
  phase = 'running';
  fireEvent.click(await dialog.findByTestId('use-directory'));
  await screen.findByText('清单中没有匹配的坐标文件。');
  click('切片模式');
  await screen.findByText('识别直属目录 WSI…');
  expect(button('打开文件')).toBeEnabled();
  expect(reads).not.toContain('running');
  expect(screen.getByTestId('url')).toBeEmptyDOMElement();
  phase = 'done';
  await screen.findByRole('heading', { name: 'A.tif' }, { timeout: 3000 });
  expect(reads).toContain('done');
  expect(screen.getByTestId('url')).toHaveTextContent('/slides/A.tif/versions/v2/');
  expect(screen.queryByRole('button', { name: /moved.tif|sub\/old.tif|bad.tif/ })).toBeNull();
  expect(screen.getByRole('alert')).toHaveTextContent('bad.tif');
  expect(requests.filter(r => r.path.endsWith('/metadata')).every(r => r.path.includes('/A.tif/versions/v2/'))).toBe(true);
});

it('does not open historical WSI when an unmatched manifest has no direct files, including after scan retry', async () => {
  let offline = true;
  const discovery = () => offline ? Response.json({ detail: '读取扫描进度失败' }, { status: 503 })
    : Response.json({ state: 'completed', registered: 0, failed: 0, errors: [] });
  const h5Poll = Promise.resolve(Response.json({ state: 'completed', operation_id: 'job', result: {
    collections: [], errors: [{ path: 'orphan.h5', message: '没有匹配的 WSI' }],
  } }));
  mount({ manifest: true, directorySlides: [], registered: ['old.tif', 'sub/old.tif'], discovery, h5Poll });
  const dialog = await browse('打开工作区');
  fireEvent.click(await dialog.findByTestId('use-directory'));
  await screen.findByText(/没有匹配的 WSI/);
  click('切片模式');
  await screen.findByText(/读取扫描进度失败/);
  expect(screen.getByTestId('url')).toBeEmptyDOMElement();
  offline = false;
  click('重试');
  await screen.findByText(/目录中没有直属 WSI/);
  expect(screen.queryByRole('button', { name: /old.tif/ })).toBeNull();
  expect(requests.some(r => r.path.endsWith('/metadata'))).toBe(false);
});

it('uses the confirmed collection during a delayed scan and preserves a later manual slide choice', async () => {
  let finish!: (response: Response) => void;
  const discovery = new Promise<Response>(resolve => { finish = resolve; });
  const getResources = vi.fn(() => Response.json({ items: [slide('A.tif'), slide('B.tif')] }));
  mount({ manifest: true, directorySlides: ['A.tif'], discovery: () => discovery.then(response => response.clone()), getResources });
  const dialog = await browse('打开工作区');
  fireEvent.click(await dialog.findByTestId('use-directory'));
  await screen.findByRole('heading', { name: '已选' });
  click('切片模式');
  await screen.findByRole('heading', { name: 'B.tif' });
  click('A.tif');
  const beforeScan = getResources.mock.calls.length;
  finish(Response.json({ state: 'completed', job_id: 'scan', registered: 1, failed: 0, errors: [] }));
  await waitFor(() => expect(getResources.mock.calls.length).toBeGreaterThan(beforeScan));
  expect(screen.getByTestId('url')).toHaveTextContent('/slides/A.tif/versions/v2/');
  expect(await screen.findByRole('button', { name: 'A.tif' })).toHaveAttribute('aria-pressed', 'true');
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
  await screen.findByRole('heading', { name: manifest ? '已选' : 'B.tif' });
  expect(post('/workspaces/open')).toEqual([{ directory: '/data' }]);
  expect(post('/discover')).toEqual(manifest ? [{ anomaly_policy: 'skip' }] : []);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByRole('option', { name: '新建工作区' })).toBeNull();
});

it('refreshes direct children on reopen and leaves moved or nested historical resources out of the list', async () => {
  const directorySlides = ['A.tif'], registered = ['sub/previous.tif', 'A.tif'];
  mount({ directorySlides, registered });
  let dialog = await browse('打开工作区');
  fireEvent.click(await dialog.findByTestId('use-directory'));
  await screen.findByRole('heading', { name: 'A.tif' });
  expect(screen.queryByText('sub/previous.tif')).toBeNull();
  directorySlides[0] = 'B.tif';
  registered.push('B.tif');
  dialog = await browse('打开工作区');
  fireEvent.click(await dialog.findByTestId('use-directory'));
  await screen.findByRole('heading', { name: 'B.tif' });
  expect(screen.queryByText('A.tif')).toBeNull();
  expect(screen.queryByText('sub/previous.tif')).toBeNull();
});

it.each([
  ['completed', '1 个文件识别失败'],
  ['failed', '目录扫描失败'],
  ['interrupted', '目录扫描中断'],
])('reports scan problems alongside readable slides for %s', async (state, heading) => {
  const directorySlides = ['broken.tif', 'B.tif'];
  mount({ directorySlides, registered: directorySlides, discovery: () => Response.json({
    state, registered: 1, failed: 1, errors: [{ relative_locator: 'broken.tif', code: 'image_unreadable', message: '无法解码切片' }],
  }) });
  const dialog = await browse('打开工作区');
  fireEvent.click(await dialog.findByTestId('use-directory'));
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent(heading);
  expect(alert).toHaveTextContent('broken.tif');
  expect(alert).toHaveTextContent('无法解码切片');
  expect(screen.queryByRole('button', { name: 'broken.tif' })).toBeNull();
  await screen.findByRole('heading', { name: 'B.tif' });
});

it('retries the failed discovery request and explains an all-failed scan even on HTTP 200', async () => {
  let offline = true;
  const discovery = vi.fn(() => offline ? Response.json({ detail: '读取扫描进度失败' }, { status: 503 }) : Response.json({
    state: 'completed', registered: 0, failed: 1, errors: [{ relative_locator: 'broken.tif', message: '文件已损坏' }],
  }));
  mount({ directorySlides: ['broken.tif'], registered: [], discovery });
  const dialog = await browse('打开工作区');
  fireEvent.click(await dialog.findByTestId('use-directory'));
  await screen.findByText('读取扫描进度失败 (http_503) · 可重试');
  offline = false;
  const attempts = discovery.mock.calls.length;
  click('重试');
  await waitFor(() => expect(discovery.mock.calls.length).toBeGreaterThan(attempts));
  expect(await screen.findByRole('alert')).toHaveTextContent(/broken.tif.*文件已损坏/);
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
    const select = await screen.findByRole('button', { name: '在此目录选文件' });
    expect(post('/from-directory')).toEqual([]);
    expect(screen.queryByRole('button', { name: /打开目录/ })).toBeNull();
    fireEvent.click(select);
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
