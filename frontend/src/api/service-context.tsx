import { createContext, useContext } from 'react';
import { api } from './client';
import type { ApiClient } from './client';
import type { ServerProfile, ViewState } from './types';

export interface ViewQueue {
  pending: Map<string, { view: ViewState }>;
  persisted: Map<string, string>;
  saving: { current: Promise<void> | null };
}
export const createViewQueue = (): ViewQueue => ({ pending: new Map(), persisted: new Map(), saving: { current: null } });
export const LOCAL_SERVER: ServerProfile = { server_id: 'local', name: '本地', kind: 'local' };
export const sourceName = (server: ServerProfile) => server.kind === 'local' ? '本机' : `服务器 · ${server.name}`;
export const ServiceContext = createContext<{ api: ApiClient; server: ServerProfile; viewQueue?: ViewQueue }>({ api, server: LOCAL_SERVER });
export const useApi = () => useContext(ServiceContext).api;
export const useCurrentService = () => useContext(ServiceContext).server;
export const useServiceContext = () => useContext(ServiceContext);
