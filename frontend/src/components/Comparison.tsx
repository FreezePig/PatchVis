import { useQueries } from '@tanstack/react-query';
import { useApi } from '../api/service-context';
import { stable } from '../state/identity';
import { useWorkbench } from '../state/workbench';
import { GuardedImage } from './GuardedImage';
import { PatchSampling } from './PatchSampling';
import { ErrorNotice } from './shared';

export function Comparison() {
  const api = useApi(), { pixelUrl } = api;
  const wid = useWorkbench(s => s.workspace)!, ids = useWorkbench(s => s.comparison), epoch = useWorkbench(s => s.epoch), mode = useWorkbench(s => s.mode);
  const results = useQueries({ queries: ids.map(id => ({ queryKey: ['compare-patch', wid, id, epoch], queryFn: ({ signal }: { signal: AbortSignal }) => api.patch(wid, id, signal), retry: false })) });
  if (!ids.length || mode !== 'patch') return null;
  return <section className="comparison-panel" aria-label="图像比较" data-testid="comparison"><div className="section-heading"><h2>比较 <span className="muted small">{ids.length} / 8</span></h2><button type="button" className="quiet" onClick={() => useWorkbench.getState().clearComparison()}>清空比较</button></div><div className="comparison-grid">{ids.map((id, index) => {
    const result = results[index], patch = result.data;
    const key = stable({ workspace: wid, mode, epoch, patch: id, pixel: patch?.current_pixel_version, resource: patch?.pixel?.source });
    const valid = () => { const s = useWorkbench.getState(); return s.workspace === wid && s.mode === mode && s.epoch === epoch && s.comparison.includes(id); };
    return <article key={id}><div className="section-heading"><button type="button" className="text-button" onClick={() => useWorkbench.getState().selectPatch(id)}>{patch?.external_patch_id ?? id}</button><button type="button" className="icon-button" aria-label={`移除比较 ${patch?.external_patch_id ?? id}`} onClick={() => useWorkbench.getState().toggleComparison(id)}>×</button></div><ErrorNotice error={result.error} retry={() => void result.refetch()} />{patch && <GuardedImage src={pixelUrl(wid, patch)} identity={key} alt={`比较 ${patch.external_patch_id}`} valid={valid} className="comparison-image" />}{patch && <PatchSampling patch={patch} compact />}{result.isPending && <p role="status">读取图像…</p>}</article>;
  })}</div></section>;
}
