import type OpenSeadragon from 'openseadragon';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { retainCoordinateTiles } from './coordinate-tiles';

const images: HTMLImageElement[] = [];
let receiveImage: ((image: HTMLImageElement) => void) | undefined;
const response = (pixels = 'abcd') => new Response(pixels, { headers: { 'Content-Type': 'image/jpeg' } });
const fetchTile = vi.fn<typeof fetch>();
const jobFor = (src: string) => ({ src, jobId: null, finish: vi.fn() });
type Job = ReturnType<typeof jobFor>;
const tileA = '/versions/a/zoom_files/17/0_0.jpeg';
const tileB = '/versions/a/zoom_files/17/1_0.jpeg';
const tileC = '/versions/a/zoom_files/17/2_0.jpeg';
const cleanups: (() => void)[] = [];
function loader(bytes?: number, count?: number) {
  const source = { downloadTileStart: (_: Job) => {}, downloadTileAbort: (_: Job) => {} };
  const dispose = retainCoordinateTiles(source as unknown as OpenSeadragon.TileSource, bytes, count);
  cleanups.push(dispose);
  return { source, dispose, warm: dispose.warm };
}
async function load(job: Job, source: ReturnType<typeof loader>['source'], loaded = true) {
  const created = new Promise<HTMLImageElement>(resolve => { receiveImage = resolve; });
  source.downloadTileStart(job);
  const image = await created;
  image.dispatchEvent(new Event(loaded ? 'load' : 'error'));
  return image;
}
beforeEach(() => {
  images.length = 0;
  receiveImage = undefined;
  fetchTile.mockReset().mockImplementation(async () => response());
  vi.stubGlobal('fetch', fetchTile);
  vi.stubGlobal('Image', class {
    constructor() {
      const image = document.createElement('img');
      images.push(image);
      const receive = receiveImage;
      receiveImage = undefined;
      receive?.(image);
      return image;
    }
  });
});
afterEach(() => {
  cleanups.splice(0).forEach(dispose => dispose());
  vi.useRealTimers();
});

