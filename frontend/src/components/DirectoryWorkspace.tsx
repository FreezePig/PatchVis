import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ApiError } from '../api/client';
import { coordinateApi } from '../api/coordinates';
import { sourceName, useApi, useCurrentService } from '../api/service-context';
import type { DirectoryEntry, InputListing, OpenKind, OpenResult, Workspace } from '../api/types';
import { ErrorNotice, Modal, type useAction } from './shared';

type Policy = 'skip' | 'keep';
interface OpenDialogProps {
  kind: OpenKind;
  direct: boolean;
  pick?: (policy: Policy) => void;
  action: ReturnType<typeof useAction>;
  workspace?: Workspace;
  chooseService: () => void;
  close: () => void;
  opened: (result: OpenResult, policy: Policy) => Promise<void>;
}

// Older services can only enumerate files below a registered workspace.
function directoryName(path: string) {
  return (path.split(/[\\/]/).filter(Boolean).at(-1)?.trim() || '工作区').slice(0, 200);
}

function explain(error: unknown, files: boolean) {
  if (!(error instanceof ApiError)) return error;
  switch (error.detail.code) {
    case 'root_not_allowed': return files ? '请在同一个可访问的数据目录内选择文件，避免使用链接或快捷方式。'
      : '请选择可访问的文件夹，避免使用链接或快捷方式。';
    case 'picker_disabled':
    case 'picker_unavailable': return '无法使用系统窗口，请在下方浏览可访问的目录。';
    case 'resource_unavailable': return '所选文件或目录已移动，或当前来源无权读取。请重新选择。';
    case 'directory_limit': return '目录内容过多，请返回选择其他目录，或联系管理员调整可访问的目录。';
    case 'coordinate_limit': return '文件或坐标数超过服务限制，请分批打开。';
    case 'invalid_input': return files ? '请选择一张 WSI，可同时选择多个 H5。' : '请选择一个可访问的文件夹。';
    default: return error;
  }
}

