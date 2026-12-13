import { useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, createApi, enc, serversApi } from '../api/client';
import type { ApiClient } from '../api/client';
import type { ServerProfile } from '../api/types';
import { isDesktopSource, LOCAL_SERVER, ServiceContext, sourceName } from '../api/service-context';
import { ErrorNotice, Modal, submit, useAction } from './shared';

interface Session { api: ApiClient; client: QueryClient }
function storedService() {
  try { return localStorage.getItem('patchvis.active-service') || 'local'; } catch { return 'local'; }
}
export function ServiceShell({ children }: { children: (server: ServerProfile, choose: () => void) => ReactNode }) {
  const [activeId, setActiveId] = useState(storedService), [choosing, setChoosing] = useState(false);
  const profiles = useQuery({ queryKey: ['servers'], queryFn: ({ signal }) => serversApi.list(signal), retry: false });
  const sessions = useRef(new Map<string, Session>());
  const getSession = (id: string) => {
    let session = sessions.current.get(id);
    if (!session) {
      session = { api: id === 'local' ? api : createApi(`/api/v1/servers/${enc(id)}/proxy`),
        client: new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: true, staleTime: 0, gcTime: 5 * 60 * 1000 } } }) };
      sessions.current.set(id, session);
    }
    return session;
  };
  const session = getSession(activeId);
  const current = profiles.data?.items.find(server => server.server_id === activeId) ??
    (activeId === 'local' ? LOCAL_SERVER : { server_id: activeId, kind: 'remote' as const, name: '远程服务' });
  const activate = async (server: ServerProfile) => {
    const next = getSession(server.server_id);
    const info = await next.api.serviceInfo();
    if (server.kind === 'remote' && (!server.service_id || info.service_id !== server.service_id)) throw new Error('服务身份已改变，请重新核对连接配置。');
    if (!info.capabilities?.directory_browser || !info.capabilities?.directory_workspaces) {
      throw new Error('该服务尚不支持目录工作区，请更新 PatchVis 后端后重试。');
    }
    if (server.server_id !== activeId) {
      await session.client.cancelQueries();
      setActiveId(server.server_id);
      try { localStorage.setItem('patchvis.active-service', server.server_id); } catch { /* The session remains usable without browser storage. */ }
    } else {
      await next.client.invalidateQueries();
    }
    setChoosing(false);
  };
  // Restoring a remote source must wait for its saved service identity.
  if (activeId !== 'local' && profiles.isPending) return <p role="status">正在读取已保存的来源…</p>;
  return <>
    <ServiceContext.Provider key={activeId} value={{ api: session.api, server: current }}>
      <QueryClientProvider client={session.client}>{children(current, () => setChoosing(true))}</QueryClientProvider>
    </ServiceContext.Provider>
    {choosing && <ServiceChooser profiles={profiles.data?.items ?? [LOCAL_SERVER]} current={activeId} listError={profiles.error} refresh={() => { void profiles.refetch(); }} activate={activate} close={() => setChoosing(false)} />}
  </>;
}

function ServiceChooser({ profiles, current, listError, refresh, activate, close }: {
  profiles: ServerProfile[]; current: string; listError: unknown; refresh: () => void;
  activate: (server: ServerProfile) => Promise<void>; close: () => void;
}) {
  const client = useQueryClient(), action = useAction();
  const authSource = isDesktopSource(LOCAL_SERVER) ? '本机服务' : '当前服务器';
  const [connecting, setConnecting] = useState(false);
  const [editing, setEditing] = useState<ServerProfile | null>(null);
  const [name, setName] = useState(''), [endpoint, setEndpoint] = useState(''), [token, setToken] = useState(''), [localToken, setLocalToken] = useState('');
  const select = (server: ServerProfile) => void action.run(async () => {
    try { await activate(server); }
    catch (error) {
      if (error instanceof ApiError && ([404, 405].includes(error.status) || error.detail.code === 'incompatible_service')) throw new Error('该服务需要更新到支持目录工作区的 PatchVis 版本。');
      throw error;
    }
  });
  const edit = (server: ServerProfile) => { setConnecting(true); setEditing(server); setName(server.name); setEndpoint(server.endpoint ?? ''); setToken(''); action.setError(null); };
  return <Modal title="选择 PatchVis 服务" close={() => { if (!action.busy) close(); }} wide>
    <p className="form-description">选择文件所在的电脑或服务器。工作区和草稿保留在各自的来源中。</p>
    <ErrorNotice error={listError} retry={refresh} />
    <div className="server-list" aria-label="可选服务">
      {profiles.map(server => <div className={`server-row ${current === server.server_id ? 'is-current' : ''}`} key={server.server_id}>
        <button type="button" className="server-select" disabled={action.busy} onClick={() => select(server)}>
          <strong>{sourceName(server)}</strong>
          <span>{server.kind === 'remote' ? server.endpoint : isDesktopSource(server) ? '当前电脑上的目录与工作区' : '当前服务器的目录与工作区'}</span>
          {current === server.server_id && <small>当前服务</small>}
        </button>
        {server.kind === 'remote' && <button type="button" className="text-button" disabled={action.busy} onClick={() => edit(server)}>更新连接</button>}
      </div>)}
    </div>
    <ErrorNotice error={action.error} />
    {action.busy && <p className="small muted" role="status">正在验证服务连接…</p>}
    <details className="connection-form" open={connecting} onToggle={e => setConnecting(e.currentTarget.open)}>
      <summary>{editing ? `更新 ${editing.name}` : '连接远程服务'}</summary>
      <form onSubmit={submit(() => void action.run(async () => {
        const server = await serversApi.save({ name: name.trim(), endpoint: endpoint.trim(), ...(token ? { token } : {}) }, editing?.server_id);
        setToken('');
        await client.invalidateQueries({ queryKey: ['servers'] });
        await activate(server);
      }))}>
        <div className="form-grid"><label>服务名称<input required value={name} onChange={e => setName(e.target.value)} placeholder="例如 server211" autoComplete="off" /></label>
          <label>服务地址<input required type="url" value={endpoint} onChange={e => setEndpoint(e.target.value)} placeholder="https://server.example 或隧道地址" autoComplete="off" /></label></div>
        <label>远程服务令牌<input type="password" value={token} onChange={e => setToken(e.target.value)} autoComplete="off" placeholder={editing ? '留空保留已保存的令牌' : '服务启用认证时填写'} /></label>
        <div className="form-actions">{editing && <button type="button" disabled={action.busy} onClick={() => { setEditing(null); setName(''); setEndpoint(''); setToken(''); }}>取消更新</button>}<button type="submit" className="primary" disabled={action.busy || !name.trim() || !endpoint.trim()}>{editing ? '保存并连接' : '连接服务'}</button></div>
      </form>
    </details>
    <details className="local-auth" open={listError instanceof ApiError && listError.status === 401}>
      <summary>{authSource}认证</summary>
      <form onSubmit={submit(() => void action.run(async () => { await api.session(localToken); setLocalToken(''); await client.invalidateQueries({ queryKey: ['servers'] }); await activate(LOCAL_SERVER); }))}>
        <label>{authSource}令牌<input type="password" required value={localToken} onChange={e => setLocalToken(e.target.value)} autoComplete="off" /></label>
        <div className="form-actions"><button type="submit" disabled={action.busy || !localToken}>验证并使用{authSource}</button></div>
      </form>
    </details>
  </Modal>;
}