describe('CoordinateCanvas tile downloads', () => {
  it('serves a repeated OSD tile job from viewer memory and refetches it in a new viewer', async () => {
    const { source, dispose } = loader(), first = jobFor(tileA), revisit = jobFor(tileA);
    const original = await load(first, source);
    const reused = await load(revisit, source);
    expect(first.finish).toHaveBeenCalledWith(original, null, undefined);
    expect(revisit.finish).toHaveBeenCalledWith(reused, null, undefined);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(reused.src);
    expect(fetchTile).toHaveBeenCalledTimes(1);
    expect(fetchTile).toHaveBeenCalledWith(tileA, { signal: expect.any(AbortSignal), cache: 'no-store' });
    dispose();
    await load(jobFor(tileA), loader().source);
    expect(fetchTile).toHaveBeenCalledTimes(2);
  });
  it.each([[8, 50], [1024, 2]])('evicts least-recently-used tiles under limits of %s bytes and %s tiles', async (bytes, count) => {
    const { source } = loader(bytes, count);
    for (const url of [tileA, tileB, tileA, tileC, tileA, tileB]) await load(jobFor(url), source);
    expect(fetchTile.mock.calls.map(([url]) => url)).toEqual([tileA, tileB, tileC, tileB]);
  });
  it('keeps only the latest 512 compressed tiles even during a long traversal', async () => {
    const { source } = loader();
    const tile = (x: number) => `/versions/a/zoom_files/17/${x}_0.jpeg`;
    for (let x = 0; x < 520; x++) await load(jobFor(tile(x)), source);
    await load(jobFor(tile(519)), source);
    expect(fetchTile).toHaveBeenCalledTimes(520);
    await load(jobFor(tile(7)), source);
    expect(fetchTile).toHaveBeenLastCalledWith(tile(7), expect.objectContaining({ cache: 'no-store' }));
    expect(fetchTile).toHaveBeenCalledTimes(521);
  });
  it('expires idle tiles and resets the lifetime of a tile that is read again', async () => {
    vi.useFakeTimers();
    const { source, dispose } = loader();
    await load(jobFor(tileA), source);
    await load(jobFor(tileB), source);
    vi.advanceTimersByTime(120_000);
    await load(jobFor(tileA), source);
    vi.advanceTimersByTime(60_000);
    await load(jobFor(tileA), source);
    expect(fetchTile).toHaveBeenCalledTimes(2);
    await load(jobFor(tileB), source);
    expect(fetchTile).toHaveBeenCalledTimes(3);
    vi.advanceTimersByTime(180_000);
    expect(vi.getTimerCount()).toBe(0);
    await load(jobFor(tileA), source);
    expect(fetchTile).toHaveBeenCalledTimes(4);
    expect(vi.getTimerCount()).toBe(1);
    dispose();
    expect(vi.getTimerCount()).toBe(0);
  });
  it('promotes a decoded neighbour without another URL, image or download', async () => {
    const { source, warm } = loader();
    const signal = new AbortController().signal;
    const decoding = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(HTMLImageElement.prototype, 'decode', { value: decoding, configurable: true });
    try {
      const tile = await warm(tileA, signal, true);
      const job = jobFor(tileA);
      source.downloadTileStart(job);
      await vi.waitFor(() => expect(job.finish).toHaveBeenCalledWith(tile, null, undefined));
      expect(decoding).toHaveBeenCalledOnce();
      expect(images).toHaveLength(1);
      expect(fetchTile).toHaveBeenCalledOnce();
    } finally { Reflect.deleteProperty(HTMLImageElement.prototype, 'decode'); }
  });
  it('does not promote an aborted prefetch or speculative cross-origin URLs', async () => {
    const { warm, source } = loader();
    const controller = new AbortController();
    await warm('https://example.invalid/tile.jpeg', controller.signal, true);
    expect(fetchTile).not.toHaveBeenCalled();
    const pending = warm(tileA, controller.signal, true);
    controller.abort();
    expect(await pending).toBeUndefined();
    await load(jobFor(tileA), source);
    expect(fetchTile).toHaveBeenCalledTimes(2);
  });
  it('shares a pending speculative transfer and retries as foreground when cancelled', async () => {
    const { warm, source } = loader();
    const controller = new AbortController();
    fetchTile.mockImplementationOnce((_url, opts) => new Promise((_resolve, reject) => {
      opts!.signal!.addEventListener('abort', () => reject(new DOMException('Stopped', 'AbortError')));
    }));
    const work = warm(tileA, controller.signal, true);
    const job = jobFor(tileA);
    const loaded = load(job, source);
    expect(fetchTile).toHaveBeenCalledOnce();
    controller.abort();
    await expect(work).rejects.toMatchObject({ name: 'AbortError' });
    await loaded;
    expect(fetchTile).toHaveBeenCalledTimes(2);
    expect(job.finish).toHaveBeenCalledOnce();
  });
  it('never prefetches while a foreground job is outstanding', async () => {
    let resolve!: (value: Response) => void;
    fetchTile.mockImplementationOnce(() => new Promise(value => { resolve = value; }));
    const { warm, source } = loader();
    const job = jobFor(tileA);
    const done = load(job, source);
    const signal = new AbortController().signal;
    try {
      await expect(warm(tileA, signal, true)).resolves.toBeUndefined();
      await expect(warm(tileB, signal, false)).resolves.toBeUndefined();
      expect(fetchTile).toHaveBeenCalledOnce();
    } finally {
      resolve(response());
      await done;
    }
  });
  it('revokes a pending decode URL when the viewer closes', async () => {
    const { source, dispose } = loader(), job = jobFor(tileA);
    const finish = job.finish;
    source.downloadTileStart(job);
    await vi.waitFor(() => expect(images).toHaveLength(1));
    const image = images[0], url = image.src;
    dispose();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(url);
    expect(image).not.toHaveAttribute('src');
    expect(image.onload).toBeNull();
    expect(image.onerror).toBeNull();
    expect(job.finish).toBe(finish);
    image.dispatchEvent(new Event('load'));
    expect(finish).not.toHaveBeenCalled();
  });
  it('keeps failures out of the reserve so native retries can fetch a fresh tile', async () => {
    const { source } = loader(), job = jobFor(tileA), finished = job.finish;
    fetchTile.mockResolvedValueOnce(new Response(null, { status: 503 }));
    source.downloadTileStart(job);
    await vi.waitFor(() => expect(finished).toHaveBeenLastCalledWith(null, null, 'Image load failed.'));
    await load(job, source, false);
    expect(finished).toHaveBeenLastCalledWith(null, null, 'Image decode failed.');
    await load(job, source);
    await load(jobFor(tileA), source);
    expect(fetchTile).toHaveBeenCalledTimes(3);
  });
  it('aborts timed-out requests and suppresses in-flight and scheduled work on teardown', async () => {
    const { source, dispose } = loader(), job = jobFor(tileA), finished = job.finish;
    let resolve!: (value: Response) => void;
    fetchTile.mockImplementationOnce(() => new Promise(value => { resolve = value; }));
    source.downloadTileStart(job);
    const firstSignal = fetchTile.mock.calls[0][1]?.signal;
    job.finish(null, null, 'Image load exceeded timeout (30000 ms)');
    expect(firstSignal?.aborted).toBe(true);
    resolve(response());
    await Promise.resolve();
    await Promise.resolve();
    expect(images).toHaveLength(0);
    expect(finished).toHaveBeenCalledOnce();

    const retryImage = await load(job, source);
    expect(finished).toHaveBeenLastCalledWith(retryImage, null, undefined);
    const inflight = jobFor(tileB);
    fetchTile.mockImplementationOnce(() => new Promise(value => { resolve = value; }));
    source.downloadTileStart(inflight);
    dispose();
    expect(fetchTile.mock.calls[2][1]?.signal?.aborted).toBe(true);
    resolve(response());
    source.downloadTileStart(job);
    await Promise.resolve();
    await Promise.resolve();
    expect(images).toHaveLength(1);
    expect(inflight.finish).not.toHaveBeenCalled();
    expect(fetchTile).toHaveBeenCalledTimes(3);
  });
});
