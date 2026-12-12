import { expect } from '@playwright/test';
import type { APIRequestContext, APIResponse } from '@playwright/test';
import { deflateSync } from 'node:zlib';
import type { AssetRef, Job, Patch, SlideRef } from '../../src/api/types';

// Generate deterministic RGB fixtures in memory; no server-side fixture directory
// or application-only data generator is required by these tests.
function chunk(type: string, data: Buffer) {
  const body = Buffer.concat([Buffer.from(type), data]);
  let crc = 0xffffffff;
  for (const byte of body) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  }
  const length = Buffer.alloc(4), checksum = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  checksum.writeUInt32BE((crc ^ 0xffffffff) >>> 0);
  return Buffer.concat([length, body, checksum]);
}

export function testImage(width = 256, height = 256, originX = 256, originY = 256) {
  const header = Buffer.alloc(13), stride = 1 + width * 3;
  header.writeUInt32BE(width, 0); header.writeUInt32BE(height, 4);
  header[8] = 8; header[9] = 2; // 8-bit RGB, with an unfiltered scanline per row.
  const pixels = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const px = x + originX, py = y + originY, offset = y * stride + 1 + x * 3;
    const cell = (Math.floor(px / 23) + Math.floor(py / 19)) % 2;
    pixels[offset] = 170 + px % 60;
    pixels[offset + 1] = 100 + cell * 45 + py % 25;
    pixels[offset + 2] = 160 + (px + py) % 70;
  }
  return {
    name: `fixture-${width}x${height}-${originX}-${originY}.png`, mimeType: 'image/png',
    buffer: Buffer.concat([
      Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', header),
      chunk('sRGB', Buffer.from([0])), chunk('IDAT', deflateSync(pixels)), chunk('IEND', Buffer.alloc(0)),
    ]),
  };
}

async function json<T>(response: APIResponse): Promise<T> {
  await expect(response).toBeOK();
  return response.json();
}

async function upload<T>(request: APIRequestContext, wid: string, kind: 'slide' | 'asset', file: ReturnType<typeof testImage>) {
  return json<T>(await request.post(`/api/v1/workspaces/${wid}/uploads?kind=${kind}`, { multipart: { file } }));
}

export async function createSlideWorkspace(request: APIRequestContext, name = 'Slide fixture') {
  const { workspace_id: wid } = await json<{ workspace_id: string }>(await request.post('/api/v1/workspaces', {
    data: { name: `${name} ${Date.now()}` },
  }));
  const slide = await upload<SlideRef>(request, wid, 'slide', testImage(2048, 1536, 0, 0));
  const slideRef = { source_id: slide.source_id, slide_id: slide.slide_id, content_version: slide.content_version };
  await expect(await request.put(`/api/v1/workspaces/${wid}/view-state`, {
    data: { viewer_mode: 'slide', slide_view: { slide_ref: slideRef } },
  })).toBeOK();
  return { wid, slideRef };
}

export async function createPatchWorkspace(request: APIRequestContext) {
  const { wid, slideRef } = await createSlideWorkspace(request, 'Patch fixture');
  const collectionId = 'e2e-images', items = [];
  for (let i = 0; i < 8; i++) {
    const x = 256 + (i % 4) * 330, y = 256 + Math.floor(i / 4) * 420;
    const asset = await upload<AssetRef>(request, wid, 'asset', testImage(256, 256, x, y));
    items.push({
      external_patch_id: `e2e-${String(i + 1).padStart(3, '0')}`,
      asset_ref: { source_id: asset.source_id, asset_id: asset.asset_id, content_version: asset.content_version },
      ...(i % 3 !== 2 ? { location: { slide_ref: slideRef, geometry_l0: { x, y, width: 256, height: 256 } } } : {}),
    });
  }
  const job = await json<Job>(await request.post(`/api/v1/workspaces/${wid}/imports`, {
    data: { schema_version: '1.0', workspace_id: wid, import_id: 'e2e-images-v1', collection_id: collectionId, kind: 'images', items },
  }));
  await expect.poll(async () => {
    const status = await json<Job>(await request.get(`/api/v1/jobs/${job.job_id}`));
    return { state: status.state, result: status.result };
  }, { timeout: 15000 }).toEqual({ state: 'succeeded', result: { succeeded: 8, skipped: 0, conflict: 0, failed: 0 } });
  await expect(await request.put(`/api/v1/workspaces/${wid}/view-state`, {
    data: { viewer_mode: 'patch', selected_collection_id: collectionId, slide_view: { slide_ref: slideRef } },
  })).toBeOK();
  const patches = await json<{ items: Patch[]; total: number }>(await request.post(`/api/v1/workspaces/${wid}/patches/query`, { data: {} }));
  expect(patches.total).toBe(8);
  return { wid, patches: patches.items, slideRef };
}
