import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import * as client from '../api/client';
import { deferred } from '../test/fixtures';
import { GuardedImage } from './GuardedImage';

beforeEach(() => { vi.spyOn(client, 'imageBlob'); });
it('drops an old image fetch when the identity changes', async () => {
  const old = deferred<Blob>(), current = deferred<Blob>();
  vi.mocked(client.imageBlob).mockImplementation(url => url === '/old' ? old.promise : current.promise);
  const { rerender } = render(<GuardedImage src="/old" identity="old" alt="图像" />);
  rerender(<GuardedImage src="/new" identity="new" alt="图像" />);
  await act(async () => old.resolve(new Blob(['old'], { type: 'image/png' })));
  expect(screen.queryByAltText('图像')).not.toBeInTheDocument();
  await act(async () => current.resolve(new Blob(['new'], { type: 'image/png' })));
  const image = await screen.findByAltText('图像'); fireEvent.load(image); expect(image).toHaveClass('image-ready');
});
it('guards an image onload event after view eligibility is revoked', async () => {
  vi.mocked(client.imageBlob).mockResolvedValue(new Blob(['image'], { type: 'image/png' }));
  let eligible = true;
  const onReady = vi.fn();
  render(<GuardedImage src="/image" identity="current" alt="上下文" valid={() => eligible} onReady={onReady} />);
  const image = await screen.findByAltText('上下文'); eligible = false; fireEvent.load(image);
  expect(onReady).not.toHaveBeenCalled(); expect(image).not.toHaveClass('image-ready');
});
it('ignores an old DOM load event after image identity and callback change', async () => {
  vi.mocked(client.imageBlob).mockResolvedValue(new Blob(['image'], { type: 'image/png' }));
  const oldReady = vi.fn(), nextReady = vi.fn();
  const { rerender } = render(<GuardedImage src="/old" identity="old" alt="旧图像" onReady={oldReady} />);
  const old = await screen.findByAltText('旧图像');
  rerender(<GuardedImage src="/new" identity="new" alt="新图像" onReady={nextReady} />);
  fireEvent.load(old);
  expect(oldReady).not.toHaveBeenCalled(); expect(nextReady).not.toHaveBeenCalled();
  const current = await screen.findByAltText('新图像'); fireEvent.load(current);
  expect(nextReady).toHaveBeenCalledOnce();
});
it('shows backend image errors and allows a retry', async () => {
  vi.mocked(client.imageBlob).mockRejectedValueOnce(new client.ApiError(409, { code: 'resource_changed', message: '资源版本已改变' })).mockResolvedValueOnce(new Blob(['new'], { type: 'image/png' }));
  render(<GuardedImage src="/image" identity="current" alt="原图" />);
  expect(await screen.findByRole('alert')).toHaveTextContent('resource_changed');
  fireEvent.click(screen.getByRole('button', { name: '重试图像' }));
  await waitFor(() => expect(screen.getByAltText('原图')).toBeInTheDocument());
});
