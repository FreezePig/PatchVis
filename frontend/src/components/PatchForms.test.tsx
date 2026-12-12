import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { makePatch } from '../test/fixtures';
import { LocationForm, RegenerateForm } from './PatchForms';

it('location repair sends the optimistic binding pointer without a pixel recipe', async () => {
  const save = vi.fn().mockResolvedValue(undefined), remove = vi.fn().mockResolvedValue(undefined);
  render(<LocationForm patch={makePatch()} busy={false} save={save} remove={remove} />);
  fireEvent.change(screen.getByRole('spinbutton', { name: /^X$/ }), { target: { value: '200' } });
  fireEvent.click(screen.getByRole('button', { name: '保存位置' }));
  await waitFor(() => expect(save).toHaveBeenCalledWith({ expected_binding: { binding_id: 'binding-a', revision: 1 }, slide_ref: { source_id: 'remote', slide_id: 'slide-1', content_version: 'sv-1' }, geometry_l0: { x: 200, y: 200, width: 1024, height: 1024 } }));
  expect(remove).not.toHaveBeenCalled();
});
it('location delete is an explicit form action and does not submit a new recipe', async () => {
  const save = vi.fn(), remove = vi.fn().mockResolvedValue(undefined);
  render(<LocationForm patch={makePatch()} busy={false} save={save} remove={remove} />);
  fireEvent.click(screen.getByRole('button', { name: '删除位置' })); await waitFor(() => expect(remove).toHaveBeenCalledOnce()); expect(save).not.toHaveBeenCalled();
});
it('regeneration creates an explicit slide recipe and omits binding unless chosen', async () => {
  const patch = makePatch(), save = vi.fn().mockResolvedValue(undefined);
  patch.pixel.source = { type: 'slide_region', slide_ref: patch.location!.slide_ref, geometry_l0: patch.location!.geometry_l0 };
  render(<RegenerateForm patch={patch} busy={false} save={save} />);
  fireEvent.change(screen.getByRole('spinbutton', { name: '输出宽度' }), { target: { value: '128' } });
  fireEvent.click(screen.getByRole('button', { name: '创建像素版本' }));
  await waitFor(() => expect(save).toHaveBeenCalledWith({ expected_pixel_version: 1, source: { type: 'slide_region', slide_ref: patch.location!.slide_ref, geometry_l0: patch.location!.geometry_l0 }, sampling: { output_size_px: [128, 256] } }));
});
it('regeneration only binds the new pixel version when explicitly checked', async () => {
  const patch = makePatch(), save = vi.fn().mockResolvedValue(undefined);
  render(<RegenerateForm patch={patch} busy={false} save={save} />);
  fireEvent.click(screen.getByRole('checkbox', { name: '将上述位置绑定至新像素版本' }));
  fireEvent.click(screen.getByRole('button', { name: '创建像素版本' }));
  await waitFor(() => expect(save).toHaveBeenCalledWith({ expected_pixel_version: 1, source: patch.pixel.source, location: { slide_ref: patch.location!.slide_ref, geometry_l0: patch.location!.geometry_l0 } }));
});
