import type OpenSeadragon from 'openseadragon';
import { imageBlob } from '../api/client';

// The OSD 5 downloader hooks and job fields are missing from @types/openseadragon 4.x.
interface TileJob {
  src: string;
  loadWithAjax?: boolean;
  postData?: string | null;
  jobId: number | null;
  finish: (image: HTMLImageElement | null, request: XMLHttpRequest | null, message?: string) => void;
}
interface Downloads {
  downloadTileStart(job: TileJob): void;
  downloadTileAbort(job: TileJob): void;
}

// OSD 5 visits levels from detail to overview. At fractional zoom, the level
// closest to 1:1 can otherwise displace the finer level OSD will actually draw.
// Limit new candidates only. Cached tiles at *all* levels can still be painted.
export function prioritizeVisibleTiles(viewer: OpenSeadragon.Viewer, budget: number, minRatio: number,
  hasFallback: () => boolean, reportLevel?: (level: number) => void) {
  let pass: object | undefined;
  viewer.addHandler('update-level', event => {
    if (!viewer.world.getItemCount() || viewer.world.getItemAt(0) !== event.tiledImage || !Array.isArray(event.best)) return;
    const image = event.tiledImage as OpenSeadragon.TiledImage & { maxTilesPerFrame: number };
    const firstLevel = pass !== event.best; // OSD starts each viewport pass with a new list.
    pass = event.best;
    if (firstLevel) reportLevel?.(Number(event.level));
    if (!hasFallback()) {
      image.maxTilesPerFrame = budget;
      return;
    }
    const vp = viewer.viewport;
    const current = vp.getZoom(true), target = vp.getZoom(false);
    let wanted = firstLevel;
    if (current !== target) {
      // Use the same device-pixel comparison as OSD, including at exact powers
      // of two where a rounded log2 can disagree with the drawing threshold.
      const level = Number(event.level);
      const pixel = image.source.getPixelRatio(level) as unknown as OpenSeadragon.Point;
      const ratio = vp.deltaPixelsFromPointsNoRotate(pixel, false).x;
      wanted = (level === image.source.minLevel || ratio >= minRatio)
        && (level === image.source.maxLevel || ratio < 2 * minRatio);
    }
    if (target > current && event.best.length) {
      // During zoom-in, OSD's current draw area still includes a wide border
      // outside the destination. Do not download that border on a warm return.
      const destination = vp.getBounds(false);
      for (let i = event.best.length - 1; i >= 0; --i) {
        if (!event.best[i].bounds.intersection(destination)) event.best.splice(i, 1);
      }
    }
    image.maxTilesPerFrame = wanted ? budget : 0;
    // OSD sorts before enforcing the limit. At exactly 1:1 a coarse tile
    // also scores Infinity. Keep our already center-sorted candidates ahead
    // of every new (nonnegative) distance in this pass. OSD recalculates both
    // ranking fields from geometry when positioning tiles in the next pass.
    for (const [rank, tile] of event.best.entries()) {
      tile.visibility = Infinity;
      if (Number(event.visibility) === Infinity) tile.squaredDistance = rank - event.best.length;
    }
  });
}

const TILE_IDLE_MS = 3 * 60_000;
type RetainedTile = { blob: Blob; expiresAt: number };

