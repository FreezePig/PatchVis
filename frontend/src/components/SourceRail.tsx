import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useApi, useCurrentService } from '../api/service-context';
import type { DirectoryScan, Resource, Source } from '../api/types';
import { useWorkbench } from '../state/workbench';
import { ErrorNotice, Modal, submit, useAction } from './shared';

export function SourceRail({ onUpload, onAsset, onJobs, slideControlsRef, directory, directorySourceId }: {
  onUpload: () => void; onAsset: (resource: Resource) => void; onJobs?: () => void; slideControlsRef?: (host: HTMLDivElement | null) => void;
  directory?: string | null; directorySourceId?: string | null;
}) {
  const api = useApi(), s = useWorkbench(), wid = s.workspace!, client = useQueryClient();
  const sources = useQuery({ queryKey: ['sources', wid], queryFn: ({ signal }) => api.sources(wid, signal), retry: false });
  const collections = useQuery({ queryKey: ['collections', wid], queryFn: ({ signal }) => api.collections(wid, signal), retry: false });
  const discovery = useQuery({ queryKey: ['directory-discovery', wid], enabled: !!directory && !!directorySourceId,
    queryFn: ({ signal }) => api.discovery(wid, signal), retry: false,
    refetchInterval: query => ['queued', 'running'].includes(query.state.data?.state ?? '') ? 1200 : false });
  const scanning = ['queued', 'running'].includes(discovery.data?.state ?? '');
  const [sourceEditor, setSourceEditor] = useState<Source | 'new' | null>(null), [newCollection, setNewCollection] = useState(false), [name, setName] = useState('');
  const action = useAction(), scanAction = useAction();
  const resourceRefresh = useRef({ wid, at: 0, registered: 0 });
  useEffect(() => {
    const scan = discovery.data;
    if (!scan) return;
    const now = Date.now(), previous = resourceRefresh.current;
    const active = ['queued', 'running'].includes(scan.state);
    // Keep progress responsive without transferring every slide's metadata on
    // every scan tick. Publish the first result and terminal state immediately.
    if (previous.wid !== wid || !active || previous.registered === 0 && scan.registered > 0 || now - previous.at >= 5000) {
      resourceRefresh.current = { wid, at: now, registered: scan.registered };
      for (const key of ['resources', 'jobs', 'collections', 'patches']) void client.invalidateQueries({ queryKey: [key, wid] });
    }
  }, [discovery.data?.registered, discovery.data?.state, discovery.data?.patch_jobs?.length, wid, client]);
  const rescan = () => void scanAction.run(async () => {
    const result = await api.startDiscovery(wid);
    client.setQueryData(['directory-discovery', wid], result);
    await client.invalidateQueries({ queryKey: ['resources', wid] });
  });
  return <div className="source-content">
    {directory && <DirectoryScanStatus scan={discovery.data} error={discovery.error || scanAction.error} busy={scanning || scanAction.busy} rescan={rescan} retry={() => void discovery.refetch()} onJobs={onJobs} />}
    {s.mode === 'slide' && <div className="slide-controls-slot" ref={slideControlsRef} />}
    <details className="rail-collapse" open><summary>数据与集合</summary><div className="rail-content">
      <section><div className="rail-heading"><h2>数据来源</h2><button type="button" className="small-button" aria-label="添加来源" onClick={() => setSourceEditor('new')}>＋</button></div><ErrorNotice error={sources.error} retry={() => void sources.refetch()} />
        {sources.isPending && <p className="small muted" role="status">读取来源…</p>}
        {!sources.data?.items.length && !sources.isPending && <p className="small muted">此工作区尚未设置数据来源。</p>}
        {sources.data?.items.map(source => <SourceItem key={source.source_id} source={source} wid={wid} rebind={() => setSourceEditor(source)} onAsset={onAsset} directorySource={source.source_id === directorySourceId} scanning={scanning} rescan={rescan} />)}
        <button type="button" className="rail-upload" onClick={onUpload}>上传图像 / slide</button>
      </section>
      <section className="collections-section"><div className="rail-heading"><h2>坐标集与图像集</h2><button type="button" className="small-button" aria-label="创建集合" onClick={() => setNewCollection(true)}>＋</button></div><ErrorNotice error={collections.error} retry={() => void collections.refetch()} />
        <button type="button" className={`collection-item ${!s.collection ? 'active' : ''}`} aria-pressed={!s.collection} onClick={() => s.setCollection(null)}><span>全部图像</span><span>{collections.data?.items.reduce((sum, collection) => sum + collection.patch_count, 0) ?? '—'}</span></button>
        {collections.data?.items.map(collection => <button type="button" className={`collection-item ${s.collection === collection.collection_id ? 'active' : ''}`} key={collection.collection_id} aria-pressed={s.collection === collection.collection_id} onClick={() => { s.setCollection(collection.collection_id); s.setMode('patch'); }}><span>{collection.name}</span><span>{collection.patch_count}</span></button>)}
      </section>
      <p className="rail-note">来源文件保留原处。工作区保存图像引用、配方与视图。</p>
    </div></details>
    {sourceEditor && <Modal title={sourceEditor === 'new' ? '添加数据来源' : '重新连接来源'} close={() => setSourceEditor(null)}><SourceForm source={sourceEditor === 'new' ? undefined : sourceEditor} wid={wid} done={() => { void client.invalidateQueries({ queryKey: ['sources', wid] }); void client.invalidateQueries({ queryKey: ['resources', wid] }); s.invalidateDetail(); setSourceEditor(null); }} /></Modal>}
    {newCollection && <Modal title="创建 Patch 集合" close={() => setNewCollection(false)}><form onSubmit={submit(() => void action.run(async () => { const collection = await api.createCollection(wid, name.trim()); await client.invalidateQueries({ queryKey: ['collections', wid] }); s.setCollection(collection.collection_id); setNewCollection(false); setName(''); }))}><label>集合名称<input required value={name} onChange={e => setName(e.target.value)} /></label><ErrorNotice error={action.error} /><div className="form-actions"><button type="submit" className="primary" disabled={action.busy || !name.trim()}>创建集合</button></div></form></Modal>}
  </div>;
}
function DirectoryScanStatus({ scan, error, busy, rescan, retry, onJobs }: { scan?: DirectoryScan; error: unknown; busy: boolean; rescan: () => void; retry: () => void; onJobs?: () => void }) {
  const patch = scan?.input_format === 'patchvis-workspace/1.0';
  const labels = { idle: '尚未扫描目录', queued: patch ? '准备读取工作区…' : '准备识别切片…', running: patch ? '正在读取 Slide 与坐标…' : '正在识别切片…', completed: patch ? '工作区文件读取完成' : '切片识别完成', failed: '目录扫描失败', interrupted: '上次扫描已中断' };
  return <section className="directory-scan" data-testid="directory-scan" aria-label="目录切片识别">
    <div className="section-heading"><h3>{scan ? labels[scan.state] : '读取识别进度…'}</h3><button type="button" className="text-button" disabled={busy} onClick={rescan}>重新扫描</button></div>
    {scan && <><p role="status">{patch ? `已登记 ${scan.registered} 个资源` : `已识别 ${scan.registered} 张切片`}{scan.state === 'running' || scan.state === 'queued' ? ` · 已检查 ${scan.processed}${scan.total !== null ? ` / ${scan.total}` : ''} 个文件` : ''}</p>
      {busy && <progress aria-label="切片识别进度" max={Math.max(1, scan.total ?? scan.processed)} value={scan.processed} />}
      {!patch && scan.state === 'completed' && scan.registered === 0 && <p>该目录没有可读取的切片。</p>}
      {patch && <div className="patch-input-jobs"><p>坐标集 {scan.coordinate_sets ?? 0} 个 / 图片集 {scan.image_sets ?? 0} 个</p><ul>{scan.patch_jobs?.map(job => <li key={job.job_id}><button type="button" className="text-button" onClick={() => { useWorkbench.getState().setCollection(job.collection_id); useWorkbench.getState().setMode('patch'); }}>{job.name}（{job.total} 张{job.reference_mpp !== undefined ? ` / ${job.reference_mpp} µm/px` : job.magnification ? ` / ${job.magnification}×` : ''}{job.parts && job.parts > 1 ? ` / 第 ${job.part}/${job.parts} 批` : ''}）</button></li>)}</ul>{!!scan.patch_jobs?.length && <><p>导入已提交，请在任务中检查逐行结果。</p>{onJobs && <button type="button" className="text-button" onClick={onJobs}>查看导入任务</button>}</>}</div>}
      {!!scan.errors.length && <details className="directory-errors"><summary>{scan.failed || scan.errors.length} 个文件或扫描问题</summary><ul>{scan.errors.map((item, index) => <li key={`${item.relative_locator}:${index}`}><strong>{item.relative_locator || '目录扫描'}</strong><span>{item.message}</span></li>)}</ul></details>}
    </>}
    <ErrorNotice error={error} retry={retry} />
  </section>;
}
function SourceItem({ source, wid, rebind, onAsset, directorySource, scanning, rescan }: {
  source: Source; wid: string; rebind: () => void; onAsset: (resource: Resource) => void;
  directorySource: boolean; scanning: boolean; rescan: () => void;
}) {
  const api = useApi(), server = useCurrentService(), selected = useWorkbench(s => s.slide?.slide_ref);
  const [open, setOpen] = useState(directorySource), [locator, setLocator] = useState(''), [kind, setKind] = useState<'slide' | 'asset'>('slide');
  const action = useAction(), client = useQueryClient();
  const resources = useQuery({ queryKey: ['resources', wid, source.source_id], enabled: open, queryFn: ({ signal }) => api.resources(wid, source.source_id, signal), retry: false });
  const discover = () => {
    if (directorySource) { rescan(); return; }
    void action.run(async () => { const result = await api.discover(wid, source.source_id); await client.invalidateQueries({ queryKey: ['resources', wid, source.source_id] }); if (result.errors?.length) throw new Error(`部分资源无法注册：${result.errors.map(item => typeof item === 'string' ? item : JSON.stringify(item)).join('；')}`); });
  };
  return <div className="source-item"><button type="button" className="source-toggle" onClick={() => setOpen(value => !value)} aria-expanded={open}><span className={`status-dot ${source.connected ? 'connected' : ''}`} /><span>{source.name}</span><span className="expand-symbol">{open ? '−' : '+'}</span></button>
    <div className="source-caption">{source.kind === 'filesystem' ? `${server.name}目录` : '远程资源来源'} <button type="button" className="text-button" disabled={directorySource && scanning} onClick={rebind}>重连</button></div>
    {open && <div className="source-resources"><div className="resource-actions"><span className="small muted">{resources.data ? `${resources.data.items.length} 个资源` : source.root_alias ?? source.source_id}</span><button type="button" className="text-button" disabled={action.busy || directorySource && scanning} onClick={discover}>{directorySource ? scanning ? '识别中…' : '重新扫描' : action.busy ? '发现中…' : '发现资源'}</button></div><ErrorNotice error={action.error || resources.error} retry={() => void resources.refetch()} />
      {resources.isPending && <p className="small" role="status">读取资源…</p>}
      {!resources.data?.items.length && !resources.isPending && <p className="small muted">{directorySource && scanning ? '正在识别目录中的切片…' : '暂无已注册资源。'}</p>}
      <ul className="resource-list">{resources.data?.items.map(resource => <li key={`${resource.kind}:${resource.slide_id ?? resource.asset_id}:${resource.content_version}`}><button type="button" title={resource.relative_locator} aria-pressed={resource.kind === 'slide' && selected?.source_id === resource.source_id && selected?.slide_id === resource.slide_id && selected?.content_version === resource.content_version} onClick={() => {
        if (resource.kind === 'slide' && resource.slide_id) useWorkbench.getState().selectSlide({ source_id: resource.source_id, slide_id: resource.slide_id, content_version: resource.content_version });
        else onAsset(resource);
      }}><span className="resource-kind">{resource.kind === 'slide' ? 'S' : 'P'}</span><span>{resource.display_name || resource.relative_locator || resource.slide_id || resource.asset_id}</span></button></li>)}</ul>
      {source.kind === 'filesystem' && !directorySource && <details className="register-form"><summary>注册文件路径</summary><form onSubmit={submit(() => void action.run(async () => { await api.register(wid, source.source_id, { kind, relative_locator: locator.trim() }); await client.invalidateQueries({ queryKey: ['resources', wid, source.source_id] }); setLocator(''); }))}><label>资源类型<select value={kind} onChange={e => setKind(e.target.value as typeof kind)}><option value="slide">Slide</option><option value="asset">Patch 图像</option></select></label><label>根目录内相对路径<input required value={locator} onChange={e => setLocator(e.target.value)} placeholder="slides/sample.svs" /></label><ErrorNotice error={action.error} /><button type="submit" disabled={action.busy || !locator.trim()}>注册资源</button></form></details>}
    </div>}
  </div>;
}
function SourceForm({ source, wid, done }: { source?: Source; wid: string; done: () => void }) {
  const api = useApi(), server = useCurrentService();
  const [kind, setKind] = useState<Source['kind']>(source?.kind ?? 'filesystem'), [name, setName] = useState(source?.name ?? ''), [path, setPath] = useState(''), [endpoint, setEndpoint] = useState(''), [token, setToken] = useState('');
  const action = useAction();
  return <form onSubmit={submit(() => void action.run(async () => {
    const connection = kind === 'filesystem' ? { root_path: path.trim() } : { endpoint: endpoint.trim(), ...(token ? { token } : {}) };
    if (source) await api.rebindSource(wid, source.source_id, connection); else await api.createSource(wid, { name: name.trim(), kind, ...connection });
    setToken(''); done();
  }))}>
    {!source && <><label>来源名称<input required value={name} onChange={e => setName(e.target.value)} /></label><label>类型<select value={kind} onChange={e => setKind(e.target.value as Source['kind'])}><option value="filesystem">{server.name}文件系统</option><option value="patchvis">远程 PatchVis 资源服务</option></select></label></>}
    {kind === 'filesystem' ? <label>{server.name}根目录<input required value={path} onChange={e => setPath(e.target.value)} placeholder={server.kind === 'local' ? 'C:/data/pathology' : '/data/slides'} /><span className="field-hint">需位于当前服务允许的数据根目录内。</span></label> : <><label>服务地址<input required type="url" value={endpoint} onChange={e => setEndpoint(e.target.value)} placeholder="https://server.example" /></label><label>资源服务令牌<input type="password" autoComplete="off" value={token} onChange={e => setToken(e.target.value)} /><span className="field-hint">凭据由工作区所属服务保存，不写入迁移快照。</span></label></>}
    <ErrorNotice error={action.error} /><div className="form-actions"><button type="submit" className="primary" disabled={action.busy}>{action.busy ? '连接中…' : source ? '重新连接' : '添加来源'}</button></div>
  </form>;
}
