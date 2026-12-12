import { useEffect, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useApi } from '../api/service-context';
import { stable } from '../state/identity';
import { useWorkbench } from '../state/workbench';
import { GuardedImage } from './GuardedImage';
import { Empty, ErrorNotice } from './shared';
import { PatchSampling } from './PatchSampling';
import { PatchWorkspaceFormatModal } from './PatchWorkspaceFormat';

export function Gallery({ onImport }: { onImport: () => void }) {
  const api = useApi(), { pixelUrl } = api;
  const s = useWorkbench(), wid = s.workspace!;
  const [formatOpen, setFormatOpen] = useState(false);
  const [search, setSearch] = useState(s.search), [metaKey, setMetaKey] = useState(s.metadataKey), [metaValue, setMetaValue] = useState(s.metadataValue);
  useEffect(() => { setSearch(s.search); setMetaKey(s.metadataKey); setMetaValue(s.metadataValue); }, [s.search, s.metadataKey, s.metadataValue]);
  const query = useQuery({ queryKey: ['patches', wid, s.collection, s.search, s.metadataKey, s.metadataValue, s.offset], enabled: !!wid && !s.restoring, queryFn: ({ signal }) => api.patches(wid, { ...(s.collection ? { collection_id: s.collection } : {}), ...(s.search ? { search: s.search } : {}), ...(s.metadataKey ? { metadata: { [s.metadataKey]: s.metadataValue } } : {}), offset: s.offset, limit: 100 }, signal), staleTime: 0, retry: false });
  const items = query.data?.items ?? [];
  const cards = useRef<Map<string, HTMLButtonElement>>(new Map());
  const navigate = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !(event.target instanceof HTMLButtonElement) || !event.target.dataset.patchId || !['ArrowRight', 'ArrowLeft', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key) || !items.length) return;
    event.preventDefault();
    const target = event.target;
    const index = items.findIndex(item => item.patch_id === target.dataset.patchId);
    const first = cards.current.get(items[0].patch_id), second = items[1] ? cards.current.get(items[1].patch_id) : null;
    const cardWidth = first?.getBoundingClientRect().width ?? 180;
    const width = event.currentTarget.getBoundingClientRect().width;
    const columns = second && second.getBoundingClientRect().top > (first?.getBoundingClientRect().top ?? 0) ? 1 : Math.max(1, Math.floor((width + 12) / (cardWidth + 12)));
    const delta = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowDown' ? columns : -columns;
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : Math.max(0, Math.min(items.length - 1, index + delta));
    s.selectPatch(items[next].patch_id); cards.current.get(items[next].patch_id)?.focus();
  };
  return <section className="gallery-pane" aria-label="Patch 缩略图库">
    <div className="gallery-heading"><div><h1>Patch 图库</h1><p className="muted small">以 Slide 坐标集为主，兼容独立 patch 图片</p></div><div className="gallery-heading-actions"><button type="button" className="quiet" onClick={() => setFormatOpen(true)}>工作区格式</button><button type="button" onClick={onImport}>导入图片 / 清单</button></div></div>
    <form className="filter-bar" onSubmit={event => { event.preventDefault(); s.setFilter(search.trim(), metaKey.trim(), metaValue.trim()); }}>
      <label className="search-field"><span className="sr-only">搜索 patch ID</span><input placeholder="搜索 patch ID" value={search} onChange={event => setSearch(event.target.value)} aria-label="搜索 patch ID" /></label>
      <details className="metadata-filter"><summary>字段筛选</summary><div><label>字段<input value={metaKey} onChange={event => setMetaKey(event.target.value)} placeholder="existing_label" /></label><label>值<input value={metaValue} onChange={event => setMetaValue(event.target.value)} /></label></div></details>
      <button type="submit">筛选</button><button type="button" className="quiet" aria-label="刷新图库" onClick={() => { void query.refetch(); s.invalidateDetail(); }}>刷新</button>
    </form>
    <ErrorNotice error={query.error} retry={() => void query.refetch()} />
    <div className="gallery-summary"><span>{query.data ? `${query.data.total} 张图像` : '读取集合…'}</span><span>方向键切换 · 勾选比较</span></div>
    <div className="gallery" data-testid="gallery" onKeyDown={navigate} aria-busy={query.isFetching}>
      {query.isPending ? <p className="muted" role="status">正在读取图库…</p> : !items.length && !query.error ? <Empty title={s.search || s.metadataKey ? '没有符合条件的 patch' : '集合中还没有 patch'}>{s.search || s.metadataKey ? <><p>清除搜索和字段条件后可重新查看集合。</p><button type="button" onClick={() => s.setFilter('')}>清除筛选</button></> : <><p>先查看任务报告：上游筛选后可能是有效的空坐标集。首次使用时，在工作目录中提供 Slide、坐标文件和 patchvis.json 后重新扫描；PathoDynamics H5 自带物理尺度，手写 JSON 需声明倍率和输出尺寸。</p><button type="button" className="primary" onClick={() => setFormatOpen(true)}>设置 Slide 与坐标工作区</button><button type="button" className="quiet" onClick={onImport}>导入独立图片 / 旧版清单</button></>}</Empty> : items.map(patch => <article key={`${patch.patch_id}:${patch.current_pixel_version}`} className={`patch-card ${s.selectedPatch === patch.patch_id ? 'is-selected' : ''}`}>
        <button type="button" data-testid={`patch-card-${patch.external_patch_id}`} data-patch-id={patch.patch_id} ref={node => { if (node) cards.current.set(patch.patch_id, node); else cards.current.delete(patch.patch_id); }} className="patch-select" aria-label={`查看 ${patch.external_patch_id}`} aria-pressed={s.selectedPatch === patch.patch_id} onClick={() => s.selectPatch(patch.patch_id)}>
          <GuardedImage src={pixelUrl(wid, patch, 256)} identity={stable({ workspace: wid, patch: patch.patch_id, version: patch.current_pixel_version, resource: patch.pixel?.source })} alt={patch.external_patch_id} lazy retryable={false} className="thumbnail" />
          <span className="patch-name" title={patch.external_patch_id}>{patch.external_patch_id}</span>
          <span className="patch-subline"><span>{patch.pixel?.pixel_size_px?.join(' × ') ?? '原图'}</span><span>v{patch.current_pixel_version}</span></span>
          <PatchSampling patch={patch} compact />
        </button>
        <label className="compare-check"><input type="checkbox" aria-label={`比较 ${patch.external_patch_id}`} checked={s.comparison.includes(patch.patch_id)} disabled={s.comparison.length >= 8 && !s.comparison.includes(patch.patch_id)} onChange={() => s.toggleComparison(patch.patch_id)} /><span>比较</span></label>
      </article>)}
    </div>
    {formatOpen && <PatchWorkspaceFormatModal close={() => setFormatOpen(false)} />}
    <nav className="pagination" aria-label="图库分页"><button type="button" disabled={!s.offset || query.isFetching} onClick={() => s.setOffset(s.offset - 100)}>上一页</button><span>{query.data?.total ? `${s.offset + 1}–${Math.min(s.offset + items.length, query.data.total)} / ${query.data.total}` : '0 / 0'}</span><button type="button" disabled={!query.data || s.offset + 100 >= query.data.total || query.isFetching} onClick={() => s.setOffset(s.offset + 100)}>下一页</button></nav>
  </section>;
}
