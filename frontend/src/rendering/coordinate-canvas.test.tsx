import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CoordinateCanvas, type CoordinateCanvasProps } from '../components/CoordinateCanvas';
import type { CoordinateRow } from '../api/coordinates';
import { api } from '../api/client';
import { LOCAL_SERVER, ServiceContext } from '../api/service-context';

const osd = vi.hoisted(() => ({ instances: [] as MockViewer[], trackers: [] as { destroy: ReturnType<typeof vi.fn> }[], create: vi.fn() }));
const drawing = vi.hoisted(() => ({ render: vi.fn(), dispose: vi.fn(), navigator: vi.fn() }));
vi.mock('./coordinate-overlay', async importOriginal => ({
  ...await importOriginal<typeof import('./coordinate-overlay')>(),
  createCoordinateOverlayRenderer: () => ({ render: drawing.render, dispose: drawing.dispose }),
  drawCoordinateNavigator: drawing.navigator,
}));
type OSDHandler = (event: Record<string, unknown>) => void;
class MockViewer {
  handlers = new Map<string, OSDHandler[]>();
  canvas = document.createElement('div');
  container = document.createElement('div');
  element = document.createElement('div');
  imageLoader = {};
  tileCache = {};
  destroy = vi.fn();
  forceRedraw = vi.fn();
  containerSize = { x: 500, y: 400 };
  zoom = 0.5;
  gestures = { mouse: { dragToPan: false }, pen: { dragToPan: false } };
  gestureSettingsByDeviceType(type: keyof MockViewer['gestures']) { return this.gestures[type]; }
  viewport = {
    goHome: vi.fn(), fitBounds: vi.fn(), applyConstraints: vi.fn(), zoomBy: vi.fn(), panBy: vi.fn(),
    minZoomLevel: 0, maxZoomPixelRatio: 4, getHomeZoom: () => 0.5, getZoom: vi.fn((_current: boolean) => this.zoom),
    imageToViewportZoom: (scale: number) => scale * 2, viewportToImageZoom: (scale: number) => scale / 2,
    zoomTo: vi.fn((scale: number) => { this.zoom = scale; }),
    deltaPointsFromPixels: vi.fn(({ x, y }: { x: number; y: number }) => ({ x: x / 100, y: y / 100 })),
    getBounds: () => ({ x: 0, y: 0, width: 100, height: 100 }),
    getContainerSize: () => this.containerSize,
    pixelFromPoint: vi.fn((point: { x: number; y: number }, _current?: boolean) => point),
  };
  image = {
    source: { downloadTileStart: vi.fn(), downloadTileAbort: vi.fn() },
    imageToViewportCoordinates: vi.fn((x: number, y: number, _current?: boolean) => ({ x, y })),
    viewerElementToImageCoordinates: (point: { x: number; y: number }) => point,
    imageToViewportRectangle: (x: number, y: number, width: number, height: number) => ({ x, y, width, height }),
    getContentSize: () => ({ x: 100, y: 80 }),
    getFullyLoaded: () => true,
  };
  world = { getItemCount: () => 1, getItemAt: () => this.image };
  navigator!: MockViewer;
  addHandler(name: string, handler: OSDHandler) { this.handlers.set(name, [...this.handlers.get(name) ?? [], handler]); }
  emit(name: string, event: Record<string, unknown> = {}) { this.handlers.get(name)?.forEach(handler => handler(event)); }
}
vi.mock('openseadragon', () => {
  const create = (options: { element: HTMLElement }) => {
    osd.create(options);
    const instance = new MockViewer();
    instance.navigator = new MockViewer();
    options.element.append(instance.canvas, instance.navigator.element);
    osd.instances.push(instance);
    return instance;
  };
  return { default: Object.assign(create, {
    Point: class { constructor(public x: number, public y: number) {} },
    TileCache: class {},
    MouseTracker: class {
      destroy = vi.fn();
      constructor() { osd.trackers.push(this); }
      setTracking() { return this; }
    },
  }) };
});
const makeRow = (patch_id: string, x: number, source_row: number): CoordinateRow => ({ patch_id, x, y: 0, source_row, warning: null, grid_indices: [0, 0], tissue_fraction: 1, parent_rows: {} });
const makeProps = (overrides: Partial<CoordinateCanvasProps> = {}): CoordinateCanvasProps => ({
  url: '/slide-a/zoom.dzi', width: 100, height: 100, rows: [makeRow('first', 0, 0), makeRow('second', 20, 1)],
  windowSize: 10, selected: new Set(['first']), focus: 'first', viewRequest: null,
  unselectedMode: 'alpha', unselectedAlpha: 0.4, backgroundMode: 'alpha', backgroundAlpha: 0.3,
  tool: 'point', onPick: vi.fn(), onBox: vi.fn(), onAdd: vi.fn(), onRoi: vi.fn(), ...overrides,
});
const eventAt = (x: number, y: number, extra: Record<string, unknown> = {}): Record<string, unknown> => (
  { position: { x, y }, originalEvent: new MouseEvent('pointerup', { button: 0 }), ...extra }
);
function pointer(target: Window | HTMLElement, name: string, options: PointerEventInit = {}) {
  const event = new PointerEvent(name, { bubbles: true, cancelable: true, pointerType: 'mouse', pointerId: 4, isPrimary: true, ...options });
  fireEvent(target, event);
  return event;
}

