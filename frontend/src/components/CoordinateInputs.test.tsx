import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { CoordinateExport, CoordinateSplit } from './CoordinateInputs';
import type { CoordinateCollection, CoordinateOperation, SplitOptions } from '../api/coordinates';
import type { Resource } from '../api/types';

afterEach(cleanup);
const ref = { source_id: 'source', slide_id: 'slide', content_version: 'version' };
const resource: Resource = {
  kind: 'slide', ...ref, relative_locator: 'A.svs', version_strength: 'test',
  metadata: { mpp_x: .25, mpp_y: .25, objective_power: 40, dimensions_l0: [2000, 1500], native_levels: [
    { level: 0, scale_x: 1, scale_y: 1, dimensions_px: [2000, 1500] },
    { level: 1, scale_x: 2.5, scale_y: 2.5, dimensions_px: [800, 600] },
    { level: 2, scale_x: 8, scale_y: 8, dimensions_px: [250, 188] },
  ] },
};
const result: CoordinateOperation = { operation_id: 'operation', state: 'queued', processed: 0, total: null, result: null, error: null };
const start = async (request: () => Promise<CoordinateOperation>) => { await request(); };

it('requires a native level and previews its actual scale and rounded window', () => {
  render(<CoordinateSplit resource={resource} slideRef={ref} roi={undefined} busy={false} start={start} onRoiTool={() => {}} splitRequest={vi.fn()} />);
  const submit = screen.getByRole('button', { name: '确认参数并切分' });
  expect(submit).toBeDisabled();
  expect(screen.getAllByRole('option').filter(option => option.textContent?.includes('Level ')).map(option => option.textContent)).toEqual([
    'Level 0 · 40× · 降采样 1 倍', 'Level 1 · 16× · 降采样 2.5 倍', 'Level 2 · 5× · 降采样 8 倍',
  ]);
  fireEvent.change(screen.getByLabelText('原生金字塔层'), { target: { value: '1' } });
  fireEvent.change(screen.getByLabelText('Patch 边长（所选层像素）'), { target: { value: '5' } });
  expect(screen.getByText('12 × 12 px')).toBeInTheDocument();
  expect(screen.getByText('0.625 µm/px')).toBeInTheDocument();
  expect(submit).toBeEnabled();
});

it('lists an unsupported native level without making it selectable', () => {
  const anisotropic = { ...resource, metadata: { ...resource.metadata, native_levels: [
    resource.metadata.native_levels![0],
    { level: 1, scale_x: 2, scale_y: 3, dimensions_px: [1000, 500] as [number, number] },
  ] } };
  render(<CoordinateSplit resource={anisotropic} slideRef={ref} roi={undefined} busy={false} start={start} onRoiTool={() => {}} splitRequest={vi.fn()} />);
  expect(screen.getByRole('option', { name: /Level 0/ })).toBeEnabled();
  expect(screen.getByRole('option', { name: /Level 1.*无法生成方形 Patch/ })).toBeDisabled();
  expect(screen.queryByRole('option', { name: /Level 2/ })).toBeNull();
});

it('uses the level without inventing a magnification when objective metadata is absent', () => {
  const uncalibrated = { ...resource, metadata: { ...resource.metadata, objective_power: null, mpp_x: null } };
  render(<CoordinateSplit resource={uncalibrated} slideRef={ref} roi={undefined} busy={false} start={start} onRoiTool={() => {}} splitRequest={vi.fn()} />);
  fireEvent.change(screen.getByLabelText('原生金字塔层'), { target: { value: '1' } });
  expect(screen.getByRole('option', { name: 'Level 1 · 降采样 2.5 倍' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '确认参数并切分' })).toBeDisabled();
  fireEvent.change(screen.getByLabelText('原生 MPP'), { target: { value: '0.25' } });
  expect(screen.getByRole('button', { name: '确认参数并切分' })).toBeEnabled();
});

it('submits the selected level, pixel size, stride and ROI', async () => {
  const split = vi.fn(async (_options: SplitOptions) => result), roi = { x: 300, y: 200, width: 800, height: 700 };
  render(<CoordinateSplit resource={resource} slideRef={ref} roi={roi} busy={false} start={start} onRoiTool={() => {}} splitRequest={split} />);
  fireEvent.change(screen.getByLabelText('原生金字塔层'), { target: { value: '1' } });
  fireEvent.change(screen.getByLabelText('指定步长（level-0 px，可选）'), { target: { value: '100' } });
  fireEvent.change(screen.getByLabelText('切分范围'), { target: { value: 'roi' } });
  fireEvent.click(screen.getByText('确认参数并切分'));
  await waitFor(() => expect(split).toHaveBeenCalledExactlyOnceWith({ slide_ref: ref, native_level: 1,
    reference_size: 224, tissue_threshold: .1, stride: 100, roi }));
});

it('shows export failure and cancellation inside the dialog', () => {
  const collection = { collection_id: 'collection', name: 'A', count: 3, extension_reasons: [] } as unknown as CoordinateCollection;
  const cancel = vi.fn();
  render(<CoordinateExport collection={collection} collections={[]} parentFields={[]} busy error={new Error('Target already exists')} operation={{ ...result, state: 'running', total: 3 }} cancel={cancel} start={start} close={() => {}} exportRequest={vi.fn()} />);
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByText('Target already exists')).toBeTruthy();
  fireEvent.click(within(dialog).getByText('取消操作'));
  expect(cancel).toHaveBeenCalledOnce();
});
