export const modes = { auto: '自动', economy: '节省内存', balanced: '均衡', performance: '高性能' };
export type CacheMode = keyof typeof modes;
const preference = 'patchvis.tile-cache-mode';
export function readMode(): CacheMode {
  try {
    const key = localStorage.getItem(preference);
    if (key && Object.hasOwn(modes, key)) return key as CacheMode;
  } catch { /* Storage can be disabled. */ }
  return 'auto';
}
export function saveMode(mode: CacheMode) {
  try { localStorage.setItem(preference, mode); } catch { /* Keep the in-memory choice. */ }
}

// Standard DZI payload including overlap is at most 256 x 256. OSD keeps a
// canvas per tile and its WebGL drawer may also own an RGBA texture for it.
// Budget both copies instead of adding another decoded copy of every tile.
const plans = {
  economy:     { displayMiB: 160,  blobMiB: 24,  neighbours: 0,  overviewTiles: 0 },
  balanced:    { displayMiB: 512,  blobMiB: 96,  neighbours: 8,  overviewTiles: 96 },
  performance: { displayMiB: 1024, blobMiB: 192, neighbours: 16, overviewTiles: 256 },
};
interface Device { deviceMemory?: number; connection?: { saveData?: boolean } }
export function cachePlan(mode: CacheMode, device: Device, remote = false) {
  const selected = mode === 'auto' ? ((device.deviceMemory ?? 8) <= 4 ? 'economy' : 'balanced') : mode;
  const p = plans[selected], save = device.connection?.saveData;
  return {
    selected, tileCount: p.displayMiB * 2, byteLimit: p.blobMiB * 1024 ** 2, blobCount: p.blobMiB * 24,
    neighbours: save ? 0 : Math.min(p.neighbours, remote ? 4 : Infinity),
    overviewTiles: save ? 0 : Math.min(p.overviewTiles, remote ? 32 : Infinity),
  };
}
export type TilePlan = ReturnType<typeof cachePlan>;

export function chooseOverview(width: number, height: number, maxLevel: number, tile: number, budget: number) {
  // Allocate only a single, bounded backing surface. Do not request L0.
  for (let level = Math.min(maxLevel - 1, 13); level >= 10 && budget > 0; level--) {
    const scale = 2 ** (level - maxLevel);
    const w = Math.ceil(width * scale), h = Math.ceil(height * scale);
    const cols = Math.ceil(w / tile), rows = Math.ceil(h / tile);
    if (cols * rows <= budget && Math.max(w, h) <= 8192) return { level, width: w, height: h, cols, rows };
  }
}

interface Grid { left: number; right: number; top: number; bottom: number }
export function neighbours({ left, right, top, bottom }: Grid, cols: number, rows: number,
  dx: number, dy: number, limit: number): [number, number][] {
  const candidates: [number, number, number][] = [];
  const cx = (left + right) / 2, cy = (top + bottom) / 2;
  const movement = Math.hypot(dx, dy);
  function add(x: number, y: number) {
    if (x < 0 || x >= cols || y < 0 || y >= rows) return;
    const distance = Math.hypot(x - cx, y - cy);
    const ahead = movement ? ((x - cx) * dx + (y - cy) * dy) / (distance * movement) : 0;
    candidates.push([x, y, distance - ahead * (cols + rows)]);
  }
  for (let x = left; x <= right; x++) { add(x, top - 1); add(x, bottom + 1); }
  for (let y = top; y <= bottom; y++) { add(left - 1, y); add(right + 1, y); }
  return candidates.sort((a, b) => a[2] - b[2]).slice(0, limit).map(([x, y]) => [x, y]);
}
