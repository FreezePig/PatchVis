import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import OpenSeadragon from 'openseadragon';
import { errorMessage } from '../api/client';
import { useApi } from '../api/service-context';
import type { Resource } from '../api/types';
import { imageZoomForMagnification, maximumMagnification, MIN_MAGNIFICATION, objectivePower } from '../rendering/magnification';
import { SlideControls } from './SlideControls';
import { identityKey } from '../state/identity';
import { currentIdentity, isCurrent, useWorkbench } from '../state/workbench';
import { Empty, ErrorNotice } from './shared';

// These options are implemented by installed OSD 5.0.1 but missing from @types 4.x.
// Eight HTTP loads keep the four native slots fed while guards/cache hits use
// independent capacity. Same-WSI cold trials are in docs/slide-optimization-evaluation.md.
const loadingOptions: OpenSeadragon.Options & { maxTilesPerFrame: number; tileRetryMax: number; tileRetryDelay: number } = {
  imageLoaderLimit: 8, maxTilesPerFrame: 4, maxImageCacheCount: 256,
  // Load the closest resolution first instead of a blurry-to-sharp ladder.
  // Already cached coarse tiles remain available as temporary coverage.
  immediateRender: true, blendTime: 0, minPixelRatio: 0.5,
  timeout: 30000, tileRetryMax: 2, tileRetryDelay: 500,
};
type NavigatorWithLoader = OpenSeadragon.Navigator & {
  imageLoader: { jobLimit: number; timeout: number; tileRetryMax: number; tileRetryDelay: number };
  tileCache: OpenSeadragon.TileCache;
};
const initialLoading = '读取 slide…', refining = '细化 slide…';

