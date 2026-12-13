import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api as localApi, ApiError, pickLocal } from '../api/client';
import { coordinateApi } from '../api/coordinates';
import { sourceName, useApi, useCurrentService } from '../api/service-context';
import type { InputListing, OpenKind, OpenResult, ServiceInfo, Workspace } from '../api/types';
import { ErrorNotice, Modal, useAction } from './shared';

type Policy = 'skip' | 'keep';
interface OpenDialogProps {
  kind: OpenKind;
  capabilities: ServiceInfo['capabilities'];
  workspace?: Workspace;
  chooseService: () => void;
  close: () => void;
  opened: (result: OpenResult, policy: Policy) => Promise<void>;
}

// Older services can only enumerate files below a registered workspace.
function directoryName(path: string) {
  return (path.split(/[\\/]/).filter(Boolean).at(-1)?.trim() || '工作区').slice(0, 200);
}

function explain(error: unknown) {
  if (!(error instanceof ApiError)) return error;
  switch (error.detail.code) {
    case 'root_not_allowed': return '请在同一个可访问的数据目录内选择文件，避免使用链接或快捷方式。';
    case 'picker_disabled':
    case 'picker_unavailable': return '无法使用系统窗口，请在下方浏览可访问的目录。';
    case 'resource_unavailable': return '所选文件或目录已移动，或当前来源无权读取。请重新选择。';
    case 'directory_limit': return '此目录内容过多，请在下方输入子目录路径跳转。';
    case 'coordinate_limit': return '文件或坐标数超过服务限制，请分批打开。';
    case 'invalid_input': return '请检查路径和文件类型。打开文件时请选择一张 WSI，可同时选择多个 H5。';
    default: return error;
  }
}

