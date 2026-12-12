import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { Patch } from '../api/types';
import { makePatch } from '../test/fixtures';
import { PatchSampling } from './PatchSampling';

function coordinatePatch(): Patch {
  const patch = makePatch();
  patch.pixel.source = { type: 'slide_region', slide_ref: patch.location!.slide_ref, geometry_l0: { x: 1024, y: 2048, width: 512, height: 512 } };
  patch.pixel.magnification = { target: 20, scan: 40, effective: [20, 20], scan_source: 'workspace' };
  return patch;
}
it('distinguishes extraction magnification, output pixels and original slide footprint', () => {
  const patch = coordinatePatch();
  // A corrected display binding must not replace the historical pixel footprint.
  patch.location!.geometry_l0.width = 1024;
  render(<PatchSampling patch={patch} />);
  expect(screen.getByRole('region', { name: 'Patch 取图参数' })).toHaveTextContent('20×');
  expect(screen.getByText('256 × 256 px')).toBeInTheDocument();
  expect(screen.getByText('512 × 512 px')).toBeInTheDocument();
  expect(screen.getByText('40×（工作区指定）')).toBeInTheDocument();
});
it('does not infer extraction magnification for legacy coordinate recipes or independent images', () => {
  const patch = coordinatePatch(); delete patch.pixel.magnification;
  const view = render(<PatchSampling patch={patch} compact />);
  expect(screen.getByText('Slide 坐标 / 倍率未指定')).toBeInTheDocument();
  view.rerender(<PatchSampling patch={makePatch()} />);
  expect(screen.getByText('独立 patch 图片')).toBeInTheDocument();
  expect(screen.queryByText('20×')).not.toBeInTheDocument();
});
it('reports effective magnification when integer footprint rounding changes the requested scale', () => {
  const patch = coordinatePatch(); patch.pixel.magnification!.effective = [19.98, 19.98];
  render(<PatchSampling patch={patch} />);
  expect(screen.getByText(/实际横 \/ 纵倍率为 19.98× \/ 19.98×/)).toBeInTheDocument();
});

function physicalPatch(): Patch {
  const patch = coordinatePatch(); delete patch.pixel.magnification;
  patch.pixel.pixel_size_px = [224, 224];
  patch.pixel.source = { type: 'slide_region', slide_ref: patch.location!.slide_ref, geometry_l0: { x: 0, y: 0, width: 453, height: 453 } };
  patch.pixel.physical_scale = { source: 'pathodynamics-h5', reference_mpp: 0.5, native_mpp: [0.247, 0.247], effective_mpp: [0.247 * 453 / 224, 0.247 * 453 / 224], field_um: [111.891, 111.891], small_upsampling: false };
  return patch;
}
it('keeps the H5 rounded window and reports physical scale without inventing objective magnification', () => {
  render(<PatchSampling patch={physicalPatch()} />);
  expect(screen.getByText('0.5 µm/px')).toBeInTheDocument();
  expect(screen.getByText('453 × 453 px')).toBeInTheDocument();
  expect(screen.getByText('224 × 224 px')).toBeInTheDocument();
  expect(screen.getByText('111.891 × 111.891 µm')).toBeInTheDocument();
  expect(screen.queryByText('20×')).not.toBeInTheDocument();
  expect(screen.queryByText('旧配方未声明倍率')).not.toBeInTheDocument();
});
it('shows an explicit H5 upsampling flag and only metadata-backed equivalent magnification', () => {
  const patch = physicalPatch();
  Object.assign(patch.pixel.physical_scale!, { small_upsampling: true, objective_power: 40, objective_power_source: 'slide_metadata', effective_magnification: [19.78, 19.78] });
  render(<PatchSampling patch={patch} />);
  expect(screen.getByText('19.78×')).toBeInTheDocument();
  expect(screen.getByText('40×（Slide 元数据）')).toBeInTheDocument();
  expect(screen.getByText(/源文件标记小幅上采样/)).toBeInTheDocument();
});
it('uses MPP as the H5 gallery and comparison label', () => {
  render(<PatchSampling patch={physicalPatch()} compact />);
  expect(screen.getByText('H5 坐标 / 0.5 µm/px')).toBeInTheDocument();
});