export function SlideViewer({ controlsHost }: { controlsHost?: HTMLElement | null } = {}) {
  const api = useApi(), { slidePath } = api;
  const wid = useWorkbench(s => s.workspace), ref = useWorkbench(s => s.slide?.slide_ref);
  const mode = useWorkbench(s => s.mode), epoch = useWorkbench(s => s.epoch);
  const element = useRef<HTMLDivElement>(null), viewer = useRef<OpenSeadragon.Viewer | null>(null);
  const [error, setError] = useState<string | null>(null), [loading, setLoading] = useState<string | null>(initialLoading);
  const [readyKey, setReadyKey] = useState<string | null>(null), [attempt, setAttempt] = useState(0);
  const [openedKey, setOpenedKey] = useState<string | null>(null);
  const [imageScale, setImageScale] = useState<{ key: string; value: number } | null>(null);
  const [metadata, setMetadata] = useState<{ key: string; resource?: Resource; error?: string; loading: boolean } | null>(null);
  const [metadataAttempt, setMetadataAttempt] = useState(0);
  const manualPower = useWorkbench(s => s.slide?.objective_power_override);
  const paused = useWorkbench(s => s.slide?.paused === true);
  const [clearingCache, setClearingCache] = useState(false);
  const [actionMessage, setActionMessage] = useState<string | null>(null), [actionError, setActionError] = useState<string | null>(null);
  const cacheOperation = useRef(false), mounted = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const sourceUrl = mode === 'slide' && wid && ref ? `${slidePath(wid, ref)}/zoom.dzi` : null;
  const url = paused ? null : sourceUrl;
  const key = identityKey(currentIdentity());
  const currentMetadata = metadata?.key === sourceUrl ? metadata : null;
  const power = objectivePower(manualPower) ?? objectivePower(currentMetadata?.resource?.metadata.objective_power);
  const opened = openedKey === key;
  const magnification = power && imageScale?.key === key ? imageScale.value * power : null;
  const filename = currentMetadata?.resource?.display_name || currentMetadata?.resource?.relative_locator.split(/[\\/]/).pop() || ref?.slide_id || '尚未选择切片';
  useEffect(() => {
    if (!wid || !ref || !sourceUrl) { setMetadata(null); return; }
    if (paused) { setMetadata(previous => previous?.key === sourceUrl ? { ...previous, loading: false } : null); return; }
    const captured = currentIdentity(), controller = new AbortController();
    setMetadata({ key: sourceUrl, loading: true });
    api.slideMetadata(wid, ref, controller.signal).then(resource => {
      if (controller.signal.aborted || !isCurrent(captured)) return;
      if (resource.source_id !== ref.source_id || resource.slide_id !== ref.slide_id || resource.content_version !== ref.content_version) throw new Error('切片信息与当前资源版本不一致');
      setMetadata({ key: sourceUrl, resource, loading: false });
    }).catch(failure => { if (!controller.signal.aborted && isCurrent(captured)) setMetadata({ key: sourceUrl, loading: false, error: errorMessage(failure) }); });
    return () => controller.abort();
  }, [sourceUrl, key, metadataAttempt, paused]);
  useEffect(() => {
    const instance = viewer.current;
    if (!opened || !instance || !power) return;
    // OSD zoom is a viewport/image ratio. Absolute slide magnification requires
    // the level-0 scanner objective, never the fit-to-window zoom.
    const calibratedViewport = instance.viewport as OpenSeadragon.Viewport & { minZoomLevel: number; maxZoomPixelRatio: number };
    calibratedViewport.minZoomLevel = instance.viewport.imageToViewportZoom(MIN_MAGNIFICATION / power);
    calibratedViewport.maxZoomPixelRatio = maximumMagnification(power) / power;
  }, [opened, power, key]);
  const setMagnification = (value: number) => {
    const instance = viewer.current;
    if (!instance || !opened || !power) throw new Error('请先读取或填写切片原始倍率');
    const ratio = imageZoomForMagnification(value, power);
    instance.viewport.zoomTo(instance.viewport.imageToViewportZoom(ratio));
    instance.viewport.applyConstraints();
  };
  useEffect(() => { setActionMessage(null); setActionError(null); }, [wid, ref?.source_id, ref?.slide_id, ref?.content_version]);
  const rememberViewport = () => {
    const instance = viewer.current;
    if (instance && opened && instance.world.getItemCount()) {
      const bounds = instance.viewport.getBounds(true);
      useWorkbench.getState().setViewport({ x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height });
    }
  };
  const pauseView = () => { rememberViewport(); useWorkbench.getState().clearSlideView(); };
  const clearView = () => {
    pauseView(); setActionError(null); setActionMessage('当前视图已清空，点击“重新加载”继续浏览。');
  };
  const reload = () => {
    rememberViewport();
    setActionError(null); setActionMessage(null);
    useWorkbench.getState().reloadSlideView();
  };
  const clearCache = async () => {
    if (cacheOperation.current) return;
    cacheOperation.current = true;
    pauseView();
    const captured = currentIdentity();
    setClearingCache(true); setActionError(null); setActionMessage('正在清理图块与服务端图像缓存…');
    try {
      const result = await api.clearCache();
      if (!result.cleared || !result.native_cleared) throw new Error('服务端尚未完成原生缓存清理，请确认已更新后端后重试。');
      if (mounted.current && isCurrent(captured)) setActionMessage(sourceUrl ? '图像缓存已清理，点击“重新加载”读取切片。' : '图像缓存已清理。');
    } catch (failure) {
      if (mounted.current && isCurrent(captured)) { setActionMessage(null); setActionError(errorMessage(failure)); }
    } finally {
      cacheOperation.current = false;
      if (mounted.current) setClearingCache(false);
    }
  };
  const controls = <SlideControls key={key} name={filename} power={power} manual={objectivePower(manualPower) !== null} magnification={magnification} opened={opened} metadataLoading={!!currentMetadata?.loading} metadataError={paused ? null : currentMetadata?.error ?? null} zoom={factor => { viewer.current?.viewport.zoomBy(factor); viewer.current?.viewport.applyConstraints(); }} fit={() => viewer.current?.viewport.goHome()} setMagnification={setMagnification} calibrate={value => useWorkbench.getState().setObjectivePower(value)} retryMetadata={() => setMetadataAttempt(value => value + 1)} hasSlide={!!sourceUrl} paused={paused} clearingCache={clearingCache} actionMessage={actionMessage} actionError={actionError} clearView={clearView} clearCache={() => { void clearCache(); }} reload={reload} />;
  useEffect(() => {
    setError(null); setLoading(initialLoading); setReadyKey(null); setOpenedKey(null); setImageScale(null);
    if (!element.current || !url) { setLoading(null); return; }
    const captured = currentIdentity();
    const instance = OpenSeadragon({ ...loadingOptions, element: element.current, tileSources: url, showNavigationControl: false, showNavigator: true, navigatorPosition: 'BOTTOM_RIGHT', navigatorSizeRatio: 0.2, animationTime: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 0.25, visibilityRatio: 0.8, constrainDuringPan: true, maxZoomPixelRatio: 4, minZoomImageRatio: 0.5, crossOriginPolicy: false });
    viewer.current = instance;
    // OSD creates a separate navigator Viewer without forwarding the parent's
    // loader/cache limits. Configure it before the asynchronous DZI open finishes.
    const navigator = instance.navigator as NavigatorWithLoader;
    Object.assign(navigator.imageLoader, { jobLimit: 1, timeout: loadingOptions.timeout, tileRetryMax: loadingOptions.tileRetryMax, tileRetryDelay: loadingOptions.tileRetryDelay });
    navigator.tileCache = new OpenSeadragon.TileCache({ maxImageCacheCount: 32 });

    let active = true, opened = false, hasPreview = false, tileError = false, status: string | null = initialLoading;
    const valid = () => active && viewer.current === instance && isCurrent(captured);
    const previewTiles = new Set<OpenSeadragon.Tile>();
    const failureCounts = new WeakMap<OpenSeadragon.Tile, number>();
    const failures = new Map<OpenSeadragon.Tile, number>();
    const isMain = (image: OpenSeadragon.TiledImage) => instance.world.getItemCount() > 0 && image === instance.world.getItemAt(0);
    // This independent viewer always displays one image at full-slide origin.
    const inView = (tile: OpenSeadragon.Tile) => !!tile.bounds.intersection(instance.viewport.getBounds(true));
    const showLoading = (next: string | null) => { if (status !== next) { status = next; setLoading(next); } };
    const updateScale = () => {
      if (!valid() || !opened || !instance.world.getItemCount()) return;
      const value = instance.viewport.viewportToImageZoom(instance.viewport.getZoom(true));
      if (Number.isFinite(value) && value > 0) setImageScale(previous => previous?.key === key && previous.value === value ? previous : { key, value });
    };

    instance.addHandler('open', () => {
      if (!valid()) { if (active) instance.close(); return; }
      opened = true;
      const viewport = useWorkbench.getState().slide?.viewport;
      if (viewport && [viewport.x, viewport.y, viewport.width, viewport.height].every(Number.isFinite) && viewport.width > 0 && viewport.height > 0) instance.viewport.fitBounds(new OpenSeadragon.Rect(viewport.x, viewport.y, viewport.width, viewport.height), true);
      else instance.viewport.goHome(true);
      setOpenedKey(key); updateScale();
    });
    instance.addHandler('tile-loaded', event => {
      if (!valid() || !isMain(event.tiledImage)) return;
      failureCounts.delete(event.tile); failures.delete(event.tile);
      if (!hasPreview) previewTiles.add(event.tile);
    });
    instance.addHandler('tile-unloaded', event => { previewTiles.delete(event.tile); });
    // update-viewport runs after drawing for Canvas and WebGL. Metadata open and
    // a downloaded tile alone do not establish that any imagery is on screen.
    instance.addHandler('update-viewport', () => {
      if (!valid() || !opened || !instance.world.getItemCount()) return;
      if (!hasPreview && [...previewTiles].some(tile => tile.loaded && tile.beingDrawn && tile.opacity > 0)) {
        hasPreview = true; previewTiles.clear(); setReadyKey(key);
      }
      for (const tile of failures.keys()) if (!inView(tile)) failures.delete(tile);
      const exhausted = [...failures.values()].some(count => count > loadingOptions.tileRetryMax);
      const retrying = [...failures.values()].some(count => count <= loadingOptions.tileRetryMax);
      if (tileError !== exhausted) {
        tileError = exhausted;
        setError(exhausted ? 'slide 图像块读取失败，请检查服务连接、令牌和资源版本后重试' : null);
      }
      showLoading(!hasPreview ? exhausted ? null : initialLoading : retrying || !instance.world.getItemAt(0).getFullyLoaded() ? refining : null);
    });
    instance.addHandler('animation', updateScale);
    instance.addHandler('resize', updateScale);
    instance.addHandler('animation-finish', () => {
      if (!valid() || !instance.world.getItemCount()) return;
      updateScale();
      const bounds = instance.viewport.getBounds(true);
      useWorkbench.getState().setViewport({ x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height });
    });
    instance.addHandler('open-failed', event => {
      if (!valid()) return;
      opened = false; showLoading(null); setError(`slide 打开失败：${event.message ?? '请检查服务连接和资源版本'}`);
    });
    instance.addHandler('tile-load-failed', event => {
      if (!valid() || !isMain(event.tiledImage) || /\bAbortError\b|\bcancel(?:led|ed)\b/i.test(event.message)) return;
      // The native loader emits this event for EVERY attempt, including retries.
      // Its generic "Image load aborted." also means HTTP/image errors, so wait
      // for all three attempts rather than misclassifying it as cancellation.
      const count = (failureCounts.get(event.tile) ?? 0) + 1;
      failureCounts.set(event.tile, count);
      if (inView(event.tile)) { failures.set(event.tile, count); instance.forceRedraw(); }
    });
    return () => {
      active = false; previewTiles.clear(); failures.clear();
      if (viewer.current === instance) viewer.current = null;
      instance.destroy();
    };
  }, [url, key, epoch, attempt]);
  return <>
    {controlsHost ? createPortal(controls, controlsHost) : null}
    <section className="slide-pane" aria-label="独立 Slide Viewer">
      {error && <div className="slide-error"><ErrorNotice error={error} retry={() => setAttempt(n => n + 1)} /></div>}
      {!url ? paused && sourceUrl ? <Empty title="当前视图已清空"><p>切片和浏览位置已保留。点击左侧“重新加载”继续浏览。</p></Empty> : <Empty title="选择一张 slide"><p>在左侧来源中打开已注册的 slide，或上传切片文件。</p></Empty> : <><div className="slide-canvas" data-testid="slide-viewer" data-ready={readyKey === key ? 'true' : 'false'} key={key} ref={element} tabIndex={0} aria-label="slide 图像，拖动平移，滚轮缩放" />{loading && <p className="viewer-loading" role="status" aria-label="切片图像加载状态">{loading}</p>}</>}
    </section>
  </>;
}
