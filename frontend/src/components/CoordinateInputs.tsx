import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { CoordinateCollection, CoordinateOperation, CoordinatesApi, SplitOptions } from '../api/coordinates';
import type { Resource, SlideRef } from '../api/types';
import { ErrorNotice, Modal, submit } from './shared';

type Start = (request: () => Promise<CoordinateOperation>, label: string) => Promise<void>;
function OperationFeedback({ operation, cancel }: { operation?: CoordinateOperation | null; cancel?: () => void }) {
  if (!operation) return null;
  const active = operation.state === 'queued' || operation.state === 'running';
  return <>
    {active && <div className="coordinate-progress" role="status"><span>{operation.state === 'queued' ? '排队中' : '处理中'} · {operation.processed}{operation.total !== null ? ` / ${operation.total}` : ''}</span>{cancel && <button type="button" onClick={cancel}>取消操作</button>}</div>}
    {operation.state === 'cancelled' && <p className="coordinate-notice" role="status">操作已取消，可调整参数后重试。</p>}
    {!!operation.result?.errors?.length && <div className="coordinate-warning" role="alert">{operation.result.errors.map((item, index) => <p key={index}>{item.path}：{item.message}</p>)}</div>}
  </>;
}
export function CoordinateOpen({ wid, api, busy, error, operation, cancel, start, openSlide, close, slideOnly = false }: {
  wid: string; api: CoordinatesApi; busy: boolean; error: unknown; operation?: CoordinateOperation | null; cancel?: () => void; start: Start;
  openSlide: (path: string) => Promise<void>; close: () => void; slideOnly?: boolean;
}) {
  const [path, setPath] = useState(''), [wsi, setWsi] = useState(''), [h5, setH5] = useState<string[]>([]);
  const [policy, setPolicy] = useState<'skip' | 'keep'>('skip');
  const files = useQuery({ queryKey: ['coordinate-files', wid, path], queryFn: ({ signal }) => api.files(wid, path, signal), retry: false });
  const choices = files.data?.files.filter(file => slideOnly ? file.kind === 'slide' : file.kind !== 'manifest') ?? [];
  return <Modal title={slideOnly ? '打开 WSI' : '打开 WSI 与 H5'} close={() => { if (!busy) close(); }} wide>
    {!slideOnly && <p className="form-description">选择当前服务工作区内的一张 WSI 和一个或多个 H5。单张打开信任选定关系；image_uid 原样保留，仅检查坐标与尺度。</p>}
    <div className="coordinate-file-location"><button type="button" disabled={busy || !path} onClick={() => setPath('')}>工作区根目录</button><button type="button" disabled={busy || files.data?.parent == null} onClick={() => setPath(files.data!.parent!)}>上级目录</button><code>{path || '/'}</code></div>
    <ErrorNotice error={files.error} retry={() => void files.refetch()} />
    {files.isPending && <p role="status">读取服务文件…</p>}
    <div className="coordinate-file-list">
      {files.data?.directories.map(directory => <button type="button" key={directory.path} disabled={busy} onClick={() => setPath(directory.path)}>文件夹 / {directory.name}</button>)}
      {choices.map(file => <label key={file.path} className="coordinate-file-choice"><input type={file.kind === 'slide' ? 'radio' : 'checkbox'} name={file.kind === 'slide' ? 'selected-wsi' : undefined} disabled={busy} checked={file.kind === 'slide' ? wsi === file.path : h5.includes(file.path)} onChange={event => {
        if (file.kind === 'slide') setWsi(file.path);
        else setH5(previous => event.target.checked ? [...previous, file.path] : previous.filter(item => item !== file.path));
      }} /><span className="version-chip">{file.kind === 'slide' ? 'WSI' : 'H5'}</span><span>{file.name}</span></label>)}
      {files.data && !files.data.directories.length && !choices.length && <p className="muted">{slideOnly ? '此目录没有 WSI。' : '此目录没有 WSI 或 H5。'}</p>}
    </div>
    <p className="small coordinate-selection-paths">WSI：{wsi || '未选择'}{!slideOnly && <><br />H5：{h5.length ? h5.join('、') : '未选择，可先浏览 Slide'}</>}</p>
    {!slideOnly && <label>异常坐标处理<select value={policy} disabled={busy} onChange={e => setPolicy(e.target.value as 'skip' | 'keep')}><option value="skip">告警并跳过异常行打开（默认）</option><option value="keep">保留异常行，在画布中删除处理</option></select></label>}
    <ErrorNotice error={error} />
    <OperationFeedback operation={operation} cancel={cancel} />
    <div className="form-actions">
      <button type="button" disabled={busy} onClick={close}>取消</button>
      <button type="button" className={slideOnly ? 'primary' : undefined} disabled={busy || !wsi} onClick={() => { void openSlide(wsi); }}>{slideOnly ? '打开 WSI' : '只浏览 WSI'}</button>
      {!slideOnly && <button type="button" className="primary" disabled={busy || !wsi || !h5.length} onClick={() => { void start(() => api.open(wid, wsi, h5, policy), '读取 WSI / H5'); }}>打开坐标集（{h5.length}）</button>}
    </div>
  </Modal>;
}