/** Keep successful same-origin GET tiles in the decoding viewer's bounded LRU. */
export function retainCoordinateTiles(source: OpenSeadragon.TileSource, byteLimit = 24 * 1024 ** 2, tileLimit = 512) {
  const downloads = source as OpenSeadragon.TileSource & Downloads;
  const nativeStart = downloads.downloadTileStart, nativeAbort = downloads.downloadTileAbort;
  const retained = new Map<string, RetainedTile>(), pending = new Map<TileJob, () => void>();
  const decoded = new Map<string, HTMLImageElement>();
  const warming = new Map<string, Promise<HTMLImageElement | undefined>>();
  let bytes = 0, active = true;
  let expiryTimer: number | undefined;

  function evict(key: string, tile: RetainedTile) {
    retained.delete(key);
    decoded.delete(key);
    bytes -= tile.blob.size;
  }
  function expire(now: number) {
    for (const [key, tile] of retained) {
      if (tile.expiresAt > now) break;
      evict(key, tile);
    }
  }
  function scheduleExpiry() {
    if (expiryTimer !== undefined) return;
    const oldest = retained.values().next().value;
    if (!oldest) return;
    expiryTimer = window.setTimeout(() => {
      expiryTimer = undefined;
      expire(performance.now());
      scheduleExpiry();
    }, Math.max(1, Math.ceil(oldest.expiresAt - performance.now())));
  }
  function get(key: string) {
    const now = performance.now();
    expire(now);
    const tile = retained.get(key);
    if (tile) {
      retained.delete(key);
      tile.expiresAt = now + TILE_IDLE_MS;
      retained.set(key, tile);
    }
    scheduleExpiry();
    return tile?.blob;
  }
  function keep(key: string, blob: Blob) {
    const now = performance.now();
    expire(now);
    const previous = retained.get(key);
    if (previous) evict(key, previous);
    if (blob.size && blob.size <= byteLimit && tileLimit > 0) {
      retained.set(key, { blob, expiresAt: now + TILE_IDLE_MS });
      bytes += blob.size;
    }
    for (const [oldest, tile] of retained) {
      if (bytes <= byteLimit && retained.size <= tileLimit) break;
      evict(oldest, tile);
    }
    scheduleExpiry();
  }
  // Only idle neighbours have a decoded copy outside OSD. Hand it to the
  // foreground once, then let OSD own its canvas and texture lifecycle.
  async function warm(src: string, signal: AbortSignal, neighbour: boolean) {
    const url = new URL(src, document.baseURI), key = url.href;
    // Speculation must not duplicate or take a slot from foreground work,
    // including navigator jobs that share this source.
    if (!active || pending.size || signal.aborted || url.origin !== window.location.origin) return;
    const cached = get(key);
    if (cached && neighbour) return decoded.get(key);
    if (warming.has(key)) return warming.get(key);
    const transfer = new AbortController();
    const abort = () => transfer.abort();
    signal.addEventListener('abort', abort, { once: true });
    const timeout = window.setTimeout(abort, 5000);
    const work = (async () => {
      const blob = cached ?? await imageBlob(src, transfer.signal, 'no-store');
      if (!active || signal.aborted || !blob.size || blob.size > byteLimit) return;
      const image = new Image(), objectUrl = URL.createObjectURL(blob);
      try {
        image.src = objectUrl;
        await image.decode();
        if (!active || signal.aborted || image.width > 256 || image.height > 256) return;
        if (!cached) keep(key, blob);
        if (neighbour && retained.has(key)) {
          decoded.set(key, image);
          if (decoded.size > 16) decoded.delete(decoded.keys().next().value!);
        }
        return image;
      } finally { URL.revokeObjectURL(objectUrl); }
    })();
    warming.set(key, work);
    try { return await work; } finally {
      window.clearTimeout(timeout);
      signal.removeEventListener('abort', abort);
      warming.delete(key);
    }
  }

  function clearTimer(job: TileJob) {
    if (job.jobId !== null) window.clearTimeout(job.jobId);
  }

  downloads.downloadTileStart = function (job) {
    // OSD can start a scheduled retry after Viewer.destroy(). The source is
    // shared only with this viewer's navigator, so neither may restart a load.
    if (!active) { clearTimer(job); return; }
    const url = new URL(job.src, document.baseURI);
    if (job.loadWithAjax || job.postData || url.origin !== window.location.origin) {
      nativeStart.call(this, job);
      return;
    }
    const key = url.href, cached = get(key);
    const controller = new AbortController();
    const finish = job.finish;
    let objectUrl: string | null = null, image: HTMLImageElement | null = null;

    const release = () => {
      pending.delete(job);
      job.finish = finish;
      controller.abort();
      if (image) image.onload = image.onerror = null;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
    pending.set(job, () => {
      clearTimer(job);
      release();
      image?.removeAttribute('src');
    });
    // OSD 5 calls finish directly on timeout. Abort the actual transfer/decode
    // before it retries, and restore the original finish for the next attempt.
    job.finish = (data, request, message) => {
      release();
      if (!data) image?.removeAttribute('src');
      finish.call(job, data, request, message);
    };

    // Even cache hits complete asynchronously. OSD increments its in-flight
    // count only after invoking downloadTileStart.
    void (async () => {
      try {
        const preparing = warming.get(key);
        const ready = decoded.get(key) ?? (preparing && await preparing.catch(() => undefined));
        if (ready) {
          // Match native loader semantics even for an already decoded hit.
          await Promise.resolve();
          if (controller.signal.aborted) return;
          decoded.delete(key);
          job.finish(ready, null);
          return;
        }
        if (controller.signal.aborted) return;
        const blob = await (cached ?? imageBlob(job.src, controller.signal, 'no-store'));
        if (controller.signal.aborted) return;
        image = new Image();
        objectUrl = URL.createObjectURL(blob);
        image.onload = () => {
          if (controller.signal.aborted) return;
          if (!cached) keep(key, blob);
          job.finish(image, null);
        };
        image.onerror = () => {
          if (controller.signal.aborted) return;
          const tile = retained.get(key);
          if (cached && tile?.blob === cached) {
            evict(key, tile);
            scheduleExpiry();
          }
          job.finish(null, null, 'Image decode failed.');
        };
        image.src = objectUrl;
      } catch {
        if (!controller.signal.aborted) job.finish(null, null, 'Image load failed.');
      }
    })();
  };
  downloads.downloadTileAbort = function (job) {
    const cancel = pending.get(job);
    if (cancel) cancel();
    else nativeAbort.call(this, job);
  };
  return Object.assign(() => {
    if (!active) return;
    active = false;
    window.clearTimeout(expiryTimer);
    expiryTimer = undefined;
    for (const cancel of pending.values()) cancel();
    retained.clear();
    decoded.clear();
    warming.clear();
    bytes = 0;
  }, { warm });
}
