import type OpenSeadragon from 'openseadragon';
import { afterEach, expect, it, vi } from 'vitest';
import { cachePlan } from './tile-policy';
import { startWarmup } from './tile-warmup';
import type { retainCoordinateTiles } from './coordinate-tiles';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('waits for sharp coverage, cancels stale neighbours and stops on background or disposal', async () => {
  vi.useFakeTimers();
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
  const overview = document.createElement('img');
  Object.defineProperty(overview, 'naturalWidth', { value: 512 });
  const events = new Map<string, () => void>();
  const image = {
    getFullyLoaded: vi.fn(() => false),
    source: {
      tileOverlap: 1, dimensions: { x: 2540, y: 2540 }, maxLevel: 12, minLevel: 0,
      getTileWidth: () => 254, getTileHeight: () => 254, getLevelScale: () => 1,
      getTileUrl: (_: number, x: number, y: number) => '/tiles/' + x + '/' + y,
      tileExists: () => true,
    },
  };
  let left = .1;
  const viewer = {
    world: { getItemAt: () => image },
    addHandler: (event: string, callback: () => void) => events.set(event, callback),
    viewport: {
      getZoom: () => 1,
      getBounds: () => ({ x: left, y: .3, width: .25, height: .25, getCenter: () => ({ x: left + .125, y: .425 }) }),
    },
  } as unknown as OpenSeadragon.Viewer;
  const warm = vi.fn((_src: string, signal: AbortSignal) => new Promise<undefined>(resolve => {
    signal.addEventListener('abort', () => resolve(undefined), { once: true });
  }));
  const cache = Object.assign(() => {}, { warm }) as ReturnType<typeof retainCoordinateTiles>;
  const prev = HTMLImageElement.prototype.decode;
  HTMLImageElement.prototype.decode = vi.fn();
  const session = startWarmup(viewer, overview, cachePlan('balanced', {}), cache)!;
  try {
    session.update(12);
    await vi.advanceTimersByTimeAsync(500);
    expect(warm).not.toHaveBeenCalled();
    image.getFullyLoaded.mockReturnValue(true);
    session.update(12);
    await vi.advanceTimersByTimeAsync(500);
    expect(warm).toHaveBeenCalledOnce();
    events.get('animation-start')!();
    expect(warm.mock.calls[0][1].aborted).toBe(true);
    left = .4;
    session.update(12);
    await vi.advanceTimersByTimeAsync(500);
    expect(warm.mock.calls[1][0]).toBe('/tiles/7/4');
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(warm.mock.calls[1][1].aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(warm).toHaveBeenCalledTimes(2);
  } finally {
    session.dispose();
    if (prev) HTMLImageElement.prototype.decode = prev;
    else Reflect.deleteProperty(HTMLImageElement.prototype, 'decode');
  }
  expect(vi.getTimerCount()).toBe(0);
});
