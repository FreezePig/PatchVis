import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useApi } from '../api/service-context';
import type { Patch } from '../api/types';
import { contextMatches, eligible, identityKey } from '../state/identity';
import { currentIdentity, isCurrent, useWorkbench } from '../state/workbench';
import { GuardedImage } from './GuardedImage';
import { ErrorNotice } from './shared';

export function SlideContext({ patch }: { patch: Patch }) {
  const api = useApi();
  const epoch = useWorkbench(s => s.epoch), wid = useWorkbench(s => s.workspace), mode = useWorkbench(s => s.mode);
  const identity = currentIdentity(), key = identityKey(identity);
  const allowed = mode === 'patch' && !!wid && eligible(patch) && identity.patchId === patch.patch_id && identity.pixelVersion === patch.current_pixel_version;
  const query = useQuery({ queryKey: ['context', key], enabled: allowed, staleTime: 0, gcTime: 0, retry: false, queryFn: async ({ signal }) => ({ identity, context: await api.context(wid!, patch, signal) }) });
  const [readyKey, setReadyKey] = useState<string | null>(null);
  const valid = () => isCurrent(identity) && eligible(useWorkbench.getState().detail) && useWorkbench.getState().mode === 'patch';
  if (!allowed || !isCurrent(identity)) return null;
  const data = query.data;
  const context = data && identityKey(data.identity) === key && contextMatches(data.context, patch) && valid() ? data.context : null;
  return <section className="context-panel" data-testid="slide-context" key={`${epoch}:${key}`} aria-label="关联 slide 定位">
    <div className="section-heading"><h3>关联 slide</h3><span className="small muted">位置 r{patch.current_binding?.revision}</span></div>
    <ErrorNotice error={query.error} retry={() => void query.refetch()} />
    {query.isPending && <p className="muted small" role="status">读取当前位置…</p>}
    {data && !context && <ErrorNotice error="当前位置与返回资源不一致，请刷新详情" />}
    {context && <>
      <div className="context-overview" style={{ aspectRatio: `${context.dimensions_l0[0]} / ${context.dimensions_l0[1]}`, maxWidth: `${320 * context.dimensions_l0[0] / context.dimensions_l0[1]}px` }}>
        <GuardedImage key={`overview:${key}`} src={context.thumbnail_url} identity={key} alt="关联 slide 全图" valid={valid} onReady={() => { if (valid()) setReadyKey(key); }} />
        {readyKey === key && valid() && <div className="patch-footprint" data-testid="patch-overlay" aria-label="patch 在 slide 上的位置" style={{ left: `${context.geometry_l0.x / context.dimensions_l0[0] * 100}%`, top: `${context.geometry_l0.y / context.dimensions_l0[1] * 100}%`, width: `${context.geometry_l0.width / context.dimensions_l0[0] * 100}%`, height: `${context.geometry_l0.height / context.dimensions_l0[1] * 100}%` }} />}
      </div>
      <p className="resource-caption">{context.slide_ref.slide_id} <span>{context.geometry_l0.x}, {context.geometry_l0.y} / {context.geometry_l0.width} × {context.geometry_l0.height} px</span></p>
      <h4>局部上下文</h4>
      <GuardedImage key={`region:${key}`} src={context.region_url} identity={key} alt="当前 patch 的 slide 局部上下文" valid={valid} className="context-region" />
    </>}
  </section>;
}
