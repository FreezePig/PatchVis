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
// 'local' identifies the page's own backend, which may be hosted on another computer.
export const isDesktopSource = (server: ServerProfile) => server.kind === 'local' && server.server_id === 'local'
  && ['127.0.0.1', 'localhost', '[::1]'].includes(window.location.hostname);
export function sourceName(server: ServerProfile) {
  if (server.kind === 'remote') return `服务器 · ${server.name}`;
  return isDesktopSource(server) ? '本机' : `当前服务器 · ${window.location.hostname}`;
}
export const ServiceContext = createContext<{ api: ApiClient; server: ServerProfile; viewQueue?: ViewQueue }>({ api, server: LOCAL_SERVER });
export const useApi = () => useContext(ServiceContext).api;
export const useCurrentService = () => useContext(ServiceContext).server;
export const useServiceContext = () => useContext(ServiceContext);