export function CoordinateSplit({ resource, slideRef, roi, busy, start, onRoiTool, splitRequest }: {
  resource: Resource; slideRef: SlideRef; roi: SplitOptions['roi']; busy: boolean; start: Start; onRoiTool: () => void;
  splitRequest: (options: SplitOptions) => Promise<CoordinateOperation>;
}) {
  const [selectedLevel, setSelectedLevel] = useState('');
  const [size, setSize] = useState('224'), [native, setNative] = useState('');
  const [threshold, setThreshold] = useState('0.10'), [overlap, setOverlap] = useState('0'), [stride, setStride] = useState('');
  const [scope, setScope] = useState('full'), [uid, setUid] = useState('');
  const { native_levels, mpp_x, mpp_y, objective_power } = resource.metadata;
  const levels = native_levels ?? [];
  const level = levels.find(level => String(level.level) === selectedLevel && level.scale_x === level.scale_y);
  const objective = objective_power ?? 0;
  const missingMpp = mpp_x == null || mpp_y == null;
  const nativeX = mpp_x ?? Number(native), nativeY = mpp_y ?? Number(native);
  const calibrated = nativeX > 0 && nativeY > 0;
  const compatibleMpp = calibrated && Math.abs(nativeY / nativeX - 1) <= .01 + 1e-12;
  const patchSize = Number(size), validSize = Number.isInteger(patchSize) && patchSize >= 1 && patchSize <= 4096;
  const mpp = level && calibrated ? level.scale_x * nativeX : null;
  const extent = level && validSize ? pythonRound(mpp === null ? patchSize * level.scale_x : patchSize * mpp / nativeX) : null;
  const canSplit = !busy && !!level && validSize && compatibleMpp && (scope !== 'roi' || !!roi);
  const format = (n: number) => Number(n.toPrecision(5)).toString();

  return <section className="coordinate-split"><h2>切分为 Patch</h2><p className="small muted">{resource.display_name || resource.relative_locator}</p>
    <form onSubmit={submit(() => {
      if (!canSplit || !level) return;
      const options: SplitOptions = {
        slide_ref: slideRef,
        native_level: level.level,
        reference_size: patchSize,
        tissue_threshold: Number(threshold),
        ...(stride ? { stride: Number(stride) } : { overlap: Number(overlap) }),
        ...(uid.trim() ? { image_uid: uid.trim() } : {}),
        ...(missingMpp ? { native_mpp: Number(native) } : {}),
        ...(scope === 'roi' ? { roi } : {}),
      };
      void start(() => splitRequest(options), '生成 Patch 集合');
    })}>
      <fieldset className="split-spec">
        <legend>Patch 规格</legend>
        <label>原生金字塔层
          <select aria-label="原生金字塔层" required value={selectedLevel} disabled={busy || !levels.length} onChange={e => setSelectedLevel(e.target.value)}>
            <option value="" disabled>选择 WSI 层级</option>
            {levels.map(level => <option key={level.level} value={level.level} disabled={level.scale_x !== level.scale_y}>
              Level {level.level} · {level.scale_x === level.scale_y
                ? `${objective > 0 ? `${format(objective / level.scale_x)}× · ` : ''}降采样 ${format(level.scale_x)} 倍`
                : '两轴降采样不同，无法生成方形 Patch'}
            </option>)}
          </select>
        </label>
        {!levels.length && <p className="field-hint" role="status">无法读取可用的原生层级。重新打开 WSI 后再试。</p>}
        {objective <= 0 && levels.length > 0 && <p className="field-hint">WSI 缺少扫描物镜信息，可按层级和降采样比例选择。</p>}
        <label>Patch 边长（所选层像素）<input type="number" required min="1" max="4096" step="1" value={size} disabled={busy} onChange={e => setSize(e.target.value)} /></label>
        {missingMpp && <label>原生 MPP（µm/px，补充缺失的标定）<input type="number" aria-label="原生 MPP" required min="0.001" step="any" disabled={busy} value={native} onChange={e => setNative(e.target.value)} /></label>}
        {calibrated && !compatibleMpp && <p className="coordinate-warning" role="alert">X、Y 方向的原生 MPP 差异超过 1%，无法生成兼容的方形 Patch。</p>}
        {level && extent !== null && <dl className="split-spec-summary" aria-label="所选 Patch 规格" aria-live="polite">
          <div><dt>原生 Patch</dt><dd>{patchSize} × {patchSize} px</dd></div>
          <div><dt>level-0 窗口</dt><dd>{extent} × {extent} px</dd></div>
          {mpp !== null && <div><dt>该层 MPP</dt><dd>{format(mpp)} µm/px</dd></div>}
        </dl>}
      </fieldset>
      <label>切分范围<select value={scope} disabled={busy} onChange={e => setScope(e.target.value)}><option value="full">全片组织区域</option><option value="roi">矩形 ROI</option></select></label>
      {scope === 'roi' && <div className="coordinate-roi"><button type="button" disabled={busy} onClick={onRoiTool}>在画布框选 ROI</button><p className="small">{roi ? `x=${roi.x}, y=${roi.y} · ${roi.width} × ${roi.height}` : '尚未框选，拖拽确定矩形范围'}</p></div>}
      <div className="form-grid"><label>组织比例阈值<input aria-label="组织比例阈值" type="number" required min="0" max="1" step="0.01" value={threshold} disabled={busy} onChange={e => setThreshold(e.target.value)} /></label><label>重叠率（0–0.99）<input aria-label="重叠率" type="number" required min="0" max="0.99" step="0.01" value={overlap} disabled={busy || !!stride} onChange={e => setOverlap(e.target.value)} /></label></div>
      <label>指定步长（level-0 px，可选）<input type="number" min="1" step="1" value={stride} disabled={busy} onChange={e => setStride(e.target.value)} placeholder="留空按重叠率计算" /></label>
      <label>image_uid（可选）<input value={uid} disabled={busy} onChange={e => setUid(e.target.value)} placeholder="默认使用 WSI 文件名，不含扩展名" /></label>
      <p className="field-hint">前景检测先分割全片概览，再在合适的原生层细化组织边缘和疑似区域。</p>
      <div className="form-actions"><button type="submit" className="primary" disabled={!canSplit}>确认参数并切分</button></div>
    </form>
  </section>;
}

