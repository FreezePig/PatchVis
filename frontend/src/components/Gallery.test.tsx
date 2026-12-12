import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import * as client from '../api/client';
import { makePatch, resetWorkbench } from '../test/fixtures';
import { useWorkbench } from '../state/workbench';
import { Gallery } from './Gallery';

beforeEach(() => {
  resetWorkbench();
  vi.spyOn(client, 'imageBlob').mockResolvedValue(new Blob(['image'], { type: 'image/png' }));
});
function mount() { render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Gallery onImport={vi.fn()} /></QueryClientProvider>); }
it('queries at most 100 stable items, selects by keyboard, and keeps form focus safe', async () => {
  const patches = vi.spyOn(api, 'patches').mockResolvedValue({ items: [makePatch(), makePatch({ patch_id: 'p-2', external_patch_id: 'image-002' })], total: 102, offset: 0, limit: 100 });
  mount();
  const first = await screen.findByTestId('patch-card-image-001');
  expect(patches).toHaveBeenCalledWith('w-1', { offset: 0, limit: 100 }, expect.any(AbortSignal));
  first.focus(); fireEvent.keyDown(first, { key: 'ArrowRight' });
  expect(useWorkbench.getState().selectedPatch).toBe('p-2'); expect(screen.getByTestId('patch-card-image-002')).toHaveFocus();
  const input = screen.getByRole('textbox', { name: '搜索 patch ID' }); input.focus(); fireEvent.keyDown(input, { key: 'ArrowLeft' });
  expect(useWorkbench.getState().selectedPatch).toBe('p-2'); expect(input).toHaveFocus();
  fireEvent.click(screen.getByRole('button', { name: '下一页' }));
  await waitFor(() => expect(patches).toHaveBeenLastCalledWith('w-1', { offset: 100, limit: 100 }, expect.any(AbortSignal)));
});
it('updates multi-selection separately from active selection and submits explicit filters', async () => {
  const patches = vi.spyOn(api, 'patches').mockResolvedValue({ items: [makePatch()], total: 1, offset: 0, limit: 100 });
  mount(); await screen.findByTestId('patch-card-image-001');
  fireEvent.click(screen.getByRole('checkbox', { name: '比较 image-001' })); expect(useWorkbench.getState().comparison).toEqual(['p-1']); expect(useWorkbench.getState().selectedPatch).toBeNull();
  fireEvent.change(screen.getByRole('textbox', { name: '搜索 patch ID' }), { target: { value: 'image' } });
  fireEvent.click(screen.getByRole('button', { name: '筛选' }));
  await waitFor(() => expect(patches).toHaveBeenLastCalledWith('w-1', { search: 'image', offset: 0, limit: 100 }, expect.any(AbortSignal)));
});
it('surfaces backend offline errors with a retry', async () => {
  vi.spyOn(api, 'patches').mockRejectedValue(new client.ApiError(0, { code: 'service_unavailable', message: '无法连接服务', retryable: true }));
  mount(); expect(await screen.findByRole('alert')).toHaveTextContent('service_unavailable'); expect(screen.getByRole('button', { name: '重试' })).toBeEnabled();
});
