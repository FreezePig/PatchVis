import { beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError, createApi, patchPath, pixelUrl, request, slidePath } from './client';
import { makeContext, makePatch } from '../test/fixtures';

beforeEach(() => { vi.stubGlobal('fetch', vi.fn()); });
it('encodes every opaque identity component in resource and pixel URLs', () => {
  expect(slidePath('w /?', { source_id: 's/1', slide_id: 'slide ?/甲', content_version: 'v/#1' })).toBe('/api/v1/workspaces/w%20%2F%3F/sources/s%2F1/slides/slide%20%3F%2F%E7%94%B2/versions/v%2F%231');
  expect(pixelUrl('w', { patch_id: 'p/#1', current_pixel_version: 3 }, 256)).toBe(`${patchPath('w', 'p/#1')}/pixels/3/image?max_size=256`);
});
it('retains backend status and structured retryable errors', async () => {
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ error: { code: 'resource_changed', message: '版本已改变', retryable: false, resource_ref: { slide_id: 'slide-1' } } }), { status: 409 }));
  await expect(request('/api/v1/anything')).rejects.toMatchObject({ status: 409, detail: { code: 'resource_changed', resource_ref: { slide_id: 'slide-1' } } });
});
it('shows offline errors and preserves request abortion', async () => {
  vi.mocked(fetch).mockRejectedValueOnce(new TypeError('Network failed'));
  await expect(request('/api/v1/workspaces')).rejects.toMatchObject({ status: 0, detail: { code: 'service_unavailable', retryable: true } });
  vi.mocked(fetch).mockRejectedValueOnce(new DOMException('aborted', 'AbortError'));
  await expect(request('/api/v1/workspaces')).rejects.toMatchObject({ name: 'AbortError' });
});
it('sends the optimistic expected binding in a DELETE JSON body', async () => {
  vi.mocked(fetch).mockResolvedValue(new Response('{}', { status: 200 }));
  await api.location('w', 'p', { expected_binding: { binding_id: 'new', revision: 1 } }, true);
  expect(fetch).toHaveBeenCalledWith('/api/v1/workspaces/w/patches/p/location', expect.objectContaining({ method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: '{"expected_binding":{"binding_id":"new","revision":1}}' }));
});
it('requests encoded and native cache clearing explicitly', async () => {
  vi.mocked(fetch).mockResolvedValue(new Response('{"cleared":true,"native_cleared":true}', { status: 200 }));
  await expect(api.clearCache()).resolves.toEqual({ cleared: true, native_cleared: true });
  expect(fetch).toHaveBeenCalledWith('/api/v1/cache?include_native=true', expect.objectContaining({ method: 'DELETE' }));
});
it('bounds connection checks and reports a retryable timeout', async () => {
  vi.mocked(fetch).mockImplementation((_path, options) => new Promise((_resolve, reject) => {
    options?.signal?.addEventListener('abort', () => reject(new DOMException('deadline', 'AbortError')), { once: true });
  }));
  await expect(request('/api/v1/health', { timeoutMs: 10 })).rejects.toMatchObject({ status: 0, detail: { code: 'service_timeout', retryable: true } });
});
it('preserves caller cancellation when a deadline is also configured', async () => {
  const caller = new AbortController();
  vi.mocked(fetch).mockImplementation((_path, options) => new Promise((_resolve, reject) => {
    options?.signal?.addEventListener('abort', () => reject(new DOMException('caller cancelled', 'AbortError')), { once: true });
  }));
  const reading = request('/api/v1/workspaces', { signal: caller.signal, timeoutMs: 100 });
  caller.abort();
  await expect(reading).rejects.toMatchObject({ name: 'AbortError' });
});
it('keeps the timeout active until the response body is read', async () => {
  let signal: AbortSignal;
  vi.mocked(fetch).mockImplementation(async (_path, options) => {
    signal = options!.signal as AbortSignal;
    return { ok: true, status: 200, json: () => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(new DOMException('body deadline', 'AbortError')), { once: true });
    }) } as Response;
  });
  await expect(request('/api/v1/health', { timeoutMs: 10 })).rejects.toMatchObject({ detail: { code: 'service_timeout' } });
});
it('maps non-JSON gateway failure to an actionable HTTP error', async () => {
  vi.mocked(fetch).mockResolvedValue(new Response('Gateway unavailable', { status: 502 }));
  try { await request('/api/v1/workspaces'); } catch (error) { expect(error).toBeInstanceOf(ApiError); expect((error as ApiError).status).toBe(502); }
});
it('keeps workspace saves and image URLs bound to their owning service', async () => {
  vi.mocked(fetch).mockImplementation(async () => new Response('{}', { status: 200 }));
  const first = createApi('/api/v1/servers/first/proxy'), second = createApi('/api/v1/servers/second/proxy');
  await first.saveView('same-id', { viewer_mode: 'slide' });
  await second.saveView('same-id', { viewer_mode: 'patch' });
  expect(vi.mocked(fetch).mock.calls.map(([url]) => url)).toEqual(['/api/v1/servers/first/proxy/workspaces/same-id/view-state', '/api/v1/servers/second/proxy/workspaces/same-id/view-state']);
  expect(first.pixelUrl('w', { patch_id: 'p', current_pixel_version: 1 })).toBe('/api/v1/servers/first/proxy/workspaces/w/patches/p/pixels/1/image');
  expect(second.slidePath('w', { source_id: 's', slide_id: 'slide', content_version: 'v' })).toBe('/api/v1/servers/second/proxy/workspaces/w/sources/s/slides/slide/versions/v');
});
it('routes returned context image paths through the same selected service', async () => {
  const context = { ...makeContext(), thumbnail_url: '/api/v1/workspaces/w/thumbnail?size=10', region_url: '/api/v1/workspaces/w/region' };
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(context), { status: 200 }));
  const remote = createApi('/api/v1/servers/remote/proxy');
  await expect(remote.context('w', makePatch())).resolves.toMatchObject({ thumbnail_url: '/api/v1/servers/remote/proxy/workspaces/w/thumbnail?size=10', region_url: '/api/v1/servers/remote/proxy/workspaces/w/region' });
});
it('rejects a context image path outside its owning service API', async () => {
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ ...makeContext(), thumbnail_url: 'https://other.example/image', region_url: '/api/v1/region' }), { status: 200 }));
  await expect(createApi('/api/v1/servers/remote/proxy').context('w', makePatch())).rejects.toThrow('图像地址不属于当前工作区服务');
});
