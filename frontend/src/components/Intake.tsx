import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useApi } from '../api/service-context';
import type { Resource } from '../api/types';
import { useWorkbench } from '../state/workbench';
import { ErrorNotice, Modal, ReadonlyData, submit, useAction } from './shared';
import { PatchWorkspaceFormat } from './PatchWorkspaceFormat';

type Tab = 'workspace' | 'manifest' | 'upload' | 'snapshot';
export function Intake({ initialTab = 'workspace', close, importedWorkspace, showJobs }: { initialTab?: Tab; close: () => void; importedWorkspace: (id: string) => void; showJobs: () => void }) {
  const api = useApi();
  const wid = useWorkbench(s => s.workspace)!, client = useQueryClient(), action = useAction();
  const [tab, setTab] = useState<Tab>(initialTab), [format, setFormat] = useState('json'), [text, setText] = useState(''), [kind, setKind] = useState('images'), [importId, setImportId] = useState(`import-${crypto.randomUUID()}`), [collection, setCollection] = useState(useWorkbench.getState().collection ?? 'imported-images');
  const [uploadKind, setUploadKind] = useState('asset'), [file, setFile] = useState<File | null>(null), [uploaded, setUploaded] = useState<Resource | null>(null);
  const complete = async () => { await client.invalidateQueries({ queryKey: ['jobs', wid] }); await client.invalidateQueries({ queryKey: ['collections', wid] }); await client.invalidateQueries({ queryKey: ['patches', wid] }); close(); showJobs(); };
  return <Modal title="导入数据" close={close} wide><div className="tab-row" role="tablist" aria-label="导入类型">{([['workspace', 'Slide ＋ 坐标'], ['manifest', 'JSON / CSV 清单'], ['upload', '上传文件'], ['snapshot', '工作区快照']] as const).map(([id, label]) => <button type="button" role="tab" id={`tab-${id}`} aria-controls={`panel-${id}`} aria-selected={tab === id} key={id} disabled={!wid && id !== 'snapshot'} onClick={() => { setTab(id); action.setError(null); }}>{label}</button>)}</div>
    {tab === 'workspace' && <section id="panel-workspace" role="tabpanel" aria-labelledby="tab-workspace"><PatchWorkspaceFormat /><ErrorNotice error={action.error} /><div className="form-actions"><button type="button" className="primary" disabled={action.busy} onClick={() => void action.run(async () => {
      const info = await api.serviceInfo();
      if (!info.capabilities.patch_workspaces) throw new Error('当前服务尚不支持 Slide＋坐标目录格式，请先升级该服务。');
      const scan = await api.startDiscovery(wid);
      client.setQueryData(['directory-discovery', wid], scan);
      await client.invalidateQueries({ queryKey: ['workspaces'] });
      useWorkbench.getState().setMode('patch');
      close();
    })}>{action.busy ? '正在读取…' : '重新读取工作目录'}</button><button type="button" onClick={() => { setTab('upload'); action.setError(null); }}>上传独立 patch 图片</button></div></section>}
    {tab === 'manifest' && <form id="panel-manifest" role="tabpanel" aria-labelledby="tab-manifest" onSubmit={submit(() => void action.run(async () => {
      if (format === 'json') {
        const manifest = JSON.parse(text) as Record<string, unknown>;
        if (!manifest || Array.isArray(manifest) || manifest.schema_version !== '1.0' || !Array.isArray(manifest.items)) throw new Error('需要 schema_version=1.0 且包含 items 的 JSON 清单');
        await api.importManifest(wid, { ...manifest, workspace_id: wid });
      } else await api.importCsv(wid, { import_id: importId.trim(), collection_id: collection.trim(), kind, csv: text });
      await complete();
    }))}>
      <p className="form-description">使用显式资源引用与 external_patch_id。JSON 中的 workspace_id 使用当前工作区，其他字段保持原值。</p>
      <div className="form-grid"><label>清单格式<select value={format} onChange={e => setFormat(e.target.value)}><option value="json">规范 JSON v1</option><option value="csv">CSV</option></select></label><label>读取清单文件<input type="file" accept=".json,.csv,application/json,text/csv" onChange={e => { const selected = e.target.files?.[0]; if (selected) void action.run(async () => { setText(await selected.text()); setFormat(selected.name.toLowerCase().endsWith('.csv') ? 'csv' : 'json'); }); }} /></label></div>
      {format === 'csv' && <div className="form-grid"><label>Import ID<input required value={importId} onChange={e => setImportId(e.target.value)} /></label><label>集合 ID<input required value={collection} onChange={e => setCollection(e.target.value)} /></label><label>清单内容<select value={kind} onChange={e => setKind(e.target.value)}><option value="images">已有图像</option><option value="coordinates">外部坐标</option></select></label></div>}
      <label>清单内容<textarea required rows={12} value={text} onChange={e => setText(e.target.value)} placeholder={format === 'json' ? '{ "schema_version": "1.0", "import_id": "…", "collection_id": "…", "kind": "images", "items": […] }' : 'external_patch_id,image_source_id,image_asset_id,image_content_version'} /></label>
      <ErrorNotice error={action.error} /><div className="form-actions"><button type="submit" className="primary" disabled={action.busy || !text.trim()}>{action.busy ? '提交中…' : '导入清单'}</button></div>
    </form>}
    {tab === 'upload' && <form id="panel-upload" role="tabpanel" aria-labelledby="tab-upload" onSubmit={submit(() => void action.run(async () => { if (!file) throw new Error('请选择文件'); const resource = await api.upload(wid, uploadKind, file); setUploaded(resource); await client.invalidateQueries({ queryKey: ['sources', wid] }); await client.invalidateQueries({ queryKey: ['resources', wid] }); }))}>
      <p className="form-description">文件上传到服务端受管目录，可持久重开。图像上传后可加入集合；slide 上传后可独立浏览。</p>
      <label>文件用途<select value={uploadKind} onChange={e => { setUploadKind(e.target.value); setUploaded(null); }}><option value="asset">Patch 图像</option><option value="slide">Slide</option></select></label><label>选择文件<input required type="file" onChange={e => { setFile(e.target.files?.[0] ?? null); setUploaded(null); }} /></label>
      <ErrorNotice error={action.error} /><div className="form-actions"><button type="submit" className="primary" disabled={action.busy || !file}>{action.busy ? '上传中…' : '上传文件'}</button></div>
      {uploaded && <div className="upload-result"><h3>上传完成</h3><ReadonlyData value={{ source_id: uploaded.source_id, resource_id: uploaded.slide_id ?? uploaded.asset_id, content_version: uploaded.content_version }} />{uploaded.kind === 'slide' && uploaded.slide_id ? <button type="button" onClick={() => { useWorkbench.getState().selectSlide({ source_id: uploaded.source_id, slide_id: uploaded.slide_id!, content_version: uploaded.content_version }); close(); }}>打开 slide</button> : <SingleAssetForm resource={uploaded} wid={wid} done={complete} />}</div>}
    </form>}
    {tab === 'snapshot' && <form id="panel-snapshot" role="tabpanel" aria-labelledby="tab-snapshot" onSubmit={submit(() => void action.run(async () => { const snapshot = JSON.parse(text); if (snapshot.format !== 'patchvis-workspace-snapshot') throw new Error('请选择 PatchVis 工作区快照'); const workspace = await api.importSnapshot(snapshot); await client.invalidateQueries({ queryKey: ['workspaces'] }); close(); importedWorkspace(workspace.workspace_id); }))}>
      <p className="form-description">重建为新工作区，保留原图像引用与视图。原图文件、缓存和凭据需要重新连接。</p><label>选择快照 JSON<input type="file" accept=".json,application/json" onChange={e => { const selected = e.target.files?.[0]; if (selected) void action.run(async () => setText(await selected.text())); }} /></label><label>快照内容<textarea required rows={10} value={text} onChange={e => setText(e.target.value)} /></label><ErrorNotice error={action.error} /><div className="form-actions"><button type="submit" className="primary" disabled={action.busy || !text.trim()}>{action.busy ? '导入中…' : '导入为新工作区'}</button></div>
    </form>}
  </Modal>;
}
export function AssetModal({ resource, close, done }: { resource: Resource; close: () => void; done: () => void }) {
  const wid = useWorkbench(s => s.workspace)!;
  return <Modal title="将图像加入集合" close={close}><SingleAssetForm resource={resource} wid={wid} done={async () => { close(); done(); }} /></Modal>;
}
function SingleAssetForm({ resource, wid, done }: { resource: Resource; wid: string; done: () => Promise<void> }) {
  const api = useApi();
  const [id, setId] = useState(resource.asset_id ?? ''), [collection, setCollection] = useState(useWorkbench.getState().collection ?? 'uploaded-images');
  const [importId] = useState(`import-${crypto.randomUUID()}`), action = useAction();
  return <div className="asset-import-form"><p className="small muted">作为独立图像导入，不推断 slide 位置。</p><label>External patch ID<input required value={id} onChange={e => setId(e.target.value)} /></label><label>集合 ID<input required value={collection} onChange={e => setCollection(e.target.value)} /></label><ErrorNotice error={action.error} /><button type="button" disabled={action.busy || !id.trim() || !collection.trim()} onClick={() => void action.run(async () => { await api.importManifest(wid, { schema_version: '1.0', import_id: importId, workspace_id: wid, collection_id: collection.trim(), kind: 'images', items: [{ external_patch_id: id.trim(), asset_ref: { source_id: resource.source_id, asset_id: resource.asset_id, content_version: resource.content_version } }] }); await done(); })}>加入图库</button></div>;
}
