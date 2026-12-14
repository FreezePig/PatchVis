import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import OpenSeadragon from 'openseadragon';
import { errorMessage, imageBlob } from '../api/client';
import type { CoordinateRow } from '../api/coordinates';
import { isDesktopSource, useServiceContext } from '../api/service-context';
import { cachePlan, readMode, saveMode } from '../rendering/tile-policy';
import { startWarmup } from '../rendering/tile-warmup';
import type { Resource } from '../api/types';
import { prioritizeVisibleTiles, retainCoordinateTiles } from '../rendering/coordinate-tiles';
import { imageZoomForMagnification, maximumMagnification, MIN_MAGNIFICATION, nativeLevelZoom, objectivePower } from '../rendering/magnification';
import {
  addWindowAt, clippedRoundedRoi, coordinatesInBox, createCoordinateLayout,
  createCoordinateOverlayRenderer, describeCoordinate, drawCoordinateNavigator,
  pickCoordinate, rectFromPoints,
  type BackgroundMode, type CoordinatePoint, type CoordinatePreview,
  type CoordinateProjection, type UnselectedMode,
} from '../rendering/coordinate-overlay';
import { SlideControls } from './SlideControls';

interface SlideControlsPlacement {
  host: HTMLElement | null;
  name: string;
  metadata?: Resource['metadata'];
  metadataLoading: boolean;
  metadataError: string | null;
  retryMetadata: () => void;
}

export type CoordinateViewRequest = { kind: 'home' } | { kind: 'focus'; patchId: string };

export interface CoordinateCanvasProps {
  heading?: ReactNode;
  children?: ReactNode;
  url: string | null;
  width: number;
  height: number;
  rows: CoordinateRow[];
  windowSize: number;
  selected: Set<string>;
  focus: string | null;
  viewRequest: CoordinateViewRequest | null;
  unselectedMode: UnselectedMode;
  unselectedAlpha: number;
  backgroundMode: BackgroundMode;
  backgroundAlpha: number;
  tool: 'point' | 'box' | 'add' | 'roi';
  multiSelect?: boolean;
  overviewUrl?: string;
  slideControls?: SlideControlsPlacement;
  disabled?: boolean;
  roi?: { x: number; y: number; width: number; height: number } | null;
  onPick: (id: string, modifiers: { toggle: boolean; range: boolean }) => void;
  onBox: (ids: string[], additive: boolean) => void;
  onAdd: (x: number, y: number) => void;
  onRoi: (rect: { x: number; y: number; width: number; height: number }) => void;
}

const BACKGROUND_RELEASE_MS = 60_000;
const MIN_ZOOM_IMAGE_RATIO = 0.5;
const MAX_ZOOM_PIXEL_RATIO = 4;
// OSD may keep extra decoded tiles while they are participating in a draw.
// These are target counts. The separate compressed cache has hard limits.
const loadingOptions = {
  imageLoaderLimit: 8, maxTilesPerFrame: 8,
  immediateRender: true, blendTime: 0, minPixelRatio: 0.5,
  timeout: 30000, tileRetryMax: 2, tileRetryDelay: 500,
} satisfies OpenSeadragon.Options & { maxTilesPerFrame: number; tileRetryMax: number; tileRetryDelay: number };
type NavigatorWithLoader = OpenSeadragon.Navigator & {
  imageLoader: { jobLimit: number; timeout: number; tileRetryMax: number; tileRetryDelay: number };
  tileCache: OpenSeadragon.TileCache;
};
type Drag = { start: CoordinatePoint; last: CoordinatePoint; screen: CoordinatePoint; kind: 'box' | 'roi'; additive: boolean; moved: boolean; pointerId?: number };
const initialLoading = '读取 WSI…';
function modifiers(event: Event, multiSelect?: boolean): { toggle: boolean; range: boolean } {
  const source = event as MouseEvent;
  return { toggle: !!(source.ctrlKey || source.metaKey || multiSelect), range: !!source.shiftKey };
}
function primary(event: Event): boolean { return !('button' in event) || (event as MouseEvent).button === 0; }
interface CoordinateLayerFrame {
  projection: CoordinateProjection;
  imageSize: OpenSeadragon.Point;
  cssWidth: number;
  cssHeight: number;
  dpr: number;
}

function layerFrame(viewer: OpenSeadragon.Viewer): CoordinateLayerFrame | null {
  if (!viewer.world.getItemCount()) return null;
  const { viewport } = viewer, image = viewer.world.getItemAt(0);
  const imageSize = image.getContentSize();
  const { x: cssWidth, y: cssHeight } = viewport.getContainerSize();
  if (imageSize.x <= 0 || imageSize.y <= 0 || cssWidth <= 0 || cssHeight <= 0) return null;
  const origin = viewport.pixelFromPoint(image.imageToViewportCoordinates(0, 0, true), true);
  const corner = viewport.pixelFromPoint(image.imageToViewportCoordinates(imageSize.x, imageSize.y, true), true);
  const projection = { x: origin.x, y: origin.y, scaleX: (corner.x - origin.x) / imageSize.x, scaleY: (corner.y - origin.y) / imageSize.y };
  // Like the OSD drawer, keep at least one backing pixel per CSS pixel.
  return { projection, imageSize, cssWidth, cssHeight, dpr: Math.max(1, window.devicePixelRatio || 1) };
}

