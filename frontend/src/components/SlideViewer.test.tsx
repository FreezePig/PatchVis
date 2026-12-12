import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { Resource } from '../api/types';
import OpenSeadragon from 'openseadragon';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { api } from '../api/client';
import { useWorkbench } from '../state/workbench';
import { deferred, resetWorkbench } from '../test/fixtures';
import { SlideViewer } from './SlideViewer';

const osd = vi.hoisted(() => ({ create: vi.fn(), cache: vi.fn() }));
vi.mock('openseadragon', () => ({
  default: Object.assign(osd.create, {
    Rect: class {
      constructor(public x: number, public y: number, public width: number, public height: number) {}
      intersection(other: { x: number; y: number; width: number; height: number }) {
        return this.x < other.x + other.width && other.x < this.x + this.width && this.y < other.y + other.height && other.y < this.y + this.height ? this : null;
      }
    },
    TileCache: class {
      constructor(options: unknown) { osd.cache(options); }
    },
  }),
}));

type Handler = (event: Record<string, unknown>) => void;
function makeViewer() {
  const handlers = new Map<string, Handler>();
  const item = { getFullyLoaded: vi.fn(() => false) };
  const navigator = { imageLoader: { jobLimit: 0, timeout: 0, tileRetryMax: 0, tileRetryDelay: 0 }, tileCache: {} };
  return {
    handlers, item, navigator,
    addHandler: vi.fn((name: string, handler: Handler) => handlers.set(name, handler)),
    emit: (name: string, event: Record<string, unknown> = {}) => handlers.get(name)?.(event),
    viewport: { fitBounds: vi.fn(), goHome: vi.fn(), zoomBy: vi.fn(), zoomTo: vi.fn(), applyConstraints: vi.fn(), getZoom: vi.fn(() => 1), viewportToImageZoom: vi.fn(value => value * .025), imageToViewportZoom: vi.fn(value => value / .025), minZoomLevel: 0, maxZoomPixelRatio: 4, getBounds: vi.fn(() => new OpenSeadragon.Rect(0, 0, 1, .7)) },
    world: { getItemCount: vi.fn(() => 1), getItemAt: vi.fn(() => item) },
    forceRedraw: vi.fn(), close: vi.fn(), destroy: vi.fn(),
  };
}
function ViewerUnderTest() {
  const [host, setHost] = useState<HTMLElement | null>(null);
  return <><aside ref={setHost} data-testid="controls-rail" /><SlideViewer controlsHost={host} /></>;
}
function renderViewer() { return render(<ViewerUnderTest />); }
let instances: ReturnType<typeof makeViewer>[];
const ref = { source_id: 'remote', slide_id: 'slide-1', content_version: 'sv-1' };
const tile = () => ({ bounds: new OpenSeadragon.Rect(.1, .1, .2, .2), loaded: true, beingDrawn: false, opacity: 1 });
function open(instance = instances[0]) { act(() => instance.emit('open')); return instance; }
function draw(instance = instances[0]) { act(() => instance.emit('update-viewport')); }
function preview(instance = instances[0]) {
  const ready = tile();
  act(() => instance.emit('tile-loaded', { tile: ready, tiledImage: instance.item }));
  ready.beingDrawn = true;
  draw(instance);
  return ready;
}

beforeEach(() => {
  resetWorkbench();
  vi.spyOn(api, 'slideMetadata').mockImplementation(() => new Promise(() => {}));
  vi.spyOn(api, 'clearCache').mockResolvedValue({ cleared: true, native_cleared: true });
  useWorkbench.getState().selectSlide(ref);
  instances = [];
  osd.create.mockReset().mockImplementation(() => { const instance = makeViewer(); instances.push(instance); return instance; });
  osd.cache.mockReset();
});