// Match the integer level-0 window rounding used by the H5 writer.
function pythonRound(value: number): number {
  const base = Math.floor(value), fraction = value - base;
  return fraction === 0.5 ? base % 2 === 0 ? base : base + 1 : Math.round(value);
}

export function CoordinateExport({ collection, collections, busy, error, operation, cancel, start, close, exportRequest, parentFields }: {
  collection: CoordinateCollection; collections: CoordinateCollection[]; busy: boolean; error?: unknown; operation?: CoordinateOperation | null; cancel?: () => void; start: Start; close: () => void; parentFields: string[];
  exportRequest: (options: { filename: string; save: boolean; skip_anomalies: boolean; extended: boolean; parents?: Record<string, string> }) => Promise<CoordinateOperation>;
}) {
  const [filename, setFilename] = useState(`${collection.name.replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_') || 'coordinates'}-edited.h5`);
  const [save, setSave] = useState(false), [skip, setSkip] = useState(false), [extended, setExtended] = useState(false);
  const [parents, setParents] = useState<Record<string, string>>({});
  const fields = [...new Set([...parentFields, ...Object.keys(parents)])];
  return <Modal title="导出 H5" close={() => { if (!busy) close(); }}>
    <p>导出「{collection.name}」的全部 {collection.count} 行，包括新增行。</p>
    <ErrorNotice error={error} />
    <OperationFeedback operation={operation} cancel={cancel} />
    <form onSubmit={submit(() => { void start(() => exportRequest({ filename, save, skip_anomalies: skip, extended, ...(Object.keys(parents).length ? { parents } : {}) }), '导出 H5'); })}>
      <label>新文件名<input required value={filename} disabled={busy} onChange={e => setFilename(e.target.value)} /></label>
      <label>保存位置<select value={save ? 'workspace' : 'download'} disabled={busy} onChange={e => setSave(e.target.value === 'workspace')}><option value="download">下载到浏览器</option><option value="workspace">另存到当前服务工作区根目录</option></select></label>
      <p className="field-hint">生成新文件；文件名已存在时拒绝覆盖。普通输出保留 PathoDynamics 根数据集与属性。</p>
      <label className="coordinate-check"><input type="checkbox" checked={skip} disabled={busy} onChange={e => setSkip(e.target.checked)} />明确跳过仍保留的异常行（所有数组使用同一掩码）</label>
      {!!collection.extension_reasons.length && <div className="coordinate-warning"><p>需要扩展的原因：{collection.extension_reasons.join('；')}</p><label className="coordinate-check"><input type="checkbox" checked={extended} disabled={busy} onChange={e => setExtended(e.target.checked)} />明确选择扩展导出</label></div>}
      <details><summary>父行关系（默认保持原粗 H5 行索引）</summary><p className="field-hint">仅在明确用编辑后粗集合替换原父目标时选择。无唯一完整包含项写 -1。</p>{fields.map(field => <label key={field}>{field}<select value={parents[field] || ''} disabled={busy} onChange={e => setParents(previous => { const next = { ...previous }; if (e.target.value) next[field] = e.target.value; else delete next[field]; return next; })}><option value="">保持原目标</option>{collections.filter(item => item.collection_id !== collection.collection_id && item.slide_ref.source_id === collection.slide_ref.source_id && item.slide_ref.slide_id === collection.slide_ref.slide_id).map(item => <option value={item.collection_id} key={item.collection_id}>{item.name}</option>)}</select></label>)}{!fields.length && <p className="small muted">当前集合没有 parent_* 字段。</p>}</details>
      <div className="form-actions"><button type="button" disabled={busy} onClick={close}>取消</button><button type="submit" className="primary" disabled={busy || !filename.trim() || !!collection.extension_reasons.length && !extended}>导出新 H5</button></div>
    </form>
  </Modal>;
}