export function OpenDialog({ kind, capabilities, workspace, chooseService, close, opened }: OpenDialogProps) {
  const api = useApi(), server = useCurrentService(), action = useAction();
  const direct = capabilities.direct_open === true;
  const native = direct && capabilities.native_picker && server.kind === 'local' && server.server_id === 'local' && api.base === localApi.base;
  const files = kind === 'files';
  const [legacy, setLegacy] = useState(files && !direct ? workspace : undefined);
  const selectingFiles = files && (direct || !!legacy);
  const [path, setPath] = useState<string>(), [draft, setDraft] = useState('');
  const [wsi, setWsi] = useState(''), [h5, setH5] = useState<string[]>([]);
  const [policy, setPolicy] = useState<Policy>('skip');
  const [picking, setPicking] = useState(false);
  const listing = useQuery<InputListing>({
    queryKey: ['open-inputs', selectingFiles, legacy?.workspace_id, path], retry: false, gcTime: 0,
    queryFn: async ({ signal }) => {
      if (legacy) {
        const result = await coordinateApi(api).files(legacy.workspace_id, path ?? '', signal);
        const files = result.files.flatMap(item => item.kind === 'manifest' ? [] : [{ ...item, kind: item.kind }]);
        return { ...result, roots: [], files };
      }
      if (selectingFiles) return api.inputs(path, signal);
      return { ...await api.directories(path, signal), files: [] };
    },
  });
  const data = listing.isError ? undefined : listing.data;
  const busy = action.busy || listing.isFetching;
  const navigate = (next?: string) => {
    action.setError(null);
    setPath(next || undefined);
    setDraft(next ?? '');
  };
  const changeDirectory = () => { setLegacy(undefined); setWsi(''); setH5([]); navigate(); };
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
  const nativePick = async () => {
    if (!native) return;
    setPicking(true);
    try {
      const result = await pickLocal(kind);
      if (result) await opened(result, policy);
    } finally { setPicking(false); }
  };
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
      ? '选择一张 WSI，可同时勾选多个 H5。在下方浏览时，切换子目录会保留选择。'
      : '选择已有文件夹，直接读取其中的 WSI 和批量清单 patchvis.json。再次打开会复用工作区。'}</p>
    {native && <div className="native-picker">
      <button type="button" className="primary" disabled={action.busy} onClick={() => void action.run(nativePick)}>
        {files ? '从本机选择文件' : '从本机选择文件夹'}
      </button>
      <span className="muted small">{picking ? '请在系统窗口中选择或取消。' :
        files ? '系统窗口仅支持同一文件夹内的文件。跨目录选择请使用下方列表。' : '如需授权，请在系统窗口确认。文件保留在原处。'}</span>
    </div>}
    {files && !direct && <p className="open-hint">{legacy
      ? '此服务需在工作区内选文件。可选择其他目录。'
      : '此服务需先打开目录作为工作区。确认目录后将自动记住该工作区，再选择文件。'}</p>}
    <section className="directory-browser" aria-label={`${sourceName(server)}目录浏览`}>
      <div className="directory-navigation">
        {legacy && <button type="button" disabled={action.busy} onClick={changeDirectory}>选择其他目录</button>}
        {data?.path != null || path ? <>
          <button type="button" disabled={action.busy || !path} onClick={() => navigate()}>{legacy ? '工作区根目录' : '数据目录'}</button>
          <button type="button" disabled={busy || data?.parent == null} onClick={() => navigate(data?.parent ?? undefined)}>上级目录</button>
        </> : <strong>可访问的目录</strong>}
        {direct && workspace?.directory && <button type="button" disabled={busy || path === workspace.directory}
          title={workspace.directory} onClick={() => navigate(workspace.directory!)}>当前工作区</button>}
      </div>
      <ErrorNotice error={explain(listing.error)} retry={() => void listing.refetch()} />
      {listing.isFetching && <p role="status" className="small muted">正在读取目录…</p>}
      {data?.path === null && !!data.roots.length && <div className="directory-roots">
        {data.roots.map(root => <button type="button" data-testid="directory-root" key={root.path} disabled={busy} onClick={() => navigate(root.path)}>
          <strong>{root.name}</strong><span>{root.path}</span>
        </button>)}
      </div>}
      {data?.path != null && <>
        <p className="directory-current">{legacy ? [legacy.directory, data.path].filter(Boolean).join('/') : data.path}</p>
        <div className="coordinate-file-list" key={data.path}>
          {data.directories.map(entry => <button type="button" key={entry.name} disabled={busy} onClick={() => navigate(entry.path)}>文件夹 / {entry.name}</button>)}
          {data.files.map(file => <label key={file.path} className="coordinate-file-choice">
            <input type={file.kind === 'slide' ? 'radio' : 'checkbox'} name={file.kind === 'slide' ? 'selected-wsi' : undefined}
              checked={file.kind === 'slide' ? wsi === file.path : h5.includes(file.path)} disabled={busy} onChange={event => {
                if (file.kind === 'slide') setWsi(file.path);
                else setH5(event.target.checked ? [...h5, file.path] : h5.filter(item => item !== file.path));
              }} />
            <span className="version-chip">{file.kind === 'slide' ? 'WSI' : 'H5'}</span><span>{file.name}</span>
          </label>)}
          {!data.directories.length && !data.files.length && <p className="muted">{selectingFiles ? '此目录没有 WSI 或 H5。' : '没有子目录，可直接打开当前目录。'}</p>}
        </div>
      </>}
      {unavailable && <p className="open-hint">当前来源没有可用目录或目录无法访问。{native
        ? '请使用上方的本机选择按钮，或切换来源。'
        : '请切换来源，或联系服务管理员开放所需的数据目录。'}</p>}
      {!legacy && <details className="directory-manual"><summary>输入目录路径</summary>
        <div className="directory-location">
          <input aria-label="浏览目录路径" value={draft} disabled={action.busy} onChange={e => setDraft(e.target.value)} placeholder="跳转到可访问的目录"
            onKeyDown={e => { if (e.key === 'Enter' && !busy && draft.trim()) navigate(draft.trim()); }} />
          <button type="button" disabled={busy || !draft.trim()} onClick={() => navigate(draft.trim())}>跳转</button>
        </div>
      </details>}
    </section>
    {selectingFiles && (wsi || h5.length > 0) && <div className="coordinate-selection-paths small">
      <p>WSI　{wsi || '请先选择一张 WSI'}</p>
      {h5.map(file => <p key={file}>H5　{file} <button type="button" className="text-button" aria-label={`移除 ${file}`} disabled={action.busy}
        onClick={() => setH5(h5.filter(item => item !== file))}>移除</button></p>)}
    </div>}
    {h5.length ? anomalyPolicy : native && files && <details className="directory-manual"><summary>H5 高级选项</summary>{anomalyPolicy}</details>}
    <ErrorNotice error={explain(action.error)} />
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