describe('slide loading policy', () => {
  it('bounds main and navigator loading, preserves sampling, and retains a finite tile cache', () => {
    renderViewer();
    expect(osd.create).toHaveBeenCalledWith(expect.objectContaining({
      imageLoaderLimit: 8, maxTilesPerFrame: 4, maxImageCacheCount: 256,
      immediateRender: true, blendTime: 0, minPixelRatio: .5,
      tileRetryMax: 2, tileRetryDelay: 500, timeout: 30000,
      showNavigator: true, navigatorSizeRatio: .2, crossOriginPolicy: false,
      tileSources: '/api/v1/workspaces/w-1/sources/remote/slides/slide-1/versions/sv-1/zoom.dzi',
    }));
    expect(instances[0].navigator.imageLoader).toEqual({ jobLimit: 1, timeout: 30000, tileRetryMax: 2, tileRetryDelay: 500 });
    expect(osd.cache).toHaveBeenCalledWith({ maxImageCacheCount: 32 });
  });

  it('waits for a displayed main-view tile, then indicates refinement until current tiles are ready', () => {
    renderViewer();
    const instance = open();
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('读取 slide');
    draw(instance);
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('读取 slide');
    const ready = tile();
    act(() => instance.emit('tile-loaded', { tile: ready, tiledImage: {} }));
    ready.beingDrawn = true;
    draw(instance);
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('读取 slide');
    ready.beingDrawn = false;
    act(() => instance.emit('tile-loaded', { tile: ready, tiledImage: instance.item }));
    draw(instance);
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('读取 slide');
    ready.beingDrawn = true;
    draw(instance);
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('细化 slide');
    expect(screen.getByTestId('slide-viewer')).toHaveAttribute('data-ready', 'true');
    instance.item.getFullyLoaded.mockReturnValue(true);
    draw(instance);
    expect(screen.queryByRole('status', { name: '切片图像加载状态' })).not.toBeInTheDocument();
    instance.item.getFullyLoaded.mockReturnValue(false);
    draw(instance);
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('细化 slide');
  });

  it('keeps loading through transient tile failures and clears them after recovery', () => {
    renderViewer();
    const instance = open(), failed = tile();
    preview(instance);
    instance.item.getFullyLoaded.mockReturnValue(true);
    act(() => instance.emit('tile-load-failed', { tile: failed, tiledImage: instance.item, message: 'Image load aborted.' }));
    draw(instance);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('细化 slide');
    act(() => instance.emit('tile-loaded', { tile: failed, tiledImage: instance.item }));
    draw(instance);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('status', { name: '切片图像加载状态' })).not.toBeInTheDocument();
  });

  it('reports exhausted visible tiles, clears the error after recovery, and supports retry', () => {
    renderViewer();
    const instance = open(), failed = tile();
    for (let n = 0; n < 3; n++) act(() => instance.emit('tile-load-failed', { tile: failed, tiledImage: instance.item, message: 'Image load aborted.' }));
    draw(instance);
    expect(screen.getByRole('alert')).toHaveTextContent('图像块读取失败');
    act(() => instance.emit('tile-loaded', { tile: failed, tiledImage: instance.item }));
    draw(instance);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    for (let n = 0; n < 3; n++) act(() => instance.emit('tile-load-failed', { tile: failed, tiledImage: instance.item, message: 'Image load aborted.' }));
    draw(instance);
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(instance.destroy).toHaveBeenCalledOnce();
    expect(osd.create).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('ignores explicit cancellations and exhausted tiles outside the current viewport', () => {
    renderViewer();
    const instance = open(), failed = tile();
    for (let n = 0; n < 3; n++) act(() => instance.emit('tile-load-failed', { tile: failed, tiledImage: instance.item, message: 'AbortError: cancelled' }));
    draw(instance);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    failed.bounds = new OpenSeadragon.Rect(3, 3, .1, .1);
    for (let n = 0; n < 3; n++) act(() => instance.emit('tile-load-failed', { tile: failed, tiledImage: instance.item, message: 'Image load aborted.' }));
    draw(instance);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('sidebar view and cache actions', () => {
  it('keeps a restored paused view blank without metadata or tile loading until reload', () => {
    act(() => useWorkbench.setState({ slide: { slide_ref: ref, paused: true, viewport: { x: .1, y: .2, width: .3, height: .2 } } }));
    renderViewer();
    expect(osd.create).not.toHaveBeenCalled();
    expect(api.slideMetadata).not.toHaveBeenCalled();
    expect(screen.getByText('当前视图已清空', { selector: 'h2' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
    expect(osd.create).toHaveBeenCalledOnce();
    expect(api.slideMetadata).toHaveBeenCalledOnce();
  });

  it('hides obsolete metadata retry errors while paused and makes no background metadata requests', async () => {
    vi.mocked(api.slideMetadata).mockRejectedValueOnce(new Error('metadata offline'));
    renderViewer(); open();
    expect(await screen.findByRole('alert')).toHaveTextContent('metadata offline');
    fireEvent.click(screen.getByRole('button', { name: '清空当前视图' }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(api.slideMetadata).toHaveBeenCalledTimes(1);
  });

  it('disables view-specific actions when no slide is selected', () => {
    act(() => useWorkbench.setState({ slide: null }));
    renderViewer();
    expect(screen.getByRole('button', { name: '清空当前视图' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '重新加载' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '清理缓存' })).toBeEnabled();
  });

  it('does not report a complete cache clear when the server only cleared encoded bytes', async () => {
    vi.mocked(api.clearCache).mockResolvedValueOnce({ cleared: true, native_cleared: false });
    renderViewer(); open();
    fireEvent.click(screen.getByRole('button', { name: '清理缓存' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('尚未完成原生缓存清理');
    expect(screen.queryByRole('status', { name: '视图操作状态' })).not.toBeInTheDocument();
  });

  it('clears the viewer, preserves the resource, viewport and calibration, and reloads it', () => {
    renderViewer();
    const first = open();
    const bounds = new OpenSeadragon.Rect(.2, .1, .4, .3);
    first.viewport.getBounds.mockReturnValue(bounds);
    act(() => useWorkbench.getState().setObjectivePower(20));
    fireEvent.click(screen.getByRole('button', { name: '清空当前视图' }));
    expect(first.destroy).toHaveBeenCalledOnce();
    expect(osd.create).toHaveBeenCalledTimes(1);
    expect(screen.getByText('当前视图已清空', { selector: 'h2' })).toBeInTheDocument();
    expect(screen.queryByTestId('slide-viewer')).not.toBeInTheDocument();
    expect(useWorkbench.getState().slide).toMatchObject({ slide_ref: ref, paused: true, objective_power_override: 20, viewport: { x: .2, y: .1, width: .4, height: .3 } });
    expect(api.clearCache).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
    const second = open(instances[1]);
    expect(second.viewport.fitBounds).toHaveBeenCalledWith(bounds, true);
    expect(useWorkbench.getState().slide).toMatchObject({ slide_ref: ref, paused: false, objective_power_override: 20 });
  });

  it('reloads a visible slide from its current bounds without clearing server caches', () => {
    renderViewer();
    const first = open();
    const bounds = new OpenSeadragon.Rect(.3, .2, .1, .07);
    first.viewport.getBounds.mockReturnValue(bounds);
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
    expect(first.destroy).toHaveBeenCalledOnce();
    expect(open(instances[1]).viewport.fitBounds).toHaveBeenCalledWith(bounds, true);
    expect(api.clearCache).not.toHaveBeenCalled();
  });

  it('pauses before cache clearing and stays blank until explicit reload', async () => {
    const pending = deferred<{ cleared: boolean; native_cleared: boolean }>();
    vi.mocked(api.clearCache).mockReturnValue(pending.promise);
    renderViewer();
    const first = open();
    fireEvent.click(screen.getByRole('button', { name: '清理缓存' }));
    expect(first.destroy).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: '清理中…' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '重新加载' })).toBeDisabled();
    expect(screen.queryByTestId('slide-viewer')).not.toBeInTheDocument();
    await act(async () => pending.resolve({ cleared: true, native_cleared: true }));
    expect(screen.getByRole('status', { name: '视图操作状态' })).toHaveTextContent('图像缓存已清理');
    expect(osd.create).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
    expect(osd.create).toHaveBeenCalledTimes(2);
  });

  it('shows cache failures and supports retry without claiming success', async () => {
    vi.mocked(api.clearCache).mockRejectedValueOnce(new Error('service offline'));
    renderViewer(); open();
    fireEvent.click(screen.getByRole('button', { name: '清理缓存' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('service offline');
    expect(screen.queryByRole('status', { name: '视图操作状态' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(screen.getByRole('status', { name: '视图操作状态' })).toHaveTextContent('图像缓存已清理');
    expect(api.clearCache).toHaveBeenCalledTimes(2);
  });

  it('does not resume or overwrite a newly selected slide when an old cache operation finishes', async () => {
    const pending = deferred<{ cleared: boolean; native_cleared: boolean }>();
    vi.mocked(api.clearCache).mockReturnValue(pending.promise);
    renderViewer(); open();
    fireEvent.click(screen.getByRole('button', { name: '清理缓存' }));
    const nextRef = { ...ref, slide_id: 'next-slide' };
    act(() => useWorkbench.getState().selectSlide(nextRef));
    await act(async () => pending.resolve({ cleared: true, native_cleared: true }));
    expect(useWorkbench.getState().slide).toEqual({ slide_ref: nextRef });
    expect(screen.queryByRole('status', { name: '视图操作状态' })).not.toBeInTheDocument();
    expect(osd.create).toHaveBeenCalledTimes(2);
  });
});

describe('calibrated magnification controls', () => {
  const resource = (power: number | null): Resource => ({ kind: 'slide', ...ref, relative_locator: 'slides/input.svs', display_name: 'original-slide.svs', version_strength: 'fingerprint', metadata: { objective_power: power, mpp_x: .252, mpp_y: .252 } });
  it('renders controls in the rail, converts scanner magnification and applies a typed value on submit', async () => {
    vi.mocked(api.slideMetadata).mockResolvedValue(resource(40));
    renderViewer();
    const instance = open();
    await waitFor(() => expect(screen.getByTestId('slide-magnification')).toHaveAttribute('data-value', '1'));
    expect(screen.getByTestId('controls-rail')).toContainElement(screen.getByTestId('slide-controls'));
    expect(screen.getByTestId('current-slide-name')).toHaveTextContent('original-slide.svs');
    expect(screen.queryByRole('heading', { name: 'Slide 浏览器' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '放大到 40 倍' }));
    expect(instance.viewport.zoomTo).toHaveBeenLastCalledWith(40);
    act(() => { instance.viewport.getZoom.mockReturnValue(40); instance.emit('animation'); });
    expect(screen.getByTestId('slide-magnification')).toHaveAttribute('data-value', '40');
    const input = screen.getByRole('spinbutton', { name: '指定倍率' });
    fireEvent.focus(input); fireEvent.change(input, { target: { value: '12.5' } }); fireEvent.blur(input);
    fireEvent.submit(input.closest('form')!);
    expect(instance.viewport.zoomTo).toHaveBeenLastCalledWith(12.5);
    expect(osd.create).toHaveBeenCalledOnce();
  });
  it('requires explicit calibration when native objective is missing and preserves the manual value in view state', async () => {
    vi.mocked(api.slideMetadata).mockResolvedValue(resource(null));
    renderViewer(); open();
    await screen.findByText('缺少原始倍率，请先标定。');
    expect(screen.getByRole('button', { name: '放大到 20 倍' })).toBeDisabled();
    fireEvent.change(screen.getByRole('spinbutton', { name: '原始倍率' }), { target: { value: '20' } });
    fireEvent.click(screen.getByRole('button', { name: '应用标定' }));
    expect(useWorkbench.getState().slide?.objective_power_override).toBe(20);
    expect(screen.getByRole('button', { name: '放大到 40 倍' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '放大到 40 倍' }));
    expect(instances[0].viewport.zoomTo).toHaveBeenLastCalledWith(80);
    expect(osd.create).toHaveBeenCalledOnce();
  });
});

describe('slide identity and viewport lifecycle', () => {
  it('saves pan and zoom without replacing the viewer, navigator, or canvas', () => {
    renderViewer();
    const instance = open(), canvas = screen.getByTestId('slide-viewer'), navigator = instance.navigator;
    preview(instance);
    act(() => instance.emit('animation-finish'));
    expect(useWorkbench.getState().slide?.viewport).toEqual({ x: 0, y: 0, width: 1, height: .7 });
    act(() => useWorkbench.getState().setViewport({ x: .2, y: .3, width: .4, height: .2 }));
    act(() => useWorkbench.setState(s => ({ slide: { ...s.slide!, slide_ref: { ...s.slide!.slide_ref } } })));
    expect(osd.create).toHaveBeenCalledOnce();
    expect(instance.destroy).not.toHaveBeenCalled();
    expect(screen.getByTestId('slide-viewer')).toBe(canvas);
    expect(instance.navigator).toBe(navigator);
    expect(instance.viewport.fitBounds).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '放大 slide' }));
    fireEvent.click(screen.getByRole('button', { name: '缩小 slide' }));
    fireEvent.click(screen.getByRole('button', { name: '适应窗口' }));
    expect(instance.viewport.zoomBy.mock.calls).toEqual([[1.5], [.67]]);
    expect(instance.viewport.goHome).toHaveBeenLastCalledWith();
  });

  it('restores valid bounds once after metadata and falls back to home for invalid bounds', () => {
    useWorkbench.getState().setViewport({ x: .2, y: .1, width: .4, height: .3 });
    const { unmount } = renderViewer();
    const instance = open();
    expect(instance.viewport.fitBounds).toHaveBeenCalledWith(new OpenSeadragon.Rect(.2, .1, .4, .3), true);
    expect(instance.viewport.goHome).not.toHaveBeenCalled();
    unmount();
    useWorkbench.getState().setViewport({ x: NaN, y: 0, width: -1, height: 1 });
    renderViewer();
    expect(open(instances[1]).viewport.goHome).toHaveBeenCalledWith(true);
  });

  it.each([
    ['workspace', () => useWorkbench.setState({ workspace: 'w-2' })],
    ['source', () => useWorkbench.setState({ slide: { slide_ref: { ...ref, source_id: 'other-source' } } })],
    ['slide', () => useWorkbench.setState({ slide: { slide_ref: { ...ref, slide_id: 'other-slide' } } })],
    ['version', () => useWorkbench.setState({ slide: { slide_ref: { ...ref, content_version: 'sv-2' } } })],
    ['epoch', () => useWorkbench.getState().invalidateDetail()],
  ])('tears down on %s changes and drops old async events', (_name, change) => {
    renderViewer();
    const previous = open();
    act(change);
    const next = instances[1];
    expect(previous.destroy).toHaveBeenCalledOnce();
    act(() => {
      previous.emit('open');
      previous.emit('open-failed', { message: 'stale metadata' });
      previous.emit('animation-finish');
      previous.emit('tile-loaded', { tile: tile(), tiledImage: previous.item });
      for (let n = 0; n < 3; n++) previous.emit('tile-load-failed', { tile: tile(), tiledImage: previous.item, message: 'stale tile' });
      previous.emit('update-viewport');
    });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('读取 slide');
    expect(useWorkbench.getState().slide?.viewport).toBeUndefined();
    open(next); preview(next);
    next.item.getFullyLoaded.mockReturnValue(true); draw(next);
    expect(screen.queryByRole('status', { name: '切片图像加载状态' })).not.toBeInTheDocument();
  });

  it('destroys on mode change or unmount and never opens a slide in patch mode', () => {
    const { unmount } = renderViewer();
    const instance = open();
    act(() => useWorkbench.getState().setMode('patch'));
    expect(instance.destroy).toHaveBeenCalledOnce();
    expect(screen.queryByTestId('slide-viewer')).not.toBeInTheDocument();
    expect(osd.create).toHaveBeenCalledOnce();
    unmount();
    act(() => instance.emit('open-failed', { message: 'after unmount' }));
    renderViewer();
    expect(osd.create).toHaveBeenCalledOnce();
  });

  it('shows metadata errors and retries with a fresh guarded instance', () => {
    renderViewer();
    const instance = instances[0];
    act(() => instance.emit('open-failed', { message: 'source changed' }));
    expect(screen.getByRole('alert')).toHaveTextContent('source changed');
    expect(screen.queryByRole('status', { name: '切片图像加载状态' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(instance.destroy).toHaveBeenCalledOnce();
    expect(osd.create).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('status', { name: '切片图像加载状态' })).toHaveTextContent('读取 slide');
  });
});
