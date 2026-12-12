import { useState } from 'react';
import type { Geometry, Patch, PixelSource, SlideRef } from '../api/types';
import { ErrorNotice, submit, useAction } from './shared';

interface RegionFields { source: string; id: string; version: string; x: string; y: string; width: string; height: string }
function initial(patch: Patch): RegionFields {
  const location = patch.location, source = patch.pixel.source;
  const ref = location?.slide_ref ?? (source.type === 'slide_region' ? source.slide_ref : null), geometry = location?.geometry_l0 ?? (source.type === 'slide_region' ? source.geometry_l0 : null);
  return { source: ref?.source_id ?? '', id: ref?.slide_id ?? '', version: ref?.content_version ?? '', x: String(geometry?.x ?? 0), y: String(geometry?.y ?? 0), width: String(geometry?.width ?? 256), height: String(geometry?.height ?? 256) };
}
function readRegion(fields: RegionFields): { slide_ref: SlideRef; geometry_l0: Geometry } {
  const geometry_l0 = { x: Number(fields.x), y: Number(fields.y), width: Number(fields.width), height: Number(fields.height) };
  if (!fields.source.trim() || !fields.id.trim() || !fields.version.trim()) throw new Error('请填写完整 slide 来源、ID 与内容版本');
  if (![geometry_l0.x, geometry_l0.y, geometry_l0.width, geometry_l0.height].every(Number.isInteger) || geometry_l0.x < 0 || geometry_l0.y < 0 || geometry_l0.width <= 0 || geometry_l0.height <= 0) throw new Error('区域必须为非负起点和正整数宽高，单位为 level-0 像素');
  return { slide_ref: { source_id: fields.source.trim(), slide_id: fields.id.trim(), content_version: fields.version.trim() }, geometry_l0 };
}
function RegionInputs({ fields, update }: { fields: RegionFields; update: (key: keyof RegionFields, value: string) => void }) {
  return <><div className="form-grid"><label>Slide 来源 ID<input required value={fields.source} onChange={e => update('source', e.target.value)} /></label><label>Slide ID<input required value={fields.id} onChange={e => update('id', e.target.value)} /></label><label className="full-width">内容版本<input required value={fields.version} onChange={e => update('version', e.target.value)} /></label></div><fieldset><legend>Level-0 矩形（像素）</legend><div className="geometry-grid">{(['x', 'y', 'width', 'height'] as const).map(key => <label key={key}>{({ x: 'X', y: 'Y', width: '宽度', height: '高度' })[key]}<input required type="number" step="1" min={key === 'x' || key === 'y' ? 0 : 1} value={fields[key]} onChange={e => update(key, e.target.value)} /></label>)}</div></fieldset></>;
}
export function LocationForm({ patch, save, remove, busy }: { patch: Patch; save: (body: unknown) => Promise<void>; remove: () => Promise<void>; busy: boolean }) {
  const [fields, setFields] = useState(() => initial(patch)), action = useAction();
  return <form onSubmit={submit(() => void action.run(async () => save({ expected_binding: patch.current_binding, ...readRegion(fields) })))}>
    <p className="form-description">修正显示位置。当前图像 v{patch.current_pixel_version} 保持原配方；删除位置后隐藏关联 slide。</p>
    <RegionInputs fields={fields} update={(key, value) => setFields(f => ({ ...f, [key]: value }))} />
    <p className="small muted">生效位置：{patch.current_binding ? `${patch.current_binding.binding_id} / r${patch.current_binding.revision}` : '未绑定'}</p>
    <ErrorNotice error={action.error} />
    <div className="form-actions"><button type="submit" className="primary" disabled={busy || action.busy}>{busy ? '保存中…' : '保存位置'}</button><button type="button" className="danger-button" disabled={!patch.current_binding || busy || action.busy} onClick={() => void action.run(remove)}>删除位置</button></div>
  </form>;
}
export function RegenerateForm({ patch, save, busy }: { patch: Patch; save: (body: unknown) => Promise<void>; busy: boolean }) {
  const [type, setType] = useState<PixelSource['type']>(patch.pixel.source.type), [fields, setFields] = useState(() => initial(patch));
  const asset = patch.pixel.source.type === 'asset' ? patch.pixel.source.asset_ref : null;
  const [assetFields, setAssetFields] = useState({ source_id: asset?.source_id ?? '', asset_id: asset?.asset_id ?? '', content_version: asset?.content_version ?? '' });
  const [width, setWidth] = useState(String(patch.pixel.pixel_size_px[0])), [height, setHeight] = useState(String(patch.pixel.pixel_size_px[1]));
  const [bind, setBind] = useState(false), action = useAction();
  return <form onSubmit={submit(() => void action.run(async () => {
    let source: PixelSource;
    let sampling: { output_size_px: [number, number] } | undefined;
    if (type === 'slide_region') {
      source = { type, ...readRegion(fields) };
      const output: [number, number] = [Number(width), Number(height)];
      if (!output.every(v => Number.isInteger(v) && v > 0)) throw new Error('输出尺寸必须为正整数');
      sampling = { output_size_px: output };
    } else {
      if (!Object.values(assetFields).every(v => v.trim())) throw new Error('请填写完整图像资源引用');
      source = { type, asset_ref: Object.fromEntries(Object.entries(assetFields).map(([k, v]) => [k, v.trim()])) as typeof assetFields };
    }
    await save({ expected_pixel_version: patch.current_pixel_version, source, ...(sampling ? { sampling } : {}), ...(bind ? { location: readRegion(fields) } : {}) });
  }))}>
    <p className="form-description">显式创建 v{patch.current_pixel_version + 1}。指定资源及读取区域，旧像素版本保持不变。</p>
    <label>像素来源<select value={type} onChange={e => setType(e.target.value as PixelSource['type'])}><option value="slide_region">Slide 指定区域</option><option value="asset">独立图像资源</option></select></label>
    {type === 'asset' && <div className="form-grid">{(['source_id', 'asset_id', 'content_version'] as const).map(key => <label key={key}>{({ source_id: '图像来源 ID', asset_id: 'Asset ID', content_version: '内容版本' })[key]}<input required value={assetFields[key]} onChange={e => setAssetFields(f => ({ ...f, [key]: e.target.value }))} /></label>)}</div>}
    {(type === 'slide_region' || bind) && <RegionInputs fields={fields} update={(key, value) => setFields(f => ({ ...f, [key]: value }))} />}
    {type === 'slide_region' && <div className="form-grid"><label>输出宽度<input required type="number" min="1" step="1" value={width} onChange={e => setWidth(e.target.value)} /></label><label>输出高度<input required type="number" min="1" step="1" value={height} onChange={e => setHeight(e.target.value)} /></label></div>}
    <label className="checkbox-label"><input type="checkbox" checked={bind} onChange={e => setBind(e.target.checked)} />将上述位置绑定至新像素版本</label>
    {!bind && <p className="small muted">不绑定时，新版本隐藏关联 slide。</p>}
    <ErrorNotice error={action.error} />
    <div className="form-actions"><button type="submit" className="primary" disabled={busy || action.busy}>{busy ? '读取中…' : '创建像素版本'}</button></div>
  </form>;
}
