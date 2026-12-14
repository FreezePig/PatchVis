import { useEffect, useState } from 'react';
import type { NativeLevel } from '../api/types';
import { MAGNIFICATION_PRESETS, MIN_MAGNIFICATION, formatMagnification, maximumMagnification, nativeLevelZoom } from '../rendering/magnification';
import { ErrorNotice } from './shared';
import { modes, type CacheMode } from '../rendering/tile-policy';

interface Props {
  name: string; power: number | null; manual: boolean; magnification: number | null; opened: boolean;
  metadataLoading: boolean; metadataError: string | null;
  zoom?: (factor: number) => void; fit?: () => void;
  setMagnification: (value: number) => void;
  calibrate: (value: number | null) => void; retryMetadata: () => void;
  hasSlide: boolean; paused: boolean; clearingCache: boolean;
  cacheMode?: { value: CacheMode; selected: CacheMode; change: (next: CacheMode) => void };
  actionMessage: string | null; actionError: string | null;
  clearView: () => void; clearCache: () => void; reload: () => void;
  pyramid?: { levels: NativeLevel[]; imageZoom: number | null; zoomTo: (ratio: number) => void };
}
export function SlideControls({ name, power, manual, magnification, opened, metadataLoading, metadataError, zoom, fit, setMagnification, calibrate, retryMetadata, hasSlide, paused, clearingCache, actionMessage, actionError, clearView, clearCache, reload, pyramid, cacheMode }: Props) {
  const relative = !!pyramid && power === null;
  const displayValue = relative && pyramid.imageZoom !== null ? pyramid.imageZoom * 100 : magnification;
  const levels = (pyramid?.levels ?? []).flatMap(level => {
    const ratio = nativeLevelZoom(level);
    return ratio === null ? [] : [{ ...level, ratio }];
  });
  const [input, setInput] = useState(''), [editing, setEditing] = useState(false), [error, setError] = useState<string | null>(null);
  const [calibration, setCalibration] = useState(power ? String(power) : '');
  useEffect(() => { if (!editing) setInput(magnification === null ? '' : formatMagnification(magnification)); }, [magnification, editing]);
  useEffect(() => { setCalibration(power ? String(power) : ''); setError(null); }, [power]);
  const select = (target: number) => {
    try { setMagnification(target); setError(null); setEditing(false); setInput(formatMagnification(target)); }
    catch (failure) { setError(failure instanceof Error ? failure.message : String(failure)); }
  };
  return <section className="slide-controls" data-testid="slide-controls" aria-label="切片浏览控制">
    <h2>当前切片</h2>
    <p className="current-slide-name" title={name} data-testid="current-slide-name">{name}</p>
    <div className="magnification-heading"><span>{relative ? '当前缩放' : '当前倍率'}</span>{power && magnification !== null && magnification > power * 1.01 && <span className="digital-zoom-label">数字放大</span>}</div>
    <output className="magnification-display" data-testid="slide-magnification" data-value={displayValue ?? ''} aria-label={relative ? '当前相对原图缩放' : '当前放大倍数'} aria-live="off"><strong>{displayValue === null ? '—' : formatMagnification(displayValue)}</strong><span>{relative ? '%' : '×'}</span></output>
    {zoom && fit && <div className="viewer-tools"><button type="button" aria-label="缩小 slide" disabled={!opened} onClick={() => zoom(.67)}>−</button><button type="button" aria-label="放大 slide" disabled={!opened} onClick={() => zoom(1.5)}>＋</button><button type="button" disabled={!opened} onClick={fit}>适应窗口</button></div>}
    {pyramid && levels.length > 0 ? <div className="magnification-presets magnification-levels" role="group" aria-label="浏览原生金字塔层">
      {levels.map(({ level, ratio, scale_x, scale_y }) => {
        const downsample = scale_x === scale_y ? formatMagnification(scale_x) : `${formatMagnification(scale_x)} / ${formatMagnification(scale_y)}`;
        const levelName = `Level ${level}`;
        const label = power ? `${formatMagnification(power * ratio)}×` : levelName;
        return <button type="button" key={level} disabled={!opened} title={`${levelName} · 降采样 ${downsample} 倍`}
          aria-pressed={pyramid.imageZoom !== null && Math.abs(pyramid.imageZoom / ratio - 1) <= .005}
          onClick={() => { pyramid.zoomTo(ratio); setError(null); setEditing(false); }}>
          <span>{label}</span><small>{power ? levelName : `${formatMagnification(scale_x)}∶1`}</small>
        </button>;
      })}
    </div> : <div className="magnification-presets" role="group" aria-label="常用放大倍数">{MAGNIFICATION_PRESETS.map(value => <button type="button" key={value} disabled={!opened || !power} aria-label={`放大到 ${value} 倍`} aria-pressed={magnification !== null && Math.abs(magnification - value) <= Math.max(.01, value * .005)} onClick={() => select(value)}>{value}×</button>)}</div>}
    <form className="magnification-form" onSubmit={event => { event.preventDefault(); select(Number(input)); }}>
      <label htmlFor="slide-magnification-input">指定倍率</label>
      <div><input id="slide-magnification-input" type="number" min={MIN_MAGNIFICATION} max={power ? maximumMagnification(power) : undefined} step="any" placeholder="例如 15" required disabled={!opened || !power} value={input} onFocus={() => setEditing(true)} onKeyDown={event => { if (event.key === 'Escape') { setEditing(false); setInput(magnification === null ? '' : formatMagnification(magnification)); } }} onChange={event => { setEditing(true); setInput(event.target.value); }} /><span aria-hidden="true">×</span><button type="submit" disabled={!opened || !power}>应用</button></div>
    </form>
    <ErrorNotice error={error} />
    {metadataLoading ? <p className="zoom-calibration-note">读取切片倍率…</p> : power ? <p className="zoom-calibration-note">原始 {formatMagnification(power)}×{manual ? '（手动标定）' : '（文件标定）'}</p> : <p className="zoom-calibration-note">{pyramid ? '原始倍率未知。标定后可输入指定倍率。' : '缺少原始倍率，请先标定。'}</p>}
    <ErrorNotice error={metadataError} retry={retryMetadata} />
    <details className="zoom-calibration" open={!power && !metadataLoading}>
      <summary>倍率标定</summary>
      <p>原图像素按 1:1 显示时对应的扫描倍率。未记录时可手动填写；不会修改原图。</p>
      <form onSubmit={event => { event.preventDefault(); const value = Number(calibration); if (Number.isFinite(value) && value > 0 && value <= 1000) calibrate(value); }}>
        <label>原始倍率<input type="number" min="0.1" max="1000" step="any" required placeholder="20 或 40" value={calibration} onChange={event => setCalibration(event.target.value)} /></label>
        <button type="submit">应用标定</button>{manual && <button type="button" className="quiet" onClick={() => calibrate(null)}>使用文件标定</button>}
      </form>
    </details>
    <div className="slide-view-actions" role="group" aria-label="视图与缓存">
      <h3>视图与缓存</h3>
      {cacheMode && <label className="slide-cache-mode">浏览器缓存
        <select value={cacheMode.value} disabled={clearingCache}
          onChange={event => cacheMode.change(event.target.value as CacheMode)}>
          {Object.entries(modes).map(([key, label]) => <option key={key} value={key}>
            {key === 'auto' ? label + '（' + modes[cacheMode.selected] + '）' : label}
          </option>)}
        </select>
      </label>}
      <div className="slide-action-buttons">
        <button type="button" disabled={!hasSlide || paused || clearingCache} onClick={clearView}>清空当前视图</button>
        <button type="button" disabled={clearingCache} onClick={clearCache}>{clearingCache ? '清理中…' : '清理缓存'}</button>
        <button type="button" disabled={!hasSlide || clearingCache} onClick={reload}>重新加载</button>
      </div>
      <p className="slide-action-hint">清空后保留切片与位置，可重新加载。缓存清理作用于本服务的图像缓存，原图与项目数据保留。</p>
      {actionMessage && <p className="slide-action-status" role="status" aria-label="视图操作状态">{actionMessage}</p>}
      <ErrorNotice error={actionError} retry={clearCache} retrying={clearingCache} />
    </div>
    <p className="viewer-hint">拖动平移，滚轮缩放。<br />右下角可查看全图位置。</p>
  </section>;
}
