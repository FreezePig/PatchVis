import type OpenSeadragon from 'openseadragon';
import type { retainCoordinateTiles } from './coordinate-tiles';
import { chooseOverview, neighbours, type TilePlan } from './tile-policy';

// One speculative transfer at a time, only after the actual viewport is sharp.
// The main viewer and navigator continue using OSD's normal download slots.
export function startWarmup(viewer: OpenSeadragon.Viewer, overview: HTMLImageElement,
  plan: TilePlan, cache: ReturnType<typeof retainCoordinateTiles>, hasCoverage: () => boolean) {
  const image = viewer.world.getItemAt(0), source = image.source;
  if (!plan.neighbours || !source.dimensions || !HTMLImageElement.prototype.decode) return;
  const tile = source.getTileWidth(source.maxLevel), overlap = source.tileOverlap;
  if (tile < 1 || tile + overlap * 2 > 256 || source.getTileHeight(source.maxLevel) !== tile) return;
  const { x: width, y: height } = source.dimensions;
  const layer = chooseOverview(width, height, source.maxLevel, tile, plan.overviewTiles);
  let surface: HTMLCanvasElement | undefined;
  const filled = new Set<number>();
  // OSD textures can survive expiry of their compressed payload. Track only
  // their grid addresses, never another reference to the canvas or image.
  const resident = new Set<string>();
  const address = (t: OpenSeadragon.Tile) => [t.level, t.x, t.y].join('/');
  const ready = () => !stopped && !document.hidden && !!overview.naturalWidth
    && hasCoverage() && image.getFullyLoaded() && viewer.viewport.getZoom(true) === viewer.viewport.getZoom(false);
  let timer: number | undefined, controller: AbortController | undefined;
  let last: { x: number; y: number; level: number; key: string } | undefined;
  let stopped = false;

  function draw(x: number, y: number, data: HTMLImageElement) {
    if (!layer || !data.naturalWidth || stopped) return;
    if (!surface) {
      surface = document.createElement('canvas');
      surface.width = layer.width; surface.height = layer.height;
      surface.className = 'coordinate-pyramid';
      surface.setAttribute('aria-hidden', 'true');
      surface.style.cssText = overview.style.cssText;
      overview.after(surface);
    }
    const context = surface.getContext('2d');
    if (!context) return;
    // Remove only the DZI overlap, including at partially filled edges.
    const w = Math.min(tile, layer.width - x * tile), h = Math.min(tile, layer.height - y * tile);
    context.drawImage(data, x ? overlap : 0, y ? overlap : 0, w, h, x * tile, y * tile, w, h);
    filled.add(x + y * layer.cols);
  }

  viewer.addHandler('tile-unloaded', event => {
    if (event.tiledImage === image) resident.delete(address(event.tile));
  });
  viewer.addHandler('tile-loaded', event => {
    if (event.tiledImage !== image || stopped) return;
    resident.add(address(event.tile));
    if (!layer || event.tile.level !== layer.level) return;
    const data = (event as typeof event & { data?: HTMLImageElement }).data;
    if (data) draw(event.tile.x, event.tile.y, data);
  });

  function cancel() {
    window.clearTimeout(timer);
    controller?.abort();
    controller = undefined;
  }

  async function run(level: number, bounds: OpenSeadragon.Rect, dx: number, dy: number, signal: AbortSignal) {
    const scale = source.getLevelScale(level) * width / tile;
    const cols = Math.ceil(scale), rows = Math.ceil(scale * height / width);
    const grid = {
      left: Math.max(0, Math.floor(bounds.x * scale)),
      top: Math.max(0, Math.floor(bounds.y * scale)),
      right: Math.min(cols - 1, Math.ceil((bounds.x + bounds.width) * scale) - 1),
      bottom: Math.min(rows - 1, Math.ceil((bounds.y + bounds.height) * scale) - 1),
    };
    if (grid.left > grid.right || grid.top > grid.bottom) return;
    for (const [x, y] of neighbours(grid, cols, rows, dx, dy, plan.neighbours)) {
      if (signal.aborted || !ready()) return;
      if (resident.has([level, x, y].join('/'))) continue;
      if (source.tileExists(level, x, y)) await cache.warm(source.getTileUrl(level, x, y), signal, true);
    }
    if (!layer || layer.level < source.minLevel) return;
    for (let i = 0; i < layer.cols * layer.rows; i++) {
      if (signal.aborted || !ready()) return;
      if (filled.has(i)) continue;
      const x = i % layer.cols, y = Math.floor(i / layer.cols);
      if (!source.tileExists(layer.level, x, y)) continue;
      const data = await cache.warm(source.getTileUrl(layer.level, x, y), signal, false);
      if (data && !signal.aborted) draw(x, y, data);
    }
  }

  function schedule(level: number) {
    if (!ready()) {
      cancel();
      return;
    }
    const bounds = viewer.viewport.getBounds(true);
    const key = [level, bounds.x, bounds.y, bounds.width, bounds.height].join('/');
    if (controller && last?.key === key) return;
    cancel();
    const center = bounds.getCenter();
    const dx = last ? center.x - last.x : 0, dy = last ? center.y - last.y : 0;
    last = { ...center, level, key };
    controller = new AbortController();
    const signal = controller.signal;
    timer = window.setTimeout(() => {
      if (signal.aborted) return;
      // A failed speculative fetch never counts against a visible tile's retries.
      void run(level, bounds, dx, dy, signal).catch(() => {});
    }, 450);
  }

  function visibility() {
    if (document.hidden) cancel();
    else if (last) schedule(last.level);
  }
  document.addEventListener('visibilitychange', visibility);
  viewer.addHandler('animation-start', cancel);
  return {
    update(level: number) {
      if (surface) {
        surface.style.transform = overview.style.transform;
        surface.style.visibility = overview.style.visibility;
      }
      if (level >= 0) schedule(level);
    },
    dispose() {
      stopped = true;
      resident.clear();
      cancel();
      document.removeEventListener('visibilitychange', visibility);
      if (surface) {
        surface.remove();
        surface.width = surface.height = 1;
      }
    },
  };
}