function sameFrame(previous: CoordinateLayerFrame | undefined, next: CoordinateLayerFrame): boolean {
  if (!previous) return false;
  const a = previous.projection, b = next.projection;
  return a.x === b.x && a.y === b.y && a.scaleX === b.scaleX && a.scaleY === b.scaleY
    && previous.imageSize.x === next.imageSize.x && previous.imageSize.y === next.imageSize.y
    && previous.cssWidth === next.cssWidth && previous.cssHeight === next.cssHeight && previous.dpr === next.dpr;
}

/** Shared WSI canvas. All collection, selection and edit state belongs to the caller. */
export function CoordinateCanvas(props: CoordinateCanvasProps) {
  const { url, overviewUrl, rows, width, height, windowSize, selected, focus, viewRequest, tool, disabled } = props;
  const { api, server } = useServiceContext();
  const [cacheMode, setCacheMode] = useState(readMode);
  const remote = !isDesktopSource(server);
  const plan = useMemo(() => cachePlan(cacheMode, navigator as Navigator & { deviceMemory?: number }, remote), [cacheMode, remote]);
  const host = useRef<HTMLDivElement>(null), canvas = useRef<HTMLCanvasElement>(null);
  const viewer = useRef<OpenSeadragon.Viewer | null>(null);
  const current = useRef(props); current.current = props;
  const layout = useMemo(() => createCoordinateLayout(rows, windowSize, width, height), [rows, windowSize, width, height]);
  const currentLayout = useRef(layout); currentLayout.current = layout;
  const redraw = useRef<(() => void) | null>(null), updateView = useRef<(() => void) | null>(null);
  const appliedViewRequest = useRef<CoordinateViewRequest | null>(null);
  const cancelGesture = useRef<(() => void) | null>(null);
  const suspendViewer = useRef<(() => void) | null>(null);
  const savedViewport = useRef<{ key: string; bounds: OpenSeadragon.Rect } | null>(null);
  const [viewerRun, setViewerRun] = useState<number | null>(0);
  const [attempt, setAttempt] = useState(0), [loading, setLoading] = useState<string | null>(url ? initialLoading : null);
  const viewerKey = JSON.stringify([url, overviewUrl, api.base, server.server_id, server.service_id, server.endpoint]);
  const currentViewerKey = useRef(viewerKey); currentViewerKey.current = viewerKey;
  const [error, setError] = useState<string | null>(null), [ready, setReady] = useState(false);
  const [openedKey, setOpenedKey] = useState<string | null>(null), [imageZoom, setImageZoom] = useState<number | null>(null);
  const [pausedKey, setPausedKey] = useState<string | null>(null);
  const [manualPower, setManualPower] = useState<{ key: string; value: number } | null>(null);
  const [viewFeedback, setViewFeedback] = useState<{ key: string; message?: string; error?: string } | null>(null);
  const [clearingCache, setClearingCache] = useState(false), cacheLock = useRef(false);
  const { slideControls } = props;
  const browsing = !!slideControls;
  const paused = browsing && pausedKey === viewerKey;
  const opened = openedKey === viewerKey && !paused && viewerRun !== null;
  const manual = manualPower?.key === viewerKey ? manualPower.value : null;
  const power = manual ?? objectivePower(slideControls?.metadata?.objective_power);
  const nativeLevels = slideControls?.metadata?.native_levels;
  const coarsestZoom = useMemo(() => (nativeLevels ?? []).reduce((minimum, level) => (
    Math.min(minimum, nativeLevelZoom(level) ?? Infinity)
  ), Infinity), [nativeLevels]);
  const minImageZoom = browsing ? Math.min(coarsestZoom, power ? MIN_MAGNIFICATION / power : Infinity) : Infinity;
  const maxImageZoom = browsing && power ? maximumMagnification(power) / power : MAX_ZOOM_PIXEL_RATIO;
  const slidePan = browsing && (tool !== 'roi' || !!disabled);
  const browseSettings = useRef({ slidePan, minImageZoom, maxImageZoom });
  browseSettings.current = { slidePan, minImageZoom, maxImageZoom };
  const configureBrowsing = useRef<(() => void) | null>(null);
  const [hovered, setHovered] = useState<string | null>(null), [interaction, setInteraction] = useState<string | null>(null);
  const statusId = useId(), tooltipId = useId();
  const focused = focus ? layout.byId.get(focus) : null;
  const hoveredEntry = hovered ? layout.byId.get(hovered) : null;
  const selectedCount = layout.entries.reduce((count, entry) => count + Number(selected.has(entry.row.patch_id)), 0);
  const warningCount = layout.entries.reduce((count, entry) => count + Number(!!entry.warning), 0);

  useEffect(() => {
    redraw.current?.(); updateView.current?.();
  }, [layout, selected, focus, viewRequest, browsing, props.unselectedMode, props.unselectedAlpha, props.backgroundMode, props.backgroundAlpha, props.roi]);
  useEffect(() => { cancelGesture.current?.(); }, [tool, disabled, layout]);
  useEffect(() => { configureBrowsing.current?.(); }, [slidePan, minImageZoom, maxImageZoom]);
  useEffect(() => { setPausedKey(null); }, [viewerKey, browsing]);

  useEffect(() => {
    let backgroundTimer: number | undefined;
    let run = 0, suspended = false;
    const suspend = () => {
      window.clearTimeout(backgroundTimer);
      if (suspended) return;
      suspended = true;
      // pagehide can freeze the page before React runs an effect cleanup.
      suspendViewer.current?.();
      setViewerRun(null);
    };
    const syncVisibility = () => {
      window.clearTimeout(backgroundTimer);
      if (document.hidden) {
        if (!suspended) backgroundTimer = window.setTimeout(suspend, BACKGROUND_RELEASE_MS);
      } else if (suspended) {
        suspended = false;
        setViewerRun(++run);
      }
    };
    document.addEventListener('visibilitychange', syncVisibility);
    window.addEventListener('pagehide', suspend);
    window.addEventListener('pageshow', syncVisibility);
    syncVisibility();
    return () => {
      window.clearTimeout(backgroundTimer);
      document.removeEventListener('visibilitychange', syncVisibility);
      window.removeEventListener('pagehide', suspend);
      window.removeEventListener('pageshow', syncVisibility);
    };
  }, []);

  useEffect(() => {
    setLoading(url && !paused && viewerRun !== null ? initialLoading : null);
    setError(null); setReady(false); setOpenedKey(null); setImageZoom(null); setHovered(null); setInteraction(null);
    // Also remove the previous collection's drawn masks when the WSI is cleared.
    const previousCanvas = canvas.current;
    if (previousCanvas) previousCanvas.width = previousCanvas.width;
    if (viewerRun === null || paused || !url || !host.current || !canvas.current) return;
    const element = host.current, overlayCanvas = canvas.current;
    const instance = OpenSeadragon({
      ...loadingOptions, maxImageCacheCount: plan.tileCount, element, tileSources: url, showNavigationControl: false,
      showNavigator: true, navigatorPosition: 'BOTTOM_RIGHT', navigatorSizeRatio: 0.2, navigatorAutoFade: false,
      animationTime: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 0.25,
      visibilityRatio: 0.8, constrainDuringPan: true, maxZoomPixelRatio: MAX_ZOOM_PIXEL_RATIO,
      minZoomImageRatio: MIN_ZOOM_IMAGE_RATIO, crossOriginPolicy: false,
      gestureSettingsMouse: { clickToZoom: false, dblClickToZoom: true, dragToPan: false },
      gestureSettingsTouch: { clickToZoom: false, dblClickToZoom: true },
      gestureSettingsPen: { clickToZoom: false, dblClickToZoom: true, dragToPan: false },
    });
    viewer.current = instance;
    const surface = instance.canvas;
    const overview = overviewUrl ? new Image() : null;
    const overviewRequest = overview ? new AbortController() : null;
    let overviewObjectUrl: string | undefined;
    if (overview) {
      overview.alt = '';
      overview.className = 'coordinate-overview';
      overview.setAttribute('aria-hidden', 'true');
      Object.assign(overview.style, {
        position: 'absolute', inset: '0', width: '100%', height: '100%',
        transformOrigin: '0 0', transitionProperty: 'none', pointerEvents: 'none', visibility: 'hidden',
      });
      // OSD clears unpainted pixels to transparent in both its Canvas and WebGL
      // drawers. Keep this thumbnail underneath, outside OSD's world and cache.
      surface.prepend(overview);
    }
    const navigator = instance.navigator as NavigatorWithLoader;
    Object.assign(navigator.imageLoader, { jobLimit: 1, timeout: loadingOptions.timeout, tileRetryMax: loadingOptions.tileRetryMax, tileRetryDelay: loadingOptions.tileRetryDelay });
    navigator.tileCache = new OpenSeadragon.TileCache({ maxImageCacheCount: 24 });
    const navigatorElement = navigator.element as HTMLElement;
    navigatorElement.setAttribute('aria-label', 'WSI 小地图：视口与选中 Patch');
    navigatorElement.style.zIndex = '2';
    const navigatorWrapper = navigatorElement.parentElement;
    if (navigatorWrapper) { navigatorWrapper.style.position = 'relative'; navigatorWrapper.style.zIndex = '2'; }
    const navigatorCanvas = document.createElement('canvas');
    navigatorCanvas.className = 'coordinate-navigator-overlay';
    navigatorCanvas.setAttribute('aria-hidden', 'true');
    Object.assign(navigatorCanvas.style, { position: 'absolute', inset: '0', width: '100%', height: '100%', pointerEvents: 'none', zIndex: '2' });
    navigatorElement.appendChild(navigatorCanvas);
    // The built-in viewport box stays above our markers and remains OSD-owned.
    const viewportBox = navigatorElement.querySelector<HTMLElement>('.displayregioncontainer');
    if (viewportBox) { viewportBox.style.position = 'absolute'; viewportBox.style.inset = '0'; viewportBox.style.zIndex = '3'; }

    let active = true, isOpen = false, hasPreview = false;
    let disposeTiles: ReturnType<typeof retainCoordinateTiles> | undefined;
    let warmup: ReturnType<typeof startWarmup>, level = -1;
    let loadingStatus: string | null = initialLoading, tileError = false;
    let preview: CoordinatePreview | null = null, drag: Drag | null = null;
    let middlePan: { id: number; x: number; y: number } | null = null;
    let renderer: ReturnType<typeof createCoordinateOverlayRenderer> | null = null;
    let lastOverview: CoordinateLayerFrame | undefined;
    let lastOverlay: CoordinateLayerFrame | undefined;
    let lastNavigator: { frame: CoordinateLayerFrame; layout: typeof layout; selected: Set<string> } | undefined;
    let overlayDirty = true, overlayFailed = false, dprQuery: MediaQueryList | null = null;
    const previewTiles = new Set<OpenSeadragon.Tile>();
    const failureCounts = new WeakMap<OpenSeadragon.Tile, number>(), failures = new Map<OpenSeadragon.Tile, number>();
    const valid = () => active && viewer.current === instance && currentViewerKey.current === viewerKey;
    const isMain = (image: OpenSeadragon.TiledImage) => instance.world.getItemCount() > 0 && image === instance.world.getItemAt(0);
    const inView = (tile: OpenSeadragon.Tile) => !!tile.bounds.intersection(instance.viewport.getBounds(true));
    const showLoading = (next: string | null) => { if (loadingStatus !== next) { loadingStatus = next; setLoading(next); } };
    const imagePoint = (point: CoordinatePoint) => instance.world.getItemAt(0).viewerElementToImageCoordinates(new OpenSeadragon.Point(point.x, point.y));
    const setHover = (id: string | null) => setHovered(previous => previous === id ? previous : id);
    const editingTool = () => current.current.disabled ? null : current.current.tool;
    const browseTouch = () => !editingTool() || editingTool() === 'point';
    const canPan = (pointerType: string) => pointerType === 'touch' ? browseTouch() : browseSettings.current.slidePan;
    const configure = () => {
      if (!valid() || !isOpen) return;
      const { slidePan, minImageZoom, maxImageZoom } = browseSettings.current;
      instance.gestureSettingsByDeviceType('mouse').dragToPan = slidePan;
      instance.gestureSettingsByDeviceType('pen').dragToPan = slidePan;
      const viewport = instance.viewport as OpenSeadragon.Viewport & { minZoomLevel: number; maxZoomPixelRatio: number };
      viewport.minZoomLevel = Number.isFinite(minImageZoom)
        ? Math.min(viewport.getHomeZoom() * MIN_ZOOM_IMAGE_RATIO, viewport.imageToViewportZoom(minImageZoom))
        : 0;
      viewport.maxZoomPixelRatio = maxImageZoom;
    };
    configureBrowsing.current = configure;
    const requestDraw = () => { if (valid() && isOpen) instance.forceRedraw(); };
    const requestNavigatorDraw = () => { if (valid() && isOpen) navigator.forceRedraw(); };
    const invalidateOverlay = () => { overlayDirty = true; requestDraw(); };
    if (overview && overviewUrl && overviewRequest) {
      overview.onload = requestDraw;
      void imageBlob(overviewUrl, overviewRequest.signal, 'no-store').then(blob => {
        if (!valid() || overviewRequest.signal.aborted) return;
        overviewObjectUrl = URL.createObjectURL(blob);
        overview.src = overviewObjectUrl;
      }).catch(() => { /* The tile surface handles load errors and retry. */ });
    }
    const reportOverlayError = (failure: unknown) => {
      overlayFailed = true;
      setError(failure instanceof Error ? failure.message : '坐标图层绘制失败');
    };
    const drawNavigator = () => {
      if (!valid() || !isOpen || overlayFailed) return;
      const frame = layerFrame(navigator);
      if (!frame) return;
      const model = currentLayout.current, { selected } = current.current;
      if (lastNavigator?.layout === model && lastNavigator.selected === selected && sameFrame(lastNavigator.frame, frame)) return;
      const { projection, cssWidth, cssHeight, dpr } = frame;
      try {
        drawCoordinateNavigator(navigatorCanvas, model, selected, projection, cssWidth, cssHeight, dpr);
        lastNavigator = { frame, layout: model, selected };
      } catch (failure) {
        reportOverlayError(failure);
      }
    };
    let reportedZoom: number | null = null;
    const drawLayers = () => {
      const frame = layerFrame(instance);
      if (!frame) return;
      const { projection, imageSize, cssWidth, cssHeight, dpr } = frame;
      if (current.current.slideControls) {
        const viewport = instance.viewport;
        const zoom = viewport.viewportToImageZoom(viewport.getZoom(true));
        if (zoom !== reportedZoom) { reportedZoom = zoom; setImageZoom(zoom); }
      }
      if (overview?.naturalWidth && !sameFrame(lastOverview, frame)) {
        // The thumbnail fills the container before this transform, so it
        // stretches with both canvases if the container resizes between draws.
        const translateX = 100 * projection.x / cssWidth;
        const translateY = 100 * projection.y / cssHeight;
        const scaleX = imageSize.x * projection.scaleX / cssWidth;
        const scaleY = imageSize.y * projection.scaleY / cssHeight;
        overview.style.transform = `translate(${translateX}%, ${translateY}%) scale(${scaleX}, ${scaleY})`;
        overview.style.visibility = 'visible';
        lastOverview = frame;
      }
      if (overlayFailed) return;
      const latest = current.current, model = currentLayout.current;
      if (overlayDirty || !sameFrame(lastOverlay, frame)) {
        try {
          renderer ??= createCoordinateOverlayRenderer();
          renderer.render(overlayCanvas, {
            layout: model, selected: latest.selected, focus: latest.focus, projection, cssWidth, cssHeight, dpr,
            unselectedMode: latest.unselectedMode, unselectedAlpha: latest.unselectedAlpha,
            backgroundMode: latest.backgroundMode, backgroundAlpha: latest.backgroundAlpha,
            preview: preview ?? (latest.roi ? { kind: 'roi', rect: latest.roi } : null),
          });
          lastOverlay = frame;
          overlayDirty = false;
        } catch (failure) {
          reportOverlayError(failure);
        }
      }
      // Panning and zooming the main viewer only moves the navigator's viewport box.
      if (lastNavigator?.layout !== model || lastNavigator.selected !== latest.selected) drawNavigator();
    };
    const pendingView = () => current.current.viewRequest !== appliedViewRequest.current ? current.current.viewRequest : null;
    const applyRequestedView = () => {
      if (!valid() || !isOpen || !instance.world.getItemCount()) return;
      const request = pendingView();
      if (!request) return;
      const viewport = instance.viewport;
      const size = viewport.getContainerSize();
      // A mode change can resize the rail and the viewer together. Wait for OSD
      // to adopt the new container size before calculating a full-slide fit.
      const { clientWidth, clientHeight } = instance.container;
      if ((clientWidth && size.x !== clientWidth) || (clientHeight && size.y !== clientHeight)) return;
      if (request.kind === 'home') {
        viewport.goHome(true);
      } else {
        const entry = currentLayout.current.byId.get(request.patchId), rect = entry?.clipped ?? entry?.rect;
        if (!rect) return;
        const padding = Math.max(rect.width, rect.height) * 0.75;
        const bounds = instance.world.getItemAt(0).imageToViewportRectangle(rect.x - padding, rect.y - padding, rect.width + padding * 2, rect.height + padding * 2);
        viewport.fitBounds(bounds);
      }
      appliedViewRequest.current = request;
      requestDraw();
    };
    const clearGesture = () => { drag = null; preview = null; setInteraction(null); invalidateOverlay(); };
    redraw.current = invalidateOverlay; updateView.current = applyRequestedView; cancelGesture.current = clearGesture;
    // The primary mouse button belongs to the active tool. OSD's quick-click
    // check distinguishes taps from drags while it continues to own wheel/pinch.
    instance.addHandler('canvas-click', event => {
      event.preventDefaultAction = true;
      if (!valid() || !isOpen || !event.quick || !primary(event.originalEvent) || !editingTool()) return;
      const latest = current.current, point = imagePoint(event.position);
      element.focus({ preventScroll: true });
      if (latest.tool === 'point') {
        const hit = pickCoordinate(currentLayout.current, point, latest.selected);
        if (hit) latest.onPick(hit.row.patch_id, modifiers(event.originalEvent, latest.multiSelect));
      } else if (latest.tool === 'add') {
        const candidate = addWindowAt(point, latest.windowSize, latest.width, latest.height);
        preview = { kind: 'add', rect: candidate.rect, invalid: !candidate.valid };
        if (!candidate.valid) setInteraction('无法新增：标准窗口超出 WSI 边界，请移动左上角。');
        else { setInteraction(`新增左上角：(${candidate.rect.x}, ${candidate.rect.y})`); latest.onAdd(candidate.rect.x, candidate.rect.y); }
        invalidateOverlay();
      }
    });
    instance.addHandler('canvas-double-click', event => {
      if (!browseTouch() || (editingTool() === 'point' && current.current.multiSelect)) event.preventDefaultAction = true;
    });
    instance.addHandler('canvas-press', event => {
      if (!valid() || !isOpen || !primary(event.originalEvent)) return;
      const kind = editingTool();
      if (kind !== 'box' && kind !== 'roi') return;
      const point = imagePoint(event.position), keys = modifiers(event.originalEvent, current.current.multiSelect);
      drag = {
        start: point, last: point, screen: event.position, kind, additive: keys.toggle || keys.range, moved: false,
        pointerId: (event.originalEvent as PointerEvent).pointerId,
      };
      preview = { kind, rect: rectFromPoints(point, point) };
      element.focus({ preventScroll: true }); invalidateOverlay();
    });
    instance.addHandler('canvas-drag', event => {
      if (canPan(event.pointerType)) return;
      event.preventDefaultAction = true;
      if (!valid() || !isOpen || !drag || drag.kind !== editingTool()) return;
      drag.last = imagePoint(event.position);
      drag.moved ||= Math.hypot(event.position.x - drag.screen.x, event.position.y - drag.screen.y) >= 3;
      const rect = rectFromPoints(drag.start, drag.last);
      preview = { kind: drag.kind, rect };
      setInteraction(`${drag.kind === 'roi' ? 'ROI' : '框选'}：(${Math.round(rect.x)}, ${Math.round(rect.y)}) · ${Math.round(rect.width)} × ${Math.round(rect.height)} level-0 px`);
      invalidateOverlay();
    });
    instance.addHandler('canvas-drag-end', event => {
      if (!canPan(event.pointerType)) event.preventDefaultAction = true;
    });
    instance.addHandler('canvas-pinch', () => { if (drag) clearGesture(); });
    instance.addHandler('canvas-release', event => {
      if (!valid() || !isOpen || !drag || !primary(event.originalEvent)) return;
      const completed = drag; drag = null;
      if (completed.kind !== editingTool() || !completed.moved) { preview = null; invalidateOverlay(); return; }
      const rect = rectFromPoints(completed.start, imagePoint(event.position));
      if (completed.kind === 'box') {
        preview = null;
        const ids = coordinatesInBox(currentLayout.current, rect);
        setInteraction(`框选相交 Patch：${ids.length} 个${completed.additive ? '，累加选择' : ''}`);
        current.current.onBox(ids, completed.additive);
      } else {
        const roi = clippedRoundedRoi(rect, current.current.width, current.current.height);
        if (roi) {
          preview = { kind: 'roi', rect: roi };
          setInteraction(`ROI：(${roi.x}, ${roi.y}) · ${roi.width} × ${roi.height} level-0 px`);
          current.current.onRoi(roi);
        } else { preview = null; setInteraction('ROI 无有效面积，请在 WSI 内拖动。'); }
      }
      invalidateOverlay();
    });
    const tracker = new OpenSeadragon.MouseTracker({
      element: surface,
      moveHandler: event => {
        if (!valid() || !isOpen || middlePan || !instance.world.getItemCount()) return;
        const pointer = event as OpenSeadragon.PointerMouseTrackerEvent;
        if (!pointer.position) return;
        const point = imagePoint(pointer.position), latest = current.current;
        const hit = pickCoordinate(currentLayout.current, point, latest.selected);
        setHover(hit?.row.patch_id ?? null);
        if (editingTool() === 'add' && !drag) {
          const candidate = addWindowAt(point, latest.windowSize, latest.width, latest.height);
          preview = { kind: 'add', rect: candidate.rect, invalid: !candidate.valid }; invalidateOverlay();
        }
      },
      leaveHandler: () => {
        if (!valid()) return;
        setHover(null);
        if (!drag && preview?.kind === 'add') { preview = null; invalidateOverlay(); }
      },
    });
    tracker.setTracking(true);
    const stopMiddlePan = () => {
      if (!middlePan) return;
      const { id } = middlePan;
      middlePan = null;
      delete element.dataset.panning;
      surface.style.cursor = '';
      if (surface.hasPointerCapture?.(id)) {
        try { surface.releasePointerCapture(id); } catch { /* The browser may have already released it. */ }
      }
    };
    const startMiddlePan = (event: PointerEvent) => {
      if (event.pointerType === 'touch' && !event.isPrimary && drag) clearGesture();
      if (event.pointerType !== 'mouse' || event.button !== 1) return;
      event.preventDefault();
      if (middlePan || !valid() || !isOpen || (event.buttons & 1)) return;
      middlePan = { id: event.pointerId, x: event.clientX, y: event.clientY };
      element.dataset.panning = 'true';
      surface.style.cursor = 'grabbing';
      element.focus({ preventScroll: true });
      setHover(null);
      if (!drag && preview?.kind === 'add') { preview = null; invalidateOverlay(); }
      try { surface.setPointerCapture(event.pointerId); } catch { /* Window listeners also handle an uncaptured pointer. */ }
    };
    const moveMiddlePan = (event: PointerEvent) => {
      if (!middlePan || middlePan.id !== event.pointerId) return;
      if (!(event.buttons & 4) || !valid() || !isOpen) { stopMiddlePan(); return; }
      const dx = middlePan.x - event.clientX, dy = middlePan.y - event.clientY;
      middlePan.x = event.clientX; middlePan.y = event.clientY;
      if (!dx && !dy) return;
      const viewport = instance.viewport;
      viewport.panBy(viewport.deltaPointsFromPixels(new OpenSeadragon.Point(dx, dy), true), true);
      viewport.applyConstraints(true);
      instance.forceRedraw();
    };
    const endMiddlePan = (event: PointerEvent) => { if (event.pointerId === middlePan?.id) stopMiddlePan(); };
    const suppressMiddleDefault = (event: MouseEvent) => { if (event.button === 1) event.preventDefault(); };
    // Bind only the actual image surface. The navigator has its own trackers and
    // must keep its existing input behavior.
    surface.addEventListener('pointerdown', startMiddlePan, true);
    surface.addEventListener('mousedown', suppressMiddleDefault, true);
    surface.addEventListener('auxclick', suppressMiddleDefault, true);
    surface.addEventListener('lostpointercapture', endMiddlePan);
    window.addEventListener('pointermove', moveMiddlePan, true);
    window.addEventListener('pointerup', endMiddlePan, true);
    window.addEventListener('pointercancel', endMiddlePan, true);
    const cancelOnEscape = (event: KeyboardEvent) => { if (event.key === 'Escape') { stopMiddlePan(); clearGesture(); } };
    element.addEventListener('keydown', cancelOnEscape);
    const cancelOnBlur = () => { stopMiddlePan(); if (drag) clearGesture(); };
    window.addEventListener('blur', cancelOnBlur);
    const cancelOnPointer = (event: PointerEvent) => { if (drag && event.pointerId === drag.pointerId) clearGesture(); };
    surface.addEventListener('pointercancel', cancelOnPointer);
    const watchDpr = () => {
      if (!valid()) return;
      dprQuery?.removeEventListener('change', watchDpr);
      dprQuery = window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
      dprQuery.addEventListener('change', watchDpr);
      requestDraw(); requestNavigatorDraw();
    };
    watchDpr();
    navigator.addHandler('update-viewport', drawNavigator);
    navigator.addHandler('resize', requestNavigatorDraw);
    instance.addHandler('resize', configure);
    instance.addHandler('open', () => {
      if (!valid()) return;
      disposeTiles ??= retainCoordinateTiles(instance.world.getItemAt(0).source, plan.byteLimit, plan.blobCount);
      if (overview) warmup ??= startWarmup(instance, overview, plan, disposeTiles, () => valid() && !failures.size);
      isOpen = true; setOpenedKey(viewerKey);
      configure();
      const previous = savedViewport.current;
      savedViewport.current = null;
      if (previous?.key === viewerKey) {
        instance.viewport.fitBounds(previous.bounds, true);
      } else if (pendingView()?.kind !== 'home') {
        instance.viewport.goHome(true);
      }
      applyRequestedView(); requestDraw();
    });
    prioritizeVisibleTiles(instance, loadingOptions.maxTilesPerFrame, loadingOptions.minPixelRatio,
      () => valid() && !!overview?.naturalWidth && !failures.size, value => { level = value; });
    // OSD retains failed tiles with exists=false. If retries finished while a
    // tile was offscreen, its return won't trigger another load-failed event.
    instance.addHandler('update-tile', event => {
      if (event.tile.exists || !valid() || !isMain(event.tiledImage)) return;
      const count = failureCounts.get(event.tile);
      if (count && inView(event.tile)) failures.set(event.tile, count);
    });
    instance.addHandler('tile-loaded', event => {
      if (!valid() || !isMain(event.tiledImage)) return;
      failureCounts.delete(event.tile); failures.delete(event.tile);
      if (!hasPreview) previewTiles.add(event.tile);
    });
    instance.addHandler('tile-unloaded', event => { if (valid()) previewTiles.delete(event.tile); });
    instance.addHandler('update-viewport', () => {
      if (!valid() || !isOpen || !instance.world.getItemCount()) return;
      // The drawer has painted this viewport. Complete its other layers before
      // the browser presents the frame.
      drawLayers();
      // Apply a request deferred for resize after this frame, not between the
      // WSI draw and the matching overlay draw.
      if (pendingView()) queueMicrotask(applyRequestedView);
      if (!hasPreview && [...previewTiles].some(tile => tile.loaded && tile.beingDrawn && tile.opacity > 0)) {
        hasPreview = true; previewTiles.clear(); setReady(true);
      }
      for (const tile of failures.keys()) if (!inView(tile)) failures.delete(tile);
      warmup?.update(level);
      const exhausted = [...failures.values()].some(count => count > loadingOptions.tileRetryMax);
      if (tileError !== exhausted && !overlayFailed) {
        tileError = exhausted;
        setError(exhausted ? 'WSI 图像块读取失败，请检查服务连接、令牌和资源版本后重试。' : null);
      }
      showLoading(hasPreview || exhausted ? null : initialLoading);
    });
    instance.addHandler('open-failed', event => {
      if (!valid()) return;
      isOpen = false; setOpenedKey(null); showLoading(null);
      stopMiddlePan();
      if (overview) overview.style.visibility = 'hidden';
      setError(`WSI 打开失败：${event.message ?? '请检查服务连接和资源版本'}`);
    });
    instance.addHandler('tile-load-failed', event => {
      if (!valid() || !isMain(event.tiledImage) || /\bAbortError\b|\bcancel(?:led|ed)\b/i.test(event.message)) return;
      const count = (failureCounts.get(event.tile) ?? 0) + 1;
      failureCounts.set(event.tile, count);
      if (inView(event.tile)) { failures.set(event.tile, count); instance.forceRedraw(); }
    });
    const dispose = () => {
      if (!active) return;
      active = false;
      stopMiddlePan();
      surface.removeEventListener('pointerdown', startMiddlePan, true);
      surface.removeEventListener('mousedown', suppressMiddleDefault, true);
      surface.removeEventListener('auxclick', suppressMiddleDefault, true);
      surface.removeEventListener('lostpointercapture', endMiddlePan);
      surface.removeEventListener('pointercancel', cancelOnPointer);
      window.removeEventListener('pointermove', moveMiddlePan, true);
      window.removeEventListener('pointerup', endMiddlePan, true);
      window.removeEventListener('pointercancel', endMiddlePan, true);
      overviewRequest?.abort();
      if (overview) { overview.onload = null; overview.removeAttribute('src'); overview.remove(); }
      if (overviewObjectUrl) URL.revokeObjectURL(overviewObjectUrl);
      warmup?.dispose();
      disposeTiles?.();
      tracker.destroy();
      dprQuery?.removeEventListener('change', watchDpr);
      window.removeEventListener('blur', cancelOnBlur);
      element.removeEventListener('keydown', cancelOnEscape);
      renderer?.dispose();
      renderer = null; lastNavigator = undefined;
      overlayCanvas.width = overlayCanvas.height = 1;
      navigatorCanvas.width = navigatorCanvas.height = 1;
      navigatorCanvas.remove(); previewTiles.clear(); failures.clear();
      if (redraw.current === invalidateOverlay) redraw.current = null;
      if (updateView.current === applyRequestedView) updateView.current = null;
      if (configureBrowsing.current === configure) configureBrowsing.current = null;
      if (cancelGesture.current === clearGesture) cancelGesture.current = null;
      if (suspendViewer.current === suspend) suspendViewer.current = null;
      if (viewer.current === instance) viewer.current = null;
      instance.destroy();
    };
    const suspend = () => {
      if (valid() && isOpen) {
        savedViewport.current = { key: viewerKey, bounds: instance.viewport.getBounds(true) };
      }
      dispose();
    };
    suspendViewer.current = suspend;
    return dispose;
    // Collection, focus, modes and callbacks are read from refs. Rebuilding on
    // those changes would discard the same-WSI viewport and restart tile loads.
  }, [url, overviewUrl, viewerKey, viewerRun, paused, attempt, plan]);

  const navigate = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement;
    if (disabled || target.closest('input, textarea, select, button, a, [contenteditable="true"]')) return;
    if (event.key === 'Escape') { cancelGesture.current?.(); return; }
    const entries = layout.entries;
    if (!entries.length || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault(); event.stopPropagation();
    const currentIndex = focus ? entries.findIndex(entry => entry.row.patch_id === focus) : -1;
    let next = currentIndex;
    if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = entries.length - 1;
    else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = currentIndex < 0 ? entries.length - 1 : Math.max(0, currentIndex - 1);
    else next = currentIndex < 0 ? 0 : Math.min(entries.length - 1, currentIndex + 1);
    props.onPick(entries[next].row.patch_id, modifiers(event.nativeEvent, props.multiSelect));
  };
  const zoom = (factor: number) => { const instance = viewer.current; if (instance && opened) { instance.viewport.zoomBy(factor); instance.viewport.applyConstraints(); } };
  const zoomTo = (ratio: number) => {
    const instance = viewer.current;
    if (!instance || !opened) return;
    const viewport = instance.viewport;
    viewport.zoomTo(viewport.imageToViewportZoom(ratio));
    viewport.applyConstraints();
  };
  const pauseView = () => {
    if (!url) return;
    suspendViewer.current?.();
    setPausedKey(viewerKey);
  };
  const clearCache = async () => {
    if (cacheLock.current) return;
    cacheLock.current = true;
    pauseView();
    setClearingCache(true);
    setViewFeedback({ key: viewerKey, message: '正在清理图块与服务端图像缓存…' });
    try {
      const result = await api.clearCache();
      if (!result.cleared || !result.native_cleared) throw new Error('服务端尚未完成原生缓存清理，请重试。');
      setViewFeedback({ key: viewerKey, message: url ? '图像缓存已清理，点击“重新加载”读取切片。' : '图像缓存已清理。' });
    } catch (failure) {
      setViewFeedback({ key: viewerKey, error: errorMessage(failure) });
    } finally {
      cacheLock.current = false;
      setClearingCache(false);
    }
  };
  const feedback = viewFeedback?.key === viewerKey ? viewFeedback : null;
  const currentZoom = opened ? imageZoom : null;
  const selectionText = `已选 ${selectedCount} / ${rows.length} 个 Patch${warningCount ? `；${warningCount} 个异常窗口，使用虚线警告边框` : ''}${focused ? `；焦点 ${describeCoordinate(focused, windowSize)}` : ''}`;
  return <section className="coordinate-canvas" aria-label="WSI 坐标画布">
    {slideControls?.host && createPortal(<SlideControls key={viewerKey}
      name={slideControls.name} opened={opened} hasSlide={!!url} paused={paused} clearingCache={clearingCache}
      power={power} manual={manual !== null} magnification={power && currentZoom !== null ? power * currentZoom : null}
      pyramid={{ levels: nativeLevels ?? [], imageZoom: currentZoom, zoomTo }}
      cacheMode={{ value: cacheMode, selected: plan.selected, change: next => {
        suspendViewer.current?.();
        setOpenedKey(null);
        saveMode(next);
        setCacheMode(next);
      } }}
      metadataLoading={slideControls.metadataLoading} metadataError={slideControls.metadataError} retryMetadata={slideControls.retryMetadata}
      actionMessage={feedback?.message ?? null} actionError={feedback?.error ?? null}
      setMagnification={value => { if (power) zoomTo(imageZoomForMagnification(value, power)); }}
      calibrate={value => setManualPower(value !== null ? { key: viewerKey, value } : null)}
      clearView={() => { pauseView(); setViewFeedback({ key: viewerKey, message: '当前视图已清空，点击“重新加载”继续浏览。' }); }}
      clearCache={() => { void clearCache(); }}
      reload={() => {
        suspendViewer.current?.(); setOpenedKey(null); setPausedKey(null); setViewFeedback(null);
        setAttempt(value => value + 1);
      }} />,
    slideControls.host)}
    <div className="coordinate-toolbar">
      {props.heading}
      {url && !paused && <div className="coordinate-viewer-controls" role="group" aria-label="WSI 缩放控制">
        <button type="button" aria-label="缩小 WSI" title="缩小" disabled={!opened} onClick={() => zoom(0.5)}>−</button>
        <button type="button" aria-label="放大 WSI" title="放大" disabled={!opened} onClick={() => zoom(2)}>+</button>
        <button type="button" disabled={!opened} onClick={() => viewer.current?.viewport.goHome()}>适应全片</button>
      </div>}
    </div>
    <div className="coordinate-stage">
      <div className="coordinate-viewer" data-testid="coordinate-viewer" data-ready={ready ? 'true' : 'false'} data-tool={tool} ref={host}
        tabIndex={url && !paused ? 0 : -1} role="region"
        aria-label={browsing ? 'WSI 图像，拖动平移，滚轮缩放' : 'WSI 图像与 Patch 坐标，方向键按源行导航，Home 和 End 跳至首末项'}
        aria-describedby={browsing ? undefined : `${statusId}${hoveredEntry ? ` ${tooltipId}` : ''}`} aria-busy={!!loading} onKeyDownCapture={navigate}
        style={{ cursor: slidePan ? 'grab' : tool === 'point' || disabled ? 'default' : 'crosshair' }} />
      <canvas className="coordinate-overlay" ref={canvas} aria-hidden="true" />
      {(!url || paused) && <div className="coordinate-empty" role="status">
        {paused ? '当前视图已清空' : browsing ? '请选择 WSI' : '请选择 WSI 或坐标集合'}
      </div>}
      <div className="coordinate-messages">
        {props.children}
        {error && !paused && <div className="error-notice" role="alert">
          <span>{error}</span><button type="button" onClick={() => setAttempt(value => value + 1)}>重试 WSI</button>
        </div>}
        {loading && url && !paused && <div className="coordinate-loading" role="status" aria-label="WSI 图像加载状态">{loading}</div>}
      </div>
      {!browsing && <p className="coordinate-canvas-status" id={statusId} role="status" aria-live="polite">{selectionText}</p>}
      {(interaction || hoveredEntry) && <div className="coordinate-canvas-feedback">
        {interaction && <p role="status">{interaction}</p>}
        {hoveredEntry && <p id={tooltipId} role="tooltip">{describeCoordinate(hoveredEntry, windowSize)}</p>}
      </div>}
    </div>
  </section>;
}
