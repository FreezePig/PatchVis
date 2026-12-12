import type { Patch } from '../api/types';

const number = (value: number) => Number(value.toPrecision(6)).toString();
const axes = (values: [number, number]) => values[0] === values[1] ? number(values[0]) : values.map(number).join(' / ');
export function PatchSampling({ patch, compact = false }: { patch: Patch; compact?: boolean }) {
  const source = patch.pixel.source, coordinate = source.type === 'slide_region';
  const mag = patch.pixel.magnification, physical = patch.pixel.physical_scale;
  if (compact) return <span className="patch-sampling-label">{physical ? `H5 坐标 / ${number(physical.reference_mpp)} µm/px` : `${coordinate ? 'Slide 坐标' : '独立图片'}${mag ? ` / ${number(mag.target)}×` : coordinate ? ' / 倍率未指定' : ''}`}</span>;
  const geometry = source.type === 'slide_region' ? source.geometry_l0 : null;
  const rounded = mag && mag.effective.some(value => Math.abs(value - mag.target) > 1e-9);
  return <section className="patch-sampling" aria-label="Patch 取图参数">
    <div className="section-heading"><h3>{physical ? 'H5 物理尺度取图' : coordinate ? 'Slide 坐标取图' : '独立 patch 图片'}</h3>{physical ? <strong>{number(physical.reference_mpp)} µm/px</strong> : mag && <strong>{number(mag.target)}×</strong>}</div>
    {coordinate && <dl>
      <div><dt>输出尺寸</dt><dd>{patch.pixel.pixel_size_px.join(' × ')} px</dd></div>
      <div><dt>原图覆盖</dt><dd>{geometry!.width} × {geometry!.height} px</dd></div>
      <div><dt>原图起点</dt><dd>{geometry!.x}, {geometry!.y}</dd></div>
      {physical ? <>
        <div><dt>物理范围</dt><dd>{physical.field_um.map(number).join(' × ')} µm</dd></div>
        <div><dt>H5 原生 MPP</dt><dd>{axes(physical.native_mpp)} µm/px</dd></div>
        <div><dt>实际输出 MPP</dt><dd>{axes(physical.effective_mpp)} µm/px</dd></div>
        {physical.effective_magnification && <div><dt>等效取图倍率</dt><dd>{axes(physical.effective_magnification)}×</dd></div>}
        {physical.objective_power && <div><dt>扫描倍率</dt><dd>{number(physical.objective_power)}×{physical.objective_power_source === 'workspace' ? '（工作区指定）' : '（Slide 元数据）'}</dd></div>}
      </> : mag ? <div><dt>扫描倍率</dt><dd>{number(mag.scan)}×{mag.scan_source === 'workspace' ? '（工作区指定）' : '（Slide 元数据）'}</dd></div> : <div><dt>取图倍率</dt><dd>旧配方未声明倍率</dd></div>}
    </dl>}
    {!coordinate && <p className="small muted">按图片原有像素显示；位置与倍率不从文件名推断。</p>}
    {physical && <p className="small muted">直接使用 H5 保存的 level-0 窗口，保留上游取整结果；MPP 不换算成假定物镜倍率。</p>}
    {physical?.small_upsampling && <p className="small muted">源文件标记小幅上采样（不超过 1%），不会增加原始扫描细节。</p>}
    {rounded && <p className="small muted">覆盖范围已按整像素向外取整，实际横 / 纵倍率为 {mag.effective.map(value => `${number(value)}×`).join(' / ')}。</p>}
  </section>;
}