export function OpenDialog({ kind, direct, pick, action, workspace, chooseService, close, opened }: OpenDialogProps) {
  const api = useApi(), server = useCurrentService();
  const files = kind === 'files';
  const [legacy, setLegacy] = useState(files && !direct ? workspace : undefined);
  const selectingFiles = files && (direct || !!legacy);
  // Only the initial view auto-enters a sole root. An explicit return always shows the roots.
  const [location, setLocation] = useState<{ path?: string; parent?: string }>();
  const [wsi, setWsi] = useState(''), [h5, setH5] = useState<string[]>([]);
  const [policy, setPolicy] = useState<Policy>('skip');
  const browse = async (path: string | undefined, signal: AbortSignal): Promise<InputListing> => {
    if (legacy) {
      const result = await coordinateApi(api).files(legacy.workspace_id, path ?? '', signal);
      const files = result.files.flatMap(item => item.kind === 'manifest' ? [] : [{ ...item, kind: item.kind }]);
      return { ...result, roots: [], files };
    }
    if (selectingFiles) return api.inputs(path, signal);
    return { ...await api.directories(path, signal), files: [] };
  };
  const roots = useQuery({
    queryKey: ['open-roots', selectingFiles], retry: false, gcTime: 0, enabled: !legacy && !location?.path,
    queryFn: ({ signal }) => browse(undefined, signal),
  });
  const path = !location && !legacy && roots.isSuccess && roots.data.roots.length === 1 ? roots.data.roots[0].path : location?.path;
  const contents = useQuery({
    queryKey: ['open-inputs', selectingFiles, legacy?.workspace_id, path], retry: false, gcTime: 0, enabled: !!legacy || !!path,
    queryFn: ({ signal }) => browse(path, signal),
  });
  const listing = legacy || path ? contents : roots;
  const data = listing.isError ? undefined : listing.data;
  const current = data?.path ?? path;
  const parent = data ? data.parent : location?.parent;
  const busy = action.busy || listing.isFetching;
  const navigate = (next?: string, parent?: string) => {
    action.setError(null);
    setLocation({ path: next, parent });
  };
  const changeDirectory = () => { setLegacy(undefined); setWsi(''); setH5([]); action.setError(null); setLocation(undefined); };
  const openDirectory = async (directory: string) => {
    if (direct) return opened(await api.openWorkspace({ directory }), policy);
    // Refresh before creating to include directories just opened in another tab.
    const { items } = await api.workspaces();
    const existing = items.find(item => item.state === 'ready' && item.directory === directory);
    const target = existing ?? (await api.createDirectoryWorkspace(directoryName(directory), directory)).workspace;
    if (files) {
      setLegacy(target);
      navigate();
    } else {
      if (existing) await api.startDiscovery(target.workspace_id);
      await opened({ workspace: target, wsi: null, h5: [] }, policy);
    }
  };
  const openFiles = async (selected: string[]) => {
    const result = legacy ? { workspace: legacy, wsi, h5: selected } : await api.openWorkspace({ wsi, h5: selected });
    await opened(result, policy);
  };
  const folder = (entry: DirectoryEntry, root = false) => <div className="directory-entry" key={root ? entry.path : entry.name}>
    <button type="button" data-testid={root ? 'directory-root' : undefined} disabled={busy}
      onClick={() => navigate(entry.path, current)}>
      {root ? <><strong>{entry.name}</strong><span>{entry.path}</span></> : <>文件夹 / {entry.name}</>}
    </button>
    {!files && <button type="button" aria-label={`打开目录 ${root ? entry.path : entry.name}`} title={entry.path} disabled={busy}
      onClick={() => void action.run(() => openDirectory(entry.path))}>打开</button>}
  </div>;
  const unavailable = listing.isError || (data && data.path === null && !data.roots.length);
  const anomalyPolicy = <label>异常坐标处理<select aria-label="异常坐标处理" value={policy} disabled={action.busy} onChange={e => setPolicy(e.target.value as Policy)}>
    <option value="skip">告警并跳过异常行（默认）</option><option value="keep">保留异常行，稍后在画布处理</option>
  </select></label>;
  return <Modal title={files ? '打开文件' : '打开工作区'} close={() => { if (!action.busy) close(); }} wide>
    <div className="open-source">
      <strong>{sourceName(server)}</strong>
      <button className="text-button" type="button" disabled={action.busy} onClick={chooseService}>切换来源</button>
    </div>
    <p className="open-hint">{files
      ? '选择一张 WSI，可同时勾选多个 H5。在同一数据目录下切换文件夹会保留选择。'
      : '点击文件夹名称查看子目录，点「打开」读取该文件夹的 WSI 和批量清单 patchvis.json。'}</p>
    <ErrorNotice error={explain(action.error, files)} />
    {pick && <div className="native-picker">
      <button type="button" className="primary" disabled={action.busy} onClick={() => pick(policy)}>
        {files ? '从本机选择文件' : '从本机选择文件夹'}
      </button>
      <span className="muted small">{action.busy ? '正在打开，请稍候。' :
        files ? '系统窗口仅支持同一文件夹内的文件。跨目录选择请使用下方列表。' : '如需授权，请在系统窗口确认。文件保留在原处。'}</span>
    </div>}
    {files && !direct && <p className="open-hint">{legacy
      ? '此服务需在工作区内选文件。可选择其他目录。'
      : '此服务需先打开目录作为工作区。确认目录后将自动记住该工作区，再选择文件。'}</p>}
    <section className="directory-browser" aria-label={`${sourceName(server)}目录浏览`}>
      <div className="directory-navigation">
        {legacy && <button type="button" disabled={action.busy} onClick={changeDirectory}>选择其他目录</button>}
        {current != null || legacy ? <>
          <button type="button" disabled={action.busy || !path} onClick={() => navigate()}>{legacy ? '工作区根目录' : '数据目录'}</button>
          <button type="button" disabled={busy || parent == null} onClick={() => navigate(parent ?? undefined)}>上级目录</button>
        </> : <strong>可访问的目录</strong>}
        {direct && workspace?.directory && <button type="button" disabled={busy || current === workspace.directory}
          title={workspace.directory} onClick={() => navigate(workspace.directory!)}>当前工作区</button>}
      </div>
      {current != null && <p className="directory-current">{legacy ? [legacy.directory, current].filter(Boolean).join('/') : current}</p>}
      <ErrorNotice error={explain(listing.error, files)} retrying={busy} retry={() => void listing.refetch()} />
      {listing.isFetching && <p role="status" className="small muted">正在读取目录…</p>}
      {data?.path === null && !!data.roots.length && <div className="directory-roots">
        {data.roots.map(entry => folder(entry, true))}
      </div>}
      {data?.path != null && <div className="coordinate-file-list" key={data.path}>
        {data.directories.map(entry => folder(entry))}
        {data.files.map(file => <label key={file.path} className="coordinate-file-choice">
          <input type={file.kind === 'slide' ? 'radio' : 'checkbox'} name={file.kind === 'slide' ? 'selected-wsi' : undefined}
            checked={file.kind === 'slide' ? wsi === file.path : h5.includes(file.path)} disabled={busy} onChange={event => {
              if (file.kind === 'slide') setWsi(file.path);
              else setH5(event.target.checked ? [...h5, file.path] : h5.filter(item => item !== file.path));
            }} />
          <span className="version-chip">{file.kind === 'slide' ? 'WSI' : 'H5'}</span><span>{file.name}</span>
        </label>)}
        {!data.directories.length && !data.files.length && <p className="muted">{selectingFiles ? '此目录没有 WSI 或 H5。' : '没有子目录，可直接打开当前目录。'}</p>}
      </div>}
      {unavailable && <p className="open-hint">当前来源没有可用目录或目录无法访问。{pick
        ? '请使用上方的本机选择按钮，或切换来源。'
        : '请切换来源，或联系服务管理员开放所需的数据目录。'}</p>}
    </section>
    {selectingFiles && (wsi || h5.length > 0) && <div className="coordinate-selection-paths small">
      <p>WSI　{wsi || '请先选择一张 WSI'}</p>
      {h5.map(file => <p key={file}>H5　{file} <button type="button" className="text-button" aria-label={`移除 ${file}`} disabled={action.busy}
        onClick={() => setH5(h5.filter(item => item !== file))}>移除</button></p>)}
    </div>}
    {h5.length ? anomalyPolicy : pick && files && <details className="h5-options"><summary>H5 高级选项</summary>{anomalyPolicy}</details>}
    <div className="form-actions open-actions">
      <button type="button" disabled={action.busy} onClick={close}>取消</button>
      {selectingFiles ? <>
        <button type="button" className={!h5.length ? 'primary' : undefined} disabled={busy || !wsi}
          onClick={() => void action.run(() => openFiles([]))}>{h5.length ? '只浏览 WSI' : '打开 WSI'}</button>
        {!!h5.length && <button type="button" className="primary" disabled={busy || !wsi}
          onClick={() => void action.run(() => openFiles(h5))}>打开坐标集（{h5.length}）</button>}
      </> : data?.path && <button type="button" className="primary" data-testid="use-directory" disabled={busy}
        onClick={() => void action.run(() => openDirectory(data.path!))}>{files ? '在此目录选文件' : '打开此目录'}</button>}
    </div>
  </Modal>;
}
