import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { errorMessage } from '../api/client';
import { useApi } from '../api/service-context';
import type { Patch } from '../api/types';
import type { Identity } from '../state/identity';
import { eligible, identityKey } from '../state/identity';
import { currentIdentity, isCurrent, useWorkbench } from '../state/workbench';
import { GuardedImage } from './GuardedImage';
import { LocationForm, RegenerateForm } from './PatchForms';
import { SlideContext } from './SlideContext';
import { PatchSampling } from './PatchSampling';
import { Empty, ErrorNotice, Modal, ReadonlyData } from './shared';

interface Editor { type: 'location' | 'regenerate'; patch: Patch; identity: Identity }
export function PatchDetail() {
  const api = useApi(), { pixelUrl } = api;
  const s = useWorkbench(), patch = s.detail, client = useQueryClient();
  const [editor, setEditor] = useState<Editor | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  useEffect(() => { setEditor(null); setError(null); setBusy(false); }, [s.workspace, s.selectedPatch, s.mode]);
  const identity = currentIdentity(), key = identityKey(identity), valid = () => isCurrent(identity) && useWorkbench.getState().mode === 'patch';
  const mutate = async (kind: 'location' | 'delete' | 'regenerate', body?: unknown) => {
    if (!editor || !isCurrent(editor.identity) || !s.workspace) throw new Error('当前选择或版本已改变，请关闭面板后重新打开');
    const wid = s.workspace, pid = editor.patch.patch_id;
    const token = s.beginDetailMutation();
    setBusy(true); setError(null);
    try {
      const updated = kind === 'regenerate' ? await api.regenerate(wid, pid, body) : await api.location(wid, pid, kind === 'delete' ? { expected_binding: editor.patch.current_binding } : body, kind === 'delete');
      if (useWorkbench.getState().acceptDetail(token, updated)) setEditor(null);
      await client.invalidateQueries({ queryKey: ['patches', wid] });
      await client.invalidateQueries({ queryKey: ['compare-patch', wid] });
    } catch (err) {
      if (isCurrent(token)) { setError(errorMessage(err)); useWorkbench.getState().invalidateDetail(); }
      throw err;
    } finally { setBusy(false); }
  };
  return <aside className="detail-pane" data-testid="patch-detail" aria-label="Patch 详情" aria-busy={busy || !!s.selectedPatch && !patch && !s.detailError}>
    <div className="detail-heading"><h2>图像详情</h2>{patch && <span className="version-chip">像素 v{patch.current_pixel_version}</span>}</div>
    <ErrorNotice error={error || s.detailError} retry={() => s.invalidateDetail()} />
    {!s.selectedPatch ? <Empty title="选择一张 patch"><p>查看取图倍率、原图覆盖范围和 Slide 定位；也可勾选多张 patch 比较。</p></Empty> : !patch ? <p className="detail-loading" role="status">{busy ? '更新当前图像…' : s.detailError ? '详情读取失败' : '读取详情…'}</p> : <>
      <h3 className="detail-id">{patch.external_patch_id}</h3>
      <GuardedImage key={key} src={pixelUrl(s.workspace!, patch)} identity={key} alt={`${patch.external_patch_id} 原图`} valid={valid} className="original-image" />
      <div className="image-caption"><span>{patch.pixel.pixel_size_px.join(' × ')} px</span><a href={pixelUrl(s.workspace!, patch)} target="_blank" rel="noreferrer" aria-label={`打开 ${patch.external_patch_id} 原图`}>打开原图</a></div>
      <PatchSampling patch={patch} />
      <div className="detail-actions"><button type="button" onClick={() => setEditor({ type: 'location', patch, identity })}>修正位置</button><button type="button" onClick={() => setEditor({ type: 'regenerate', patch, identity })}>重新取图</button></div>
      <div className="location-status"><span className={`status-dot ${eligible(patch) ? 'connected' : ''}`} />{eligible(patch) ? '有效定位' : ({ unbound: '未绑定位置', incomplete: '坐标不完整', invalid: '坐标无效', stale: '位置待校验' })[patch.location_status] ?? patch.location_status}</div>
      {!!patch.location_issues?.length && <div className="validation-issues" role="status">{patch.location_issues.map((issue, i) => <p key={i}>{typeof issue === 'string' ? issue : JSON.stringify(issue)}</p>)}</div>}
      <SlideContext key={`context:${key}`} patch={patch} />
      <section className="detail-section"><h3>已有字段 <span className="small muted">只读</span></h3><ReadonlyData value={patch.metadata} /></section>
      <details className="detail-section"><summary>来源与像素配方</summary><ReadonlyData value={{ patch_id: patch.patch_id, collection_id: patch.collection_id, source: patch.pixel.source, recipe: patch.pixel.recipe, binding: patch.current_binding, input: patch.input_provenance }} /></details>
    </>}
    {editor && <Modal title={editor.type === 'location' ? '修正显示位置' : '按新配方重新取图'} close={() => { if (!busy) setEditor(null); }}>{editor.type === 'location' ? <LocationForm patch={editor.patch} busy={busy} save={body => mutate('location', body)} remove={() => mutate('delete')} /> : <RegenerateForm patch={editor.patch} busy={busy} save={body => mutate('regenerate', body)} />}</Modal>}
  </aside>;
}
