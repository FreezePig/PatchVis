import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { LOCAL_SERVER, ServiceContext } from '../api/service-context';
import { CoordinateWorkbench } from './CoordinateWorkbench';
import type { CoordinateRow, CoordinateCollection } from '../api/coordinates';

import type { CoordinateCanvasProps } from './CoordinateCanvas';

const canvas = vi.hoisted(() => ({ props: null as unknown as CoordinateCanvasProps }));
vi.mock('./CoordinateCanvas', () => ({ CoordinateCanvas: (props: CoordinateCanvasProps) => {
  canvas.props = props;
  return <>{props.heading}{props.children}<div data-testid="mock-coordinate-canvas" className="coordinate-viewer" tabIndex={0} /></>;
} }));

const editTab = () => screen.getByRole('tab', { name: '编辑栏' });
const detailTab = () => screen.getByRole('tab', { name: 'Patch 详情' });
const collectionActions = (name: string) => within(screen.getByRole('group', { name: `管理坐标集合 ${name}` }));
const pick = (id: string, toggle = false) => act(() => canvas.props.onPick(id, { toggle, range: false }));
const ready = async () => waitFor(() => expect(screen.getByRole('button', { name: '点选' })).toBeEnabled());
const originalRows: CoordinateRow[] = [
  { patch_id: '2', x: 0, y: 0, source_row: 0, grid_indices: [0, 0], tissue_fraction: .2, parent_rows: {}, warning: null },
  { patch_id: '10', x: 448, y: 0, source_row: 1, grid_indices: [1, 0], tissue_fraction: .7, parent_rows: {}, warning: null },
  { patch_id: '9007199254740997', x: 896, y: 0, source_row: 2, grid_indices: [2, 0], tissue_fraction: .9, parent_rows: {}, warning: null },
];
let rows: CoordinateRow[], undoRows: CoordinateRow[] | null, sourceH5: string | null, sourceCount: number;
let collectionIds: Set<string>, nativeSplit: boolean;
const otherRows = originalRows.slice(0, 2).map(row => ({ ...row, parent_rows: { parent_mpp_1p000: -1 } }));
const reference = { source_id: 'source', slide_id: 'slide', content_version: 'version' };
const slideResource = {
  kind: 'slide', ...reference, display_name: 'A.tif', relative_locator: 'A.tif', metadata: {
    dimensions_l0: [1600, 800], mpp_x: .25, mpp_y: .25, objective_power: 40,
    native_levels: [{ level: 0, scale_x: 1, scale_y: 1 }, { level: 4, scale_x: 16, scale_y: 16 }],
  },
};
const secondSlide = { ...slideResource, slide_id: 'second', content_version: 'v2', display_name: 'B.tif', relative_locator: 'B.tif' };
const summary = (): CoordinateCollection => ({ collection_id: 'collection', name: 'Coordinates', slide_ref: reference, slide_name: 'A.tif', source_h5: sourceH5, attrs: { image_uid: 'unrelated-uid', reference_size: 224, reference_mpp: .5, window_size_level0: 448, native_mpp_x: .25, native_mpp_y: .25, field_um_x: 112, field_um_y: 112, effective_reference_mpp: .5 }, count: rows.length, source_count: sourceCount, skipped_count: 0, warning_count: 0, warnings: [], width: 1600, height: 800, undo_available: !!undoRows, extension_reasons: [] });
const otherSummary = (): CoordinateCollection => ({ ...summary(), collection_id: 'other', name: 'Other coordinates', count: otherRows.length, source_count: otherRows.length, source_h5: 'other.h5', undo_available: false });
let fetcher: ReturnType<typeof vi.fn>;
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<ServiceContext.Provider value={{ api, server: LOCAL_SERVER }}><QueryClientProvider client={client}><CoordinateWorkbench server={LOCAL_SERVER} chooseService={() => {}} /></QueryClientProvider></ServiceContext.Provider>);
  return client;
}
beforeEach(() => {
  rows = structuredClone(originalRows); undoRows = null; sourceH5 = 'A.h5'; sourceCount = 3; localStorage.clear();
  collectionIds = new Set(['collection']); nativeSplit = true;
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:preview'), revokeObjectURL: vi.fn() }));
  fetcher = vi.fn(async (input: string, options?: RequestInit) => {
    const path = String(input), method = options?.method || 'GET';
    let result: unknown;
    if (path.endsWith('/service')) result = { status: 'ok', service_id: 'local', name: 'test', capabilities: { coordinate_collections: true, coordinate_collection_delete: true, native_coordinate_split: nativeSplit, directory_browser: true, directory_workspaces: true } };
    else if (path.endsWith('/workspaces')) result = { items: [{ workspace_id: 'workspace', name: 'Workspace', state: 'ready', directory: '/fixture', directory_source_id: 'source' }] };
    else if (path.endsWith('/discovery')) result = { state: 'completed', registered: 1, errors: [] };
    else if (path.endsWith('/resources')) result = { items: [slideResource, secondSlide] };
    else if (path.includes('/slides/slide/versions/version/metadata')) result = { ...slideResource, metadata: {
      ...slideResource.metadata, native_levels: [{ level: 0, scale_x: 1, scale_y: 1, dimensions_px: [1600, 800] }],
    } };
    else if (path.includes('/slides/second/versions/v2/metadata')) result = { ...secondSlide, metadata: {
      ...secondSlide.metadata, native_levels: [{ level: 0, scale_x: 1, scale_y: 1, dimensions_px: [1600, 800] },
        { level: 1, scale_x: 2.5, scale_y: 2.5, dimensions_px: [640, 320] }],
    } };
    else if (path.includes('/image')) return new Response(new Blob(['png'], { type: 'image/png' }), { headers: { 'Content-Type': 'image/png' } });
    else if (path.endsWith('/close-session')) result = { closed: true };
    else if (path.endsWith('/coordinate-collections')) result = { items: [...collectionIds].map(id => id === 'collection' ? summary() : otherSummary()) };
    else if (/\/coordinate-collections\/(collection|other)$/.test(path)) {
      const id = path.split('/').at(-1)!;
      if (method === 'DELETE') result = { deleted: collectionIds.delete(id) };
      else result = id === 'collection' ? summary() : otherSummary();
    }
    else if (path.includes('/rows?')) {
      const items = path.includes('/other/') ? otherRows : rows;
      const limit = Number(new URL(path, 'http://localhost').searchParams.get('limit'));
      result = { items: items.slice(0, limit), total: items.length };
    }
    else if (path.endsWith('/export') && method === 'POST') result = { operation_id: 'export-job', state: 'queued', processed: 0, total: null, result: null, error: null };
    else if (path.endsWith('/coordinate-operations/export-job')) result = {
      operation_id: 'export-job', state: 'completed', processed: 2, total: 2, error: null,
      result: { filename: 'Other coordinates-edited.h5', download_url: '/api/v1/coordinate-operations/export-job/download' },
    };
    else if (path.endsWith('/delete') && method === 'POST') { undoRows = rows; const ids = JSON.parse(String(options?.body)).ids as string[]; rows = rows.filter(row => !ids.includes(row.patch_id)); result = summary(); }
    else if (path.endsWith('/undo')) { rows = undoRows ?? rows; undoRows = null; result = summary(); }
    else throw new Error(`Unexpected request: ${method} ${path}`);
    return new Response(JSON.stringify(result), { headers: { 'Content-Type': 'application/json' } });
  });
  vi.stubGlobal('fetch', fetcher);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('coordinate workbench core selection and edit flow', () => {
  it.each([
    ['A.h5', '源 H5 是合法空集。'],
    [null, '切分结果为空（未生成 Patch），可调整范围或组织阈值后重试。'],
  ])('distinguishes empty H5 and empty split results (%s)', async (source, message) => {
    rows = []; sourceCount = 0; sourceH5 = source;
    mount();
    await screen.findByText(message);
    expect(canvas.props.selected).toEqual(new Set());
    expect(canvas.props.focus).toBeNull();
    expect(fetcher.mock.calls.some(([path]) => String(path).includes('/image'))).toBe(false);
  });
  it('filters the selection in the edit panel without hiding coordinate geometry', async () => {
    mount();
    await ready();
    expect(canvas.props.selected).toEqual(new Set(originalRows.map(row => row.patch_id)));
    const search = screen.getByLabelText('搜索 ID 与 metadata');
    expect(within(screen.getByRole('tabpanel', { name: '编辑栏' })).getByLabelText('搜索 ID 与 metadata')).toBe(search);
    fireEvent.change(search, { target: { value: '9007199254740997' } });
    fireEvent.click(screen.getByText('筛选并选中'));
    expect(canvas.props.selected).toEqual(new Set(['9007199254740997']));
    expect(canvas.props.rows).toHaveLength(3);
    pick('10', true);
    expect(canvas.props.selected).toEqual(new Set(['9007199254740997', '10']));
    fireEvent.change(search, { target: { value: 'no-match' } });
    fireEvent.click(screen.getByText('筛选并选中'));
    fireEvent.click(detailTab());
    await screen.findByText('没有焦点 Patch');
    expect(canvas.props.selected).toEqual(new Set());
    expect(canvas.props.rows.map(row => row.patch_id)).toEqual(originalRows.map(row => row.patch_id));
    fireEvent.click(editTab());
    fireEvent.click(screen.getByText('清除条件'));
    expect(canvas.props.selected).toEqual(new Set());
    expect(fetcher.mock.calls.some(([path]) => String(path).includes('view-state'))).toBe(false);
  });
  it('delete and Undo shortcuts act only from the focused canvas', async () => {
    mount(); await ready();
    fireEvent.keyDown(screen.getByLabelText('搜索 ID 与 metadata'), { key: 'Delete' });
    fireEvent.keyDown(document.querySelector('main')!, { key: 'Backspace' });
    expect(fetcher.mock.calls.some(([path]) => String(path).endsWith('/delete'))).toBe(false);
    pick('2');
    const viewer = screen.getByTestId('mock-coordinate-canvas');
    viewer.focus(); fireEvent.keyDown(viewer, { key: 'Delete' });
    await waitFor(() => expect(canvas.props.focus).toBe('10'));
    expect(rows.map(row => row.patch_id)).toEqual(['10', '9007199254740997']);
    await waitFor(() => expect(screen.getByText('撤销')).toBeEnabled());
    fireEvent.keyDown(viewer, { key: 'z', ctrlKey: true });
    await waitFor(() => expect(rows).toHaveLength(3));
  });
  it('batch delete uses the actual selected IDs and Undo restores them', async () => {
    mount(); await ready();
    pick('2'); pick('10', true);
    fireEvent.click(screen.getByRole('button', { name: '删除所选（2）' }));
    fireEvent.click(screen.getByText('确认删除 2 个'));
    await waitFor(() => expect(canvas.props.focus).toBe('9007199254740997'));
    const deletion = fetcher.mock.calls.find(([path]) => String(path).endsWith('/delete'))!;
    expect(JSON.parse(String(deletion[1]?.body)).ids).toEqual(['2', '10']);
    await waitFor(() => expect(screen.getByText('撤销')).toBeEnabled());
    fireEvent.click(screen.getByText('撤销'));
    await waitFor(() => expect(canvas.props.rows).toHaveLength(3));
    expect(rows.map(row => row.patch_id)).toEqual(['2', '10', '9007199254740997']);
  });
  it('keeps multi-select independent of the mutually exclusive point and box tools', async () => {
    mount(); await ready();
    const point = screen.getByRole('button', { name: '点选' });
    const box = screen.getByRole('button', { name: '框选' });
    const multi = screen.getByRole('button', { name: '多选' });
    pick('2');
    fireEvent.click(multi);
    expect(canvas.props.tool).toBe('point');
    expect(canvas.props.multiSelect).toBe(true);
    fireEvent.click(box);
    expect(point).toHaveAttribute('aria-pressed', 'false');
    expect(box).toHaveAttribute('aria-pressed', 'true');
    expect(canvas.props.multiSelect).toBe(true);
    act(() => canvas.props.onBox(['10'], true));
    expect(canvas.props.selected).toEqual(new Set(['2', '10']));
    fireEvent.click(point);
    expect(canvas.props.tool).toBe('point');
    expect(canvas.props.multiSelect).toBe(true);
    expect(box).toHaveAttribute('aria-pressed', 'false');
  });
  it('keeps the canvas mounted while the sidebars collapse and the right tab changes', async () => {
    mount(); await ready();
    const viewer = screen.getByTestId('mock-coordinate-canvas');
    expect(fetcher.mock.calls.some(([path]) => String(path).includes('/image'))).toBe(false);
    fireEvent.keyDown(editTab(), { key: 'ArrowRight' });
    expect(detailTab()).toHaveFocus();
    expect(await screen.findByRole('img', { name: 'Patch 2' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '收起左侧栏' }));
    fireEvent.click(screen.getByRole('button', { name: '收起右侧栏' }));
    expect(screen.getByTestId('workspace-sidebar')).not.toBeVisible();
    expect(screen.queryByRole('tab', { name: 'Patch 详情' })).toBeNull();
    expect(screen.getByTestId('mock-coordinate-canvas')).toBe(viewer);
    fireEvent.click(screen.getByRole('button', { name: '展开右侧栏' }));
    expect(detailTab()).toHaveAttribute('aria-selected', 'true');
  });
  it('displays WSI resources in Slide mode and starts Patch mode with the whole collection selected', async () => {
    mount(); await ready();
    const sidebar = within(screen.getByTestId('workspace-sidebar'));
    const openingView = canvas.props.viewRequest;
    expect(openingView).toEqual({ kind: 'home' });
    expect(sidebar.queryByRole('heading', { name: 'WSI' })).toBeNull();
    expect(sidebar.queryByText(/\.tif/)).toBeNull();
    pick('10');
    expect(canvas.props.viewRequest).toBe(openingView);
    fireEvent.click(screen.getByRole('button', { name: '定位焦点' }));
    expect(canvas.props.viewRequest).toEqual({ kind: 'focus', patchId: '10' });
    fireEvent.click(screen.getByRole('button', { name: '切片模式' }));
    expect(canvas.props.viewRequest).toBeNull();
    expect(await sidebar.findByRole('button', { name: 'B.tif' })).toBeVisible();
    expect(sidebar.queryByRole('heading', { name: '坐标集合' })).toBeNull();
    expect(sidebar.queryByRole('button', { name: /^Coordinates/ })).toBeNull();
    expect(sidebar.queryByRole('button', { name: '重读批量清单' })).toBeNull();
    expect(sidebar.queryByLabelText('批量导入时的 H5 越界坐标处理')).toBeNull();
    expect(screen.getByRole('button', { name: '打开文件' })).toBeVisible();
    expect(screen.getByRole('button', { name: '打开工作区' })).toBeVisible();
    expect(screen.getByTestId('service-button')).toHaveTextContent(/本机.*切换来源/);
    expect(screen.queryByRole('option', { name: '新建工作区' })).toBeNull();
    expect(canvas.props.slideControls?.host?.parentElement).toBe(screen.getByTestId('workspace-sidebar'));
    fireEvent.click(screen.getByRole('button', { name: '图块模式' }));
    await waitFor(() => expect(canvas.props.selected).toEqual(new Set(originalRows.map(row => row.patch_id))));
    expect(canvas.props.viewRequest).toEqual({ kind: 'home' });
    expect(canvas.props.viewRequest).not.toBe(openingView);
    expect(sidebar.queryByRole('button', { name: 'B.tif' })).toBeNull();
  });
  it('keeps the Slide left rail open when the Patch rail was collapsed', async () => {
    mount(); await ready();
    const sidebar = screen.getByTestId('workspace-sidebar');
    const viewer = screen.getByTestId('mock-coordinate-canvas');
    fireEvent.click(screen.getByRole('button', { name: '收起左侧栏' }));
    expect(sidebar).not.toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '切片模式' }));
    expect(sidebar).toBeVisible();
    expect(await within(sidebar).findByRole('button', { name: 'A.tif' })).toBeVisible();
    expect(within(sidebar).getAllByRole('heading', { level: 2 }).map(heading => heading.textContent)).toEqual(['WSI']);
    fireEvent.click(screen.getByRole('button', { name: '图块模式' }));
    expect(sidebar).not.toBeVisible();
    expect(screen.getByTestId('mock-coordinate-canvas')).toBe(viewer);
  });
  it('selects all on reopening the active collection and preserves edits to selection on refresh', async () => {
    mount(); await ready();
    pick('10');
    const rowRequests = () => fetcher.mock.calls.filter(([path]) => String(path).includes('/collection/rows?')).length;
    const beforeRefresh = rowRequests();
    fireEvent.click(screen.getByRole('button', { name: '刷新集合' }));
    await waitFor(() => expect(rowRequests()).toBeGreaterThan(beforeRefresh));
    await ready();
    expect(canvas.props.selected).toEqual(new Set(['10']));
    fireEvent.click(screen.getByRole('button', { name: /^Coordinates/ }));
    await waitFor(() => expect(canvas.props.selected).toEqual(new Set(originalRows.map(row => row.patch_id))));
  });
  it('keeps an empty workspace in Patch mode when the WSI list arrives', async () => {
    collectionIds.clear();
    const client = mount();
    await screen.findByText('尚无坐标集合。打开 H5，或从 Slide 切分。');
    await waitFor(() => expect(client.getQueryData(['coordinate-slides', 'workspace', 1])).toBeDefined());
    expect(screen.getByRole('button', { name: '图块模式' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('heading', { name: 'WSI' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '切片模式' }));
    expect(await screen.findByRole('button', { name: 'A.tif' })).toBeVisible();
  });
  it('lets keyboard users open a collection from its inline actions', async () => {
    collectionIds.add('other');
    mount(); await ready();
    const user = userEvent.setup();
    const other = screen.getByRole('button', { name: /^Other coordinates/ });
    expect(fireEvent.contextMenu(other)).toBe(true);
    expect(screen.queryByRole('menu')).toBeNull();
    other.focus();
    await user.tab();
    expect(collectionActions('Other coordinates').getByRole('button', { name: '打开集合' })).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('heading', { name: 'Other coordinates' })).toBeVisible();
    await waitFor(() => expect(canvas.props.selected).toEqual(new Set(otherRows.map(row => row.patch_id))));
  });
  it('exports an inactive collection and starts its browser download once', async () => {
    collectionIds.add('other');
    const downloads: { url: string | null; filename: string; attached: boolean }[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push({ url: this.getAttribute('href'), filename: this.download, attached: this.isConnected });
    });
    mount(); await ready();
    fireEvent.click(collectionActions('Other coordinates').getByRole('button', { name: '保存 H5' }));
    const dialog = await screen.findByRole('dialog', { name: '导出 H5' });
    expect(within(dialog).getByText('导出「Other coordinates」的全部 2 行，包括新增行。')).toBeVisible();
    expect(within(dialog).getByText('parent_mpp_1p000')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '导出新 H5' }));
    await screen.findByText('已发起浏览器下载 Other coordinates-edited.h5。');
    expect(downloads).toEqual([{ url: '/api/v1/coordinate-operations/export-job/download', filename: 'Other coordinates-edited.h5', attached: true }]);
    expect(fetcher.mock.calls.some(([path, options]) => String(path).endsWith('/coordinate-collections/other/export') && options.method === 'POST')).toBe(true);
    expect(screen.getByRole('heading', { name: 'Coordinates' })).toBeVisible();
  });
  it('deletes only the icon’s collection after confirmation and opens the remaining collection', async () => {
    collectionIds.add('other');
    mount(); await ready();
    const remove = collectionActions('Coordinates').getByRole('button', { name: '删除集合' });
    fireEvent.click(remove);
    const dialog = screen.getByRole('dialog', { name: '删除坐标集合' });
    expect(within(dialog).getByText(/「Coordinates」/)).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(collectionIds.size).toBe(2);
    fireEvent.click(remove);
    fireEvent.click(screen.getByRole('button', { name: '确认删除集合' }));
    await screen.findByText('已删除坐标集合「Coordinates」。');
    expect(fetcher.mock.calls.some(([path]) => String(path).endsWith('/collection/close-session'))).toBe(false);
    expect(screen.queryByRole('button', { name: /^Coordinates/ })).toBeNull();
    expect(screen.getByRole('heading', { name: 'Other coordinates' })).toBeVisible();
    await waitFor(() => expect(canvas.props.selected).toEqual(new Set(otherRows.map(row => row.patch_id))));
  });
  it('loads browse metadata even if the service cannot split by native layer', async () => {
    nativeSplit = false;
    mount(); await ready();
    fireEvent.click(screen.getByRole('button', { name: '切片模式' }));
    await waitFor(() => expect(canvas.props.slideControls?.metadata?.native_levels?.map(level => level.level)).toEqual([0]));
    expect(screen.getByRole('heading', { name: '需要更新后端' })).toBeVisible();
  });
  it('reloads versioned native levels for each slide and clears the previous level choice', async () => {
    mount(); await ready();
    fireEvent.click(screen.getByRole('button', { name: '切片模式' }));
    const menu = await screen.findByRole('combobox', { name: '原生金字塔层' });
    expect(within(menu).getAllByRole('option')).toHaveLength(2); // Placeholder and Level 0.
    expect(canvas.props.slideControls?.metadata?.native_levels?.map(level => level.level)).toEqual([0]);
    fireEvent.change(menu, { target: { value: '0' } });
    expect(screen.getByRole('button', { name: '确认参数并切分' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: 'B.tif' }));
    const updated = await screen.findByRole('combobox', { name: '原生金字塔层' });
    expect(updated).toHaveValue('');
    expect(within(updated).getAllByRole('option').map(option => (option as HTMLOptionElement).value)).toEqual(['', '0', '1']);
    expect(canvas.props.slideControls?.metadata?.native_levels?.map(level => level.level)).toEqual([0, 1]);
    expect(screen.getByRole('button', { name: '确认参数并切分' })).toBeDisabled();
  });
});
