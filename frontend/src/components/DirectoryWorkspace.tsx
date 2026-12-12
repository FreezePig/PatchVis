import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { DirectoryWorkspace } from '../api/types';
import { useApi, useCurrentService } from '../api/service-context';
import { ErrorNotice, Modal, submit, useAction } from './shared';

export function NewDirectoryWorkspace({ close, created, supportsPatchWorkspaces = true }: { close: () => void; created: (result: DirectoryWorkspace) => Promise<void>; supportsPatchWorkspaces?: boolean; supportsPathodynamicsH5?: boolean }) {
  const api = useApi(), server = useCurrentService(), action = useAction();
  const [name, setName] = useState(''), [directory, setDirectory] = useState(''), [picking, setPicking] = useState(true);
  return <Modal title="新建工作区" close={() => { if (!action.busy) close(); }} wide>
    <form onSubmit={submit(() => void action.run(async () => { if (!name.trim() || !directory) throw new Error('请填写工作区名称并选择工作目录。'); const result = await api.createDirectoryWorkspace(name.trim(), directory); await created(result); }))}>
      <p className="form-description">在 <strong>{server.name}</strong> 创建工作区，原文件保留在所选目录中。</p>
      <div className="workspace-input-guide"><p><strong>单张直接打开：</strong>创建后选择一张 WSI 与一个或多个 H5，无需 JSON。</p><p><strong>批量打开：</strong>根目录提供 <code>patchvis.json</code>，只需填写 <code>wsi_dir</code> 与 <code>h5_dir</code>；默认只扫描直属文件，也可用 <code>pairs</code> 指定配对。</p><p><strong>Slide 切分：</strong>选择 WSI 的原生金字塔层、Patch 边长与切分范围。</p>{!supportsPatchWorkspaces && <p className="field-hint">当前服务需要更新后才能使用坐标集合。</p>}</div>
      <label>工作区名称<input required maxLength={200} value={name} onChange={e => setName(e.target.value)} autoComplete="off" disabled={action.busy} /></label>
      <label htmlFor="workspace-directory">工作目录</label><div className="directory-selection"><input id="workspace-directory" required readOnly value={directory} placeholder={`选择${server.kind === 'local' ? '本地' : server.name}目录`} title={directory} /><button type="button" disabled={action.busy} onClick={() => setPicking(value => !value)}>{picking ? '收起目录' : '浏览目录'}</button></div>
      {picking && <DirectoryBrowser initialPath={directory || undefined} disabled={action.busy} select={path => { setDirectory(path); setPicking(false); }} />}
      <ErrorNotice error={action.error} />
      <div className="form-actions"><button type="button" disabled={action.busy} onClick={close}>取消</button><button type="submit" className="primary" disabled={action.busy || !name.trim() || !directory}>{action.busy ? '正在创建…' : '创建工作区'}</button></div>
    </form>
  </Modal>;
}

function DirectoryBrowser({ initialPath, disabled, select }: { initialPath?: string; disabled: boolean; select: (path: string) => void }) {
  const api = useApi(), server = useCurrentService();
  const [path, setPath] = useState<string | undefined>(initialPath), [draft, setDraft] = useState(initialPath ?? '');
  const listing = useQuery({ queryKey: ['directories', path], queryFn: ({ signal }) => api.directories(path, signal), retry: false });
  useEffect(() => { if (listing.data) setDraft(listing.data.path ?? ''); }, [listing.data?.path]);
  const navigate = (next?: string) => { setPath(next); setDraft(next ?? ''); };
  const busy = disabled || listing.isFetching;
  return <section className="directory-browser" aria-label={`${server.name}目录浏览`}>
    <div className="directory-browser-heading"><strong>{server.name}的目录</strong><span className="small muted">点击文件夹逐级选择</span></div>
    <p className="directory-instructions">从下方数据目录进入，找到目标文件夹后点击“选择此目录”，无需输入路径。</p>
    <div className="directory-navigation"><button type="button" disabled={busy || !path} onClick={() => navigate()}>数据目录</button><button type="button" aria-label="上级目录" disabled={busy || !listing.data?.parent} onClick={() => navigate(listing.data?.parent ?? undefined)}>上级目录</button></div>
    <ErrorNotice error={listing.error} retry={() => void listing.refetch()} />
    {listing.isFetching && <p role="status" className="small muted">读取目录…</p>}
    {listing.data && <>
      <div className="directory-roots" aria-label="允许的根目录">{listing.data.roots.map(root => <button type="button" data-testid="directory-root" key={root.path} disabled={busy} onClick={() => navigate(root.path)} title={root.path}><strong>{root.name}</strong><span>{root.path}</span></button>)}</div>
      {listing.data.path && <><p className="directory-current" title={listing.data.path}>{listing.data.path}</p>
        <ul className="directory-entries">{listing.data.directories.map(entry => <li key={entry.path}><button type="button" disabled={busy} onClick={() => navigate(entry.path)} title={entry.path}>{entry.name}<span aria-hidden="true">/</span></button></li>)}</ul>
        {!listing.data.directories.length && !listing.isFetching && <p className="small muted">没有子目录，可以直接选择当前目录。</p>}
        <div className="directory-confirm"><button type="button" className="primary" data-testid="use-directory" disabled={busy || !!listing.error} onClick={() => select(listing.data!.path!)}>选择此目录</button></div></>}
      {!listing.data.path && !listing.data.roots.length && <p className="small muted">当前服务没有可浏览的目录，请先配置允许访问的数据根目录。</p>}
    </>}
    <details className="directory-manual"><summary>直接输入路径（可选）</summary><div className="directory-location"><input aria-label="浏览目录路径" value={draft} disabled={disabled} onChange={e => setDraft(e.target.value)} placeholder="已知路径时可直接跳转" onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); if (draft.trim()) navigate(draft.trim()); } }} /><button type="button" disabled={busy || !draft.trim()} onClick={() => navigate(draft.trim())}>打开目录</button></div></details>
  </section>;
}