beforeEach(() => {
  osd.instances.length = 0; osd.trackers.length = 0; osd.create.mockClear();
  drawing.render.mockClear(); drawing.dispose.mockClear(); drawing.navigator.mockClear();
  vi.stubGlobal('requestAnimationFrame', vi.fn(() => 1));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('CoordinateCanvas viewer lifecycle and interaction contract', () => {
  it('prioritizes sharp tiles only when the overview can cover missing pixels', () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
    render(<CoordinateCanvas {...makeProps({ overviewUrl: '/slide-a/thumbnail' })} />);
    const viewer = osd.instances[0];
    act(() => viewer.emit('open'));
    const sharp = { level: 16, visibility: 2, squaredDistance: 4 };
    const overview = viewer.canvas.firstElementChild as HTMLImageElement;
    const level = (n: number, best: object[]) => {
      viewer.emit('update-level', { tiledImage: viewer.image, level: n, best });
      return (viewer.image as { maxTilesPerFrame?: number }).maxTilesPerFrame;
    };
    const best: object[] = [];
    expect(level(16, best)).toBe(8);
    expect(level(15, best)).toBe(8);
    Object.defineProperty(overview, 'naturalWidth', { value: 32 });
    const next: object[] = [];
    expect(level(16, next)).toBe(8);
    next.push(sharp);
    expect(level(15, next)).toBe(0);
    expect(sharp.visibility).toBe(Infinity);
    expect(sharp.squaredDistance).toBe(4);
    const edge = { level: 16, visibility: 2, squaredDistance: 9 };
    next.push(edge);
    viewer.emit('update-level', { tiledImage: viewer.image, level: 15, best: next, visibility: Infinity });
    expect(sharp.squaredDistance).toBeLessThan(edge.squaredDistance);
    expect(edge.squaredDistance).toBeLessThan(0);
    const navigatorTile = { level: 12, visibility: 2 };
    viewer.emit('update-level', { tiledImage: viewer.navigator.image, level: 11, best: [navigatorTile] });
    expect(navigatorTile.visibility).toBe(2);
    expect(level(15, [])).toBe(8); // New pass after zooming out.
    act(() => viewer.emit('tile-load-failed', {
      tiledImage: viewer.image, tile: { bounds: { intersection: () => true } }, message: 'Image load failed.',
    }));
    expect(level(14, next)).toBe(8);
    expect(level(13, next)).toBe(8);
  });

  it('skips transient zoom levels and matches OSD pixel rounding at the destination', () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
    render(<CoordinateCanvas {...makeProps({ overviewUrl: '/slide-a/thumbnail' })} />);
    const viewer = osd.instances[0];
    Object.defineProperty(viewer.canvas.firstElementChild, 'naturalWidth', { value: 32 });
    act(() => viewer.emit('open'));
    viewer.viewport.getZoom.mockImplementation(current => current ? 8 : 1);
    Object.assign(viewer.image.source, { minLevel: 0, maxLevel: 17, getPixelRatio: (level: number) => ({ x: 2 ** (15 - level) }) });
    Object.assign(viewer.viewport, {
      deltaPixelsFromPointsNoRotate: (point: { x: number }, current: boolean) => ({
        x: point.x * (current ? 4 : .4999999999999999),
      }),
    });
    const best: object[] = [];
    const budgets = [17, 16, 15, 14, 13].map(level => {
      viewer.emit('update-level', { tiledImage: viewer.image, level, best });
      return (viewer.image as { maxTilesPerFrame?: number }).maxTilesPerFrame;
    });
    expect(budgets).toEqual([0, 0, 0, 8, 0]);

    viewer.viewport.getZoom.mockImplementation(current => current ? 1 : 8);
    const inside = { bounds: { intersection: () => ({}) } };
    best.push({ bounds: { intersection: () => null } }, inside);
    viewer.emit('update-level', { tiledImage: viewer.image, level: 13, best });
    expect(best).toEqual([inside]);
  });

  it.each([40, null])('zooms the live viewport to a native layer with objective %s', objective => {
    const host = render(<aside />).container;
    const props = makeProps({
      rows: [], slideControls: {
        host, name: 'slide.tif', metadataLoading: false, metadataError: null, retryMetadata: vi.fn(),
        metadata: { objective_power: objective, native_levels: [
          { level: 0, scale_x: 1, scale_y: 1, dimensions_px: [100, 80] },
          { level: 1, scale_x: 2.5, scale_y: 2.5, dimensions_px: [40, 32] },
        ] },
      },
    });
    const view = render(<CoordinateCanvas {...props} />);
    const instance = osd.instances[0];
    const level = within(host).getByRole('button', { name: /Level 1/ });
    expect(level).toBeDisabled();
    act(() => { instance.emit('open'); instance.emit('update-viewport'); });
    expect(instance.gestures.mouse.dragToPan).toBe(true);
    fireEvent.click(level);
    expect(instance.viewport.zoomTo).toHaveBeenCalledExactlyOnceWith(0.8);
    act(() => instance.emit('update-viewport'));
    expect(level).toHaveAttribute('aria-pressed', 'true');
    expect(within(host).getByTestId('slide-magnification')).toHaveTextContent(objective ? '16×' : '40%');
    expect(within(host).queryByRole('button', { name: /适应|放大 slide|缩小 slide/ })).toBeNull();
    const zoom = within(screen.getByRole('group', { name: 'WSI 缩放控制' }));
    fireEvent.click(zoom.getByRole('button', { name: '放大 WSI' }));
    fireEvent.click(zoom.getByRole('button', { name: '缩小 WSI' }));
    expect(instance.viewport.zoomBy.mock.calls).toEqual([[2], [.5]]);
    fireEvent.click(zoom.getByRole('button', { name: '适应全片' }));
    expect(instance.viewport.goHome).toHaveBeenCalledTimes(2);

    view.rerender(<CoordinateCanvas {...props} tool="roi" />);
    expect(instance.gestures.mouse.dragToPan).toBe(false);
    view.rerender(<CoordinateCanvas {...props} slideControls={undefined} />);
    expect(osd.create).toHaveBeenCalledOnce();
    expect(screen.getAllByRole('button', { name: /适应/ })).toHaveLength(1);
    expect(within(host).queryByRole('group', { name: '浏览原生金字塔层' })).toBeNull();
    expect(instance.viewport.minZoomLevel).toBe(0);
  });
  it('restores a cleared Slide view and clears the selected service cache on request', async () => {
    const host = render(<aside />).container;
    const clearCache = vi.fn().mockResolvedValue({ cleared: true, native_cleared: true });
    render(<ServiceContext.Provider value={{ api: { ...api, clearCache }, server: LOCAL_SERVER }}>
      <CoordinateCanvas {...makeProps({ slideControls: {
        host, name: 'slide.tif', metadataLoading: false, metadataError: null, retryMetadata: vi.fn(),
      } })} />
    </ServiceContext.Provider>);
    const original = osd.instances[0];
    act(() => original.emit('open'));
    fireEvent.click(within(host).getByRole('button', { name: '清空当前视图' }));
    expect(original.destroy).toHaveBeenCalledOnce();
    expect(screen.getByText('当前视图已清空')).toBeVisible();
    expect(osd.create).toHaveBeenCalledOnce();
    fireEvent.click(within(host).getByRole('button', { name: '重新加载' }));
    expect(osd.create).toHaveBeenCalledTimes(2);
    const resumed = osd.instances[1];
    act(() => resumed.emit('open'));
    expect(resumed.viewport.fitBounds).toHaveBeenCalledExactlyOnceWith(original.viewport.getBounds(), true);
    expect(clearCache).not.toHaveBeenCalled();
    fireEvent.click(within(host).getByRole('button', { name: '清理缓存' }));
    expect(resumed.destroy).toHaveBeenCalledOnce();
    expect(clearCache).toHaveBeenCalledOnce();
    await within(host).findByText(/图像缓存已清理/);
  });
  it('fits the full WSI on open, reuses the viewer, and only moves for explicit view requests', () => {
    const props = makeProps({ viewRequest: { kind: 'home' } }), view = render(<CoordinateCanvas {...props} />);
    const instance = osd.instances[0];
    act(() => {
      instance.emit('open');
      instance.emit('update-viewport');
    });
    instance.forceRedraw.mockClear();
    expect(instance.viewport.goHome).toHaveBeenCalledExactlyOnceWith(true);
    expect(instance.viewport.fitBounds).not.toHaveBeenCalled();
    const nextSelection = new Set(['new-collection']);
    view.rerender(<CoordinateCanvas {...props} rows={[makeRow('new-collection', 60, 4)]} selected={nextSelection} focus="new-collection" unselectedAlpha={0.8} backgroundAlpha={1} />);
    expect(osd.create).toHaveBeenCalledTimes(1);
    expect(instance.viewport.fitBounds).not.toHaveBeenCalled();
    expect(instance.viewport.goHome).toHaveBeenCalledOnce();
    expect(instance.forceRedraw).toHaveBeenCalled();
    act(() => instance.emit('update-viewport'));
    expect(drawing.render).toHaveBeenCalledTimes(2);
    expect(drawing.render).toHaveBeenLastCalledWith(expect.any(HTMLCanvasElement), expect.objectContaining({
      selected: nextSelection, focus: 'new-collection', unselectedAlpha: 0.8, backgroundAlpha: 1,
    }));
    expect(drawing.navigator).toHaveBeenCalledTimes(2);
    const locate = { kind: 'focus', patchId: 'second' } as const;
    view.rerender(<CoordinateCanvas {...props} focus="second" viewRequest={locate} />);
    expect(instance.viewport.fitBounds).toHaveBeenCalledExactlyOnceWith({ x: 12.5, y: -7.5, width: 25, height: 25 });
    view.rerender(<CoordinateCanvas {...props} focus="first" viewRequest={locate} />);
    expect(instance.viewport.fitBounds).toHaveBeenCalledOnce();
    view.rerender(<CoordinateCanvas {...props} viewRequest={{ kind: 'home' }} />);
    expect(instance.viewport.goHome).toHaveBeenCalledTimes(2);
    expect(osd.create).toHaveBeenCalledOnce();
    view.unmount();
    expect(instance.destroy).toHaveBeenCalledOnce();
    expect(osd.trackers[0].destroy).toHaveBeenCalledOnce();
    expect(window.requestAnimationFrame).not.toHaveBeenCalled();
  });
  it('waits for OSD to resize before fitting a reused viewer', async () => {
    const props = makeProps(), view = render(<CoordinateCanvas {...props} />), instance = osd.instances[0];
    act(() => instance.emit('open'));
    Object.defineProperty(instance.container, 'clientWidth', { value: 640 });
    view.rerender(<CoordinateCanvas {...props} viewRequest={{ kind: 'home' }} />);
    expect(instance.viewport.goHome).toHaveBeenCalledOnce();
    instance.containerSize = { x: 640, y: 400 };
    await act(async () => {
      instance.emit('update-viewport');
      expect(instance.viewport.goHome).toHaveBeenCalledOnce();
    });
    expect(instance.viewport.goHome).toHaveBeenCalledTimes(2);
    expect(instance.viewport.fitBounds).not.toHaveBeenCalled();
  });
  it('uses quick primary clicks for point selection with button and keyboard modifiers', () => {
    const props = makeProps(), view = render(<CoordinateCanvas {...props} />), instance = osd.instances[0];
    act(() => instance.emit('open'));
    const click = (keys: MouseEventInit = {}, quick = true) => act(() => instance.emit('canvas-click', eventAt(4, 4, {
      quick, originalEvent: new MouseEvent('pointerup', { button: 0, ...keys }),
    })));
    click({}, false);
    click({ button: 1 });
    expect(props.onPick).not.toHaveBeenCalled();
    click();
    expect(props.onPick).toHaveBeenLastCalledWith('first', { toggle: false, range: false });
    click({ shiftKey: true });
    expect(props.onPick).toHaveBeenLastCalledWith('first', { toggle: false, range: true });
    click({ metaKey: true });
    expect(props.onPick).toHaveBeenLastCalledWith('first', { toggle: true, range: false });
    click({ ctrlKey: true, shiftKey: true });
    expect(props.onPick).toHaveBeenLastCalledWith('first', { toggle: true, range: true });
    const onPick = vi.fn();
    view.rerender(<CoordinateCanvas {...props} onPick={onPick} multiSelect />);
    click({ shiftKey: true });
    expect(onPick).toHaveBeenCalledOnce();
    expect(onPick).toHaveBeenCalledWith('first', { toggle: true, range: true });
    expect(props.onBox).not.toHaveBeenCalled();
    expect(osd.create).toHaveBeenCalledTimes(1);
  });
  it('replaces by default, snapshots box modifiers at press, and clips level-0 ROIs', () => {
    const props = makeProps({ tool: 'box' }), view = render(<CoordinateCanvas {...props} />), instance = osd.instances[0];
    act(() => instance.emit('open'));
    const press = (keys: MouseEventInit = {}) => act(() => instance.emit('canvas-press', eventAt(5, 1, {
      originalEvent: new MouseEvent('pointerdown', { button: 0, ...keys }),
    })));
    const release = (keys: MouseEventInit = {}) => act(() => {
      instance.emit('canvas-drag', eventAt(21, 8));
      instance.emit('canvas-release', eventAt(21, 8, { originalEvent: new MouseEvent('pointerup', { button: 0, ...keys }) }));
    });
    press(); release({ shiftKey: true });
    expect(props.onBox).toHaveBeenLastCalledWith(['first', 'second'], false);
    for (const key of ['ctrlKey', 'metaKey', 'shiftKey']) {
      press({ [key]: true }); release();
      expect(props.onBox).toHaveBeenLastCalledWith(['first', 'second'], true);
    }
    view.rerender(<CoordinateCanvas {...props} multiSelect />);
    press();
    view.rerender(<CoordinateCanvas {...props} multiSelect={false} />);
    release();
    expect(props.onBox).toHaveBeenLastCalledWith(['first', 'second'], true);
    act(() => instance.emit('canvas-click', eventAt(4, 4, { quick: true })));
    expect(props.onPick).not.toHaveBeenCalled();
    view.rerender(<CoordinateCanvas {...props} tool="roi" />);
    act(() => {
      instance.emit('canvas-press', eventAt(-8.1, 2.7));
      instance.emit('canvas-drag', eventAt(110, 90.6));
      instance.emit('canvas-release', eventAt(110, 90.6));
    });
    expect(props.onRoi).toHaveBeenCalledWith({ x: 0, y: 3, width: 100, height: 88 });
  });
  it.each([
    ['point', false], ['box', false], ['add', false], ['roi', false], ['point', true],
  ] as const)('pans with the native middle button in %s (disabled %s), but blocks primary mouse panning', (tool, disabled) => {
    const props = makeProps({ tool, disabled });
    render(<CoordinateCanvas {...props} />);
    const instance = osd.instances[0], host = screen.getByTestId('coordinate-viewer');
    act(() => instance.emit('open'));
    instance.forceRedraw.mockClear();
    const captured = new Set<number>();
    instance.canvas.setPointerCapture = vi.fn(id => { captured.add(id); });
    instance.canvas.hasPointerCapture = id => captured.has(id);
    instance.canvas.releasePointerCapture = vi.fn(id => { captured.delete(id); });
    expect(osd.create).toHaveBeenCalledWith(expect.objectContaining({ gestureSettingsMouse: expect.objectContaining({ dragToPan: false }) }));
    const primary = pointer(instance.canvas, 'pointerdown', { button: 0, buttons: 1 });
    expect(primary.defaultPrevented).toBe(false);
    pointer(instance.canvas, 'pointermove', { buttons: 1, clientX: 35 });
    pointer(instance.canvas, 'pointerup', { button: 0 });
    const left = eventAt(40, 11, { pointerType: 'mouse', preventDefaultAction: false });
    act(() => instance.emit('canvas-drag', left));
    expect(left.preventDefaultAction).toBe(true);
    expect(instance.viewport.panBy).not.toHaveBeenCalled();

    const start = pointer(instance.canvas, 'pointerdown', { button: 1, buttons: 4, clientX: 10, clientY: 20 });
    expect(start.defaultPrevented).toBe(true);
    expect(instance.canvas.setPointerCapture).toHaveBeenCalledWith(4);
    expect(host).toHaveAttribute('data-panning', 'true');
    pointer(window, 'pointermove', { button: -1, buttons: 4, clientX: 35, clientY: 10 });
    expect(instance.viewport.deltaPointsFromPixels).toHaveBeenCalledWith(expect.objectContaining({ x: -25, y: 10 }), true);
    expect(instance.viewport.panBy).toHaveBeenCalledWith({ x: -0.25, y: 0.1 }, true);
    expect(instance.viewport.applyConstraints).toHaveBeenCalledWith(true);
    expect(instance.forceRedraw).toHaveBeenCalledOnce();
    pointer(window, 'pointerup', { button: 1 });
    expect(instance.canvas.releasePointerCapture).toHaveBeenCalledWith(4);
    expect(host).not.toHaveAttribute('data-panning');
    expect(props.onPick).not.toHaveBeenCalled();
    expect(props.onBox).not.toHaveBeenCalled();
    expect(props.onAdd).not.toHaveBeenCalled();
    expect(props.onRoi).not.toHaveBeenCalled();
  });
  it('suppresses middle defaults only on the image surface and releases cancelled gestures', () => {
    const view = render(<CoordinateCanvas {...makeProps()} />), instance = osd.instances[0];
    act(() => instance.emit('open'));
    for (const name of ['mousedown', 'auxclick']) {
      const middle = new MouseEvent(name, { button: 1, cancelable: true, bubbles: true });
      fireEvent(instance.navigator.element, middle);
      expect(middle.defaultPrevented).toBe(false);
      fireEvent(instance.canvas, middle);
      expect(middle.defaultPrevented).toBe(true);
    }
    const miniMapPress = pointer(instance.navigator.element, 'pointerdown', { button: 1, buttons: 4 });
    expect(miniMapPress.defaultPrevented).toBe(false);
    pointer(window, 'pointermove', { buttons: 4, clientX: 20 });
    expect(instance.viewport.panBy).not.toHaveBeenCalled();
    const host = screen.getByTestId('coordinate-viewer');
    for (const cancel of [
      () => pointer(window, 'pointercancel'),
      () => pointer(instance.canvas, 'lostpointercapture'),
      () => fireEvent.blur(window),
      () => pointer(window, 'pointermove', { buttons: 0 }),
      () => view.unmount(),
    ]) {
      pointer(instance.canvas, 'pointerdown', { button: 1, buttons: 4 });
      expect(host).toHaveAttribute('data-panning', 'true');
      cancel();
      expect(host).not.toHaveAttribute('data-panning');
      pointer(window, 'pointermove', { buttons: 4, clientX: 20 });
      expect(instance.viewport.panBy).not.toHaveBeenCalled();
    }
  });
  it('keeps touch navigation available while reserving box drags for selection', () => {
    const props = makeProps(), view = render(<CoordinateCanvas {...props} />), instance = osd.instances[0];
    act(() => instance.emit('open'));
    const touch = eventAt(12, 10, { pointerType: 'touch', preventDefaultAction: false });
    act(() => instance.emit('canvas-drag', touch));
    expect(touch.preventDefaultAction).toBe(false);
    view.rerender(<CoordinateCanvas {...props} tool="box" />);
    act(() => {
      instance.emit('canvas-press', eventAt(5, 1));
      instance.emit('canvas-drag', touch);
      instance.emit('canvas-pinch');
      instance.emit('canvas-release', eventAt(12, 10));
    });
    expect(touch.preventDefaultAction).toBe(true);
    expect(props.onBox).not.toHaveBeenCalled();
  });
  it('rejects out-of-bounds add windows and navigates stable source rows from the focused surface', () => {
    const props = makeProps({ tool: 'add', rows: [makeRow('second', 20, 7), makeRow('first', 0, 2)] });
    render(<CoordinateCanvas {...props} />);
    const instance = osd.instances[0]; act(() => instance.emit('open'));
    const status = screen.getByText(/已选 1 \/ 2 个 Patch/);
    expect(status).toHaveClass('coordinate-canvas-status');
    expect(screen.queryByText(/中键拖动平移/)).toBeNull();
    act(() => instance.emit('canvas-click', eventAt(96, 5, { quick: true })));
    expect(props.onAdd).not.toHaveBeenCalled();
    expect(screen.getByText(/无法新增/).closest('.coordinate-canvas-feedback')).toBeInTheDocument();
    expect(screen.getByText(/已选 1 \/ 2 个 Patch/)).toBe(status);
    act(() => instance.emit('canvas-click', eventAt(40.6, 5.1, { quick: true })));
    expect(props.onAdd).toHaveBeenCalledWith(41, 5);
    fireEvent.keyDown(screen.getByTestId('coordinate-viewer'), { key: 'ArrowRight', shiftKey: true });
    expect(props.onPick).toHaveBeenLastCalledWith('second', { toggle: false, range: true });
    fireEvent.keyDown(screen.getByTestId('coordinate-viewer'), { key: 'Home' });
    expect(props.onPick).toHaveBeenLastCalledWith('first', { toggle: false, range: false });
  });
  it('aligns the versioned overview and mask on the current OSD draw, with no independent frame', async () => {
    const fetchImage = vi.fn<typeof fetch>().mockImplementation(async () => new Response('pixels', {
      headers: { 'Content-Type': 'image/png' },
    }));
    vi.stubGlobal('fetch', fetchImage);
    const props = makeProps({ overviewUrl: '/slide-a/thumbnail?max_size=512' });
    const view = render(<CoordinateCanvas {...props} />), instance = osd.instances[0];
    const overview = instance.canvas.firstElementChild as HTMLImageElement;
    const overlayCanvas = view.container.querySelector('canvas.coordinate-overlay');
    await waitFor(() => expect(overview).toHaveAttribute('src', expect.stringMatching(/^blob:/)));
    const url = overview.src;
    expect(fetchImage).toHaveBeenCalledWith(props.overviewUrl, { cache: 'no-store', signal: expect.any(AbortSignal) });
    act(() => instance.emit('open'));
    instance.forceRedraw.mockClear();
    Object.defineProperty(overview, 'naturalWidth', { value: 32 });
    fireEvent.load(overview);
    expect(instance.forceRedraw).toHaveBeenCalledOnce();
    expect(overview).toHaveStyle({ visibility: 'hidden', pointerEvents: 'none', transitionProperty: 'none' });
    act(() => instance.emit('update-viewport'));
    expect(overview).toHaveStyle({ transform: 'translate(0%, 0%) scale(0.2, 0.2)', visibility: 'visible' });
    expect(drawing.render).toHaveBeenCalledTimes(1);

    instance.image.imageToViewportCoordinates.mockImplementation((x, y, current) => (
      current ? { x: x * 2 - 12.5, y: y * 2 + 5 } : { x, y }
    ));
    instance.viewport.pixelFromPoint.mockImplementation(({ x, y }, current) => current ? { x: x * 2, y: y * 2 } : { x, y });
    act(() => instance.emit('update-viewport'));
    expect(overview).toHaveStyle({ transform: 'translate(-5%, 2.5%) scale(0.8, 0.8)' });
    expect(drawing.render).toHaveBeenLastCalledWith(overlayCanvas, expect.objectContaining({
      projection: { x: -25, y: 10, scaleX: 4, scaleY: 4 }, cssWidth: 500, cssHeight: 400,
    }));
    expect(window.requestAnimationFrame).not.toHaveBeenCalled();
    expect(screen.getByTestId('coordinate-viewer')).toHaveAttribute('data-ready', 'false');

    // A newly drawn tile with the same projection does not invalidate masks or markers.
    act(() => instance.emit('update-viewport'));
    expect(drawing.render).toHaveBeenCalledTimes(2);
    expect(drawing.navigator).toHaveBeenCalledTimes(1);

    instance.containerSize = { x: 1000, y: 500 };
    vi.stubGlobal('devicePixelRatio', 2);
    act(() => instance.emit('update-viewport'));
    expect(overview).toHaveStyle({ transform: 'translate(-2.5%, 2%) scale(0.4, 0.64)' });
    expect(drawing.render).toHaveBeenCalledTimes(3);
    expect(drawing.render).toHaveBeenLastCalledWith(overlayCanvas, expect.objectContaining({ cssWidth: 1000, cssHeight: 500, dpr: 2 }));
    view.rerender(<CoordinateCanvas {...props} url="/slide-b/zoom.dzi" overviewUrl="/slide-b/thumbnail" />);
    expect(overview).not.toBeInTheDocument();
    expect(overview).not.toHaveAttribute('src');
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(url);
    expect(fetchImage.mock.calls[0][1]?.signal?.aborted).toBe(true);
    expect(fetchImage).toHaveBeenCalledWith('/slide-b/thumbnail', { cache: 'no-store', signal: expect.any(AbortSignal) });
  });
  it('releases the viewer only after a continuous background interval and restores the viewport', () => {
    vi.useFakeTimers();
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    const visibility = (value: boolean) => {
      hidden.mockReturnValue(value);
      fireEvent(document, new Event('visibilitychange'));
    };
    const props = makeProps(), view = render(<CoordinateCanvas {...props} />), original = osd.instances[0];
    act(() => original.emit('open'));
    view.rerender(<CoordinateCanvas {...props} viewRequest={{ kind: 'focus', patchId: 'first' }} />);
    expect(original.viewport.fitBounds).toHaveBeenCalledOnce();
    const bounds = original.viewport.getBounds();
    visibility(true);
    act(() => vi.advanceTimersByTime(59_999));
    visibility(false);
    act(() => vi.advanceTimersByTime(1));
    expect(original.destroy).not.toHaveBeenCalled();
    visibility(true);
    act(() => vi.advanceTimersByTime(60_000));
    expect(original.destroy).toHaveBeenCalledOnce();
    expect(osd.create).toHaveBeenCalledTimes(1);
    expect(view.container.querySelector('canvas.coordinate-overlay')?.getAttribute('width')).toBe('1');
    visibility(false);
    const resumed = osd.instances[1];
    act(() => resumed.emit('open'));
    expect(resumed.viewport.fitBounds).toHaveBeenCalledExactlyOnceWith(bounds, true);
    expect(resumed.viewport.goHome).not.toHaveBeenCalled();
  });
  it('releases resources immediately on pagehide and starts only one viewer after pageshow', () => {
    const view = render(<CoordinateCanvas {...makeProps()} />), original = osd.instances[0];
    act(() => {
      original.emit('open');
      original.emit('update-viewport');
    });
    act(() => {
      window.dispatchEvent(new Event('pagehide'));
      expect(original.destroy).toHaveBeenCalledOnce();
      expect(drawing.dispose).toHaveBeenCalledOnce();
      window.dispatchEvent(new Event('pageshow'));
    });
    expect(osd.create).toHaveBeenCalledTimes(2);
    expect(original.destroy).toHaveBeenCalledOnce();
    view.unmount();
    expect(osd.instances[1].destroy).toHaveBeenCalledOnce();
  });
  it('recreates the viewer and its tile lifetime on same-URL service profile changes', () => {
    const props = makeProps(), first = { ...LOCAL_SERVER, service_id: 'first' }, next = { ...first, service_id: 'next' };
    const app = (server: typeof first) => <ServiceContext.Provider value={{ api, server }}><CoordinateCanvas {...props} /></ServiceContext.Provider>;
    const view = render(app(first)), old = osd.instances[0];
    act(() => old.emit('open'));
    view.rerender(app({ ...first, name: 'renamed' }));
    expect(osd.create).toHaveBeenCalledTimes(1);
    view.rerender(app(next));
    expect(osd.create).toHaveBeenCalledTimes(2);
    expect(old.destroy).toHaveBeenCalledOnce();
    act(() => old.emit('open-failed', { message: 'stale profile' }));
    expect(screen.queryByText(/stale profile/)).not.toBeInTheDocument();
  });
  it('keeps loading quiet after the first WSI tile and reports failures that exhaust retries', () => {
    render(<CoordinateCanvas {...makeProps()} />);
    const instance = osd.instances[0], tile = { bounds: { intersection: () => true } };
    const loadingStatus = () => screen.queryByRole('status', { name: 'WSI 图像加载状态' });
    expect(loadingStatus()).toHaveTextContent('读取 WSI…');
    act(() => {
      instance.emit('open');
      instance.emit('tile-loaded', { tile: { loaded: true, beingDrawn: true, opacity: 1 }, tiledImage: instance.image });
      instance.emit('update-viewport');
    });
    expect(loadingStatus()).not.toBeInTheDocument();
    // Zooming requests new tiles even after the first frame is ready.
    vi.spyOn(instance.image, 'getFullyLoaded').mockReturnValue(false);
    act(() => instance.emit('update-viewport'));
    expect(loadingStatus()).not.toBeInTheDocument();
    const fail = (message: string) => act(() => {
      instance.emit('tile-load-failed', { tile, tiledImage: instance.image, message });
      instance.emit('update-viewport');
    });
    fail('AbortError');
    fail('Image load failed.'); fail('Image load failed.');
    expect(loadingStatus()).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    fail('Image load failed.');
    expect(screen.getByRole('alert')).toHaveTextContent('WSI 图像块读取失败');
    fireEvent.click(screen.getByRole('button', { name: '重试 WSI' }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(loadingStatus()).toHaveTextContent('读取 WSI…');
    expect(instance.destroy).toHaveBeenCalledOnce();
    expect(osd.create).toHaveBeenCalledTimes(2);
  });
  it('restores error and fallback loading when an offscreen failure returns', () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
    render(<CoordinateCanvas {...makeProps({ overviewUrl: '/slide-a/thumbnail' })} />);
    const viewer = osd.instances[0], tiledImage = viewer.image;
    Object.defineProperty(viewer.canvas.firstElementChild, 'naturalWidth', { value: 32 });
    let visible = false;
    const tile = { bounds: { intersection: () => visible }, exists: false };
    act(() => {
      viewer.emit('open');
      for (let i = 0; i < 3; i++) viewer.emit('tile-load-failed', { tiledImage, tile, message: 'Image load failed.' });
      viewer.emit('update-viewport');
    });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    visible = true;
    act(() => {
      const best: object[] = [];
      viewer.emit('update-level', { tiledImage, level: 16, best });
      viewer.emit('update-tile', { tiledImage, tile });
      viewer.emit('update-level', { tiledImage, level: 15, best });
      viewer.emit('update-viewport');
    });
    expect(screen.getByRole('alert')).toHaveTextContent('WSI 图像块读取失败');
    expect(tiledImage).toMatchObject({ maxTilesPerFrame: 8 });
    visible = false;
    act(() => viewer.emit('update-viewport'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('ignores old viewer callbacks after switching URL', () => {
    const props = makeProps(), view = render(<CoordinateCanvas {...props} />), old = osd.instances[0];
    act(() => old.emit('open'));
    view.rerender(<CoordinateCanvas {...props} url="/slide-b/zoom.dzi" />);
    act(() => {
      old.emit('open-failed', { message: 'stale error' });
      old.emit('canvas-click', eventAt(2, 2, { quick: true }));
    });
    expect(props.onPick).not.toHaveBeenCalled();
    expect(screen.queryByText(/stale error/)).not.toBeInTheDocument();
    expect(osd.create).toHaveBeenCalledTimes(2);
    expect(old.destroy).toHaveBeenCalledOnce();
  });
});
