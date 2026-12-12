import { useCallback, useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ApiError, errorMessage } from '../api/client';
import { createViewQueue, useServiceContext } from '../api/service-context';
import { stable } from '../state/identity';
import { currentIdentity, serializeView, useWorkbench } from '../state/workbench';

type ViewFailure = { wid: string; kind: 'restore' | 'save'; message: string; retryAt?: number };

export function useWorkbenchLifecycle() {
  const { api, server, viewQueue } = useServiceContext(), { workspacePath } = api;
  const storageKey = server.server_id === 'local' ? 'patchvis.workspace' : `patchvis.workspace.${server.server_id}`;
  const [queue] = useState(() => viewQueue ?? createViewQueue());
  const wid = useWorkbench(s => s.workspace), restoring = useWorkbench(s => s.restoring), restoreSequence = useWorkbench(s => s.restoreSequence);
  const mode = useWorkbench(s => s.mode), pid = useWorkbench(s => s.selectedPatch), sequence = useWorkbench(s => s.detailSequence);
  const view = useWorkbench(s => stable({ mode: s.mode, collection: s.collection, selected: s.selectedPatch, comparison: s.comparison, search: s.search, offset: s.offset, slide: s.slide }));
  const [failure, setFailure] = useState<ViewFailure | null>(null);
  const [restoreAttempt, setRestoreAttempt] = useState(0);
  const [savingView, setSavingView] = useState(false), [restoringView, setRestoringView] = useState(false);
  // Retain the newest unsaved snapshot per workspace, including after failure.
  // Serial PUTs prevent an older response/write from overtaking a newer view.
  const pending = useRef(queue.pending);
  const persisted = useRef(queue.persisted);
  const saving = queue.saving;
  const mounted = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const queryClient = useQueryClient(), jobSignature = useRef('');
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const savePending = useCallback(() => {
    if (saving.current) return saving.current;
    if (mounted.current) setSavingView(true);
    const save = async () => {
      const failed = new Set<string>();
      while (true) {
        const next = [...pending.current].find(([id]) => !failed.has(id));
        if (!next) return;
        const [id, snapshot] = next;
        try {
          await api.saveView(id, snapshot.view);
          persisted.current.set(id, stable(snapshot.view));
          // Edits made while this PUT was in flight remain queued.
          if (pending.current.get(id) === snapshot) pending.current.delete(id);
          if (mounted.current && useWorkbench.getState().workspace === id) {
            setFailure(previous => previous?.wid === id && previous.kind === 'save' ? null : previous);
          }
        } catch (error) {
          failed.add(id); // One attempt per workspace, no tight offline retry loop.
          if (mounted.current && useWorkbench.getState().workspace === id) {
            setFailure({ wid: id, kind: 'save', message: `视图保存失败：${errorMessage(error)}`,
              retryAt: error instanceof ApiError && error.detail.retryable ? Date.now() : undefined });
          }
        }
      }
    };
    const task = save();
    saving.current = task;
    void task.finally(() => {
      if (saving.current === task) saving.current = null;
      if (mounted.current) setSavingView(false);
    });
    return task;
  }, [api]);
  useEffect(() => () => { void savePending(); }, [savePending]);

  const retryView = useCallback(() => {
    if (!mounted.current) return Promise.resolve();
    const current = useWorkbench.getState();
    if (current.restoring) {
      setRestoreAttempt(value => value + 1);
      return Promise.resolve();
    }
    if (current.workspace) pending.current.set(current.workspace, { view: serializeView() });
    return savePending();
  }, [savePending]);

  const jobs = useQuery({ queryKey: ['jobs', wid], enabled: !!wid && !restoring, queryFn: ({ signal }) => api.jobs(wid!, signal), retry: false, refetchInterval: query => query.state.data?.items.some(job => ['queued', 'running'].includes(job.state)) ? 1200 : false });
  useEffect(() => {
    if (!wid || !jobs.data) return;
    const signature = stable({ wid, jobs: jobs.data.items.map(job => [job.job_id, job.state, job.checkpoint, job.result]) });
    if (signature !== jobSignature.current) {
      jobSignature.current = signature;
      void queryClient.invalidateQueries({ queryKey: ['patches', wid] });
      void queryClient.invalidateQueries({ queryKey: ['collections', wid] });
    }
  }, [wid, jobs.data, queryClient]);
  useEffect(() => {
    setFailure(null);
    setRestoringView(false);
    if (!wid) return;
    try { localStorage.setItem(storageKey, wid); } catch { /* Browser storage is optional; server persists view state. */ }
    const controller = new AbortController(), epoch = useWorkbench.getState().epoch;
    const unsaved = pending.current.get(wid);
    if (unsaved) {
      // Reopening an offline-edited workspace must not replace its newer local
      // snapshot with the older persisted view.
      useWorkbench.getState().restore(wid, epoch, unsaved.view);
      return;
    }
    setRestoringView(true);
    api.view(wid, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      const current = useWorkbench.getState();
      if (current.workspace === wid && current.epoch === epoch && current.restoring) {
        current.restore(wid, epoch, data);
        persisted.current.set(wid, stable(serializeView()));
      }
      useWorkbench.getState().finishRestore(wid, restoreSequence);
    }).catch(error => {
      const current = useWorkbench.getState();
      if (!controller.signal.aborted && current.workspace === wid && current.restoreSequence === restoreSequence && mounted.current) {
        setFailure({ wid, kind: 'restore', message: `视图恢复失败：${errorMessage(error)}`,
          retryAt: error instanceof ApiError && error.detail.retryable ? Date.now() : undefined });
        // Keep restore gated. Saving the empty initial UI here would overwrite
        // the server's view merely because its GET temporarily failed.
      }
    }).finally(() => {
      if (!controller.signal.aborted && mounted.current) setRestoringView(false);
    });
    return () => controller.abort();
  }, [wid, restoreSequence, restoreAttempt, api, storageKey]);
  useEffect(() => {
    if (!wid || restoring || mode !== 'patch' || !pid) return;
    const controller = new AbortController(), captured = currentIdentity();
    api.patch(wid, pid, controller.signal).then(patch => useWorkbench.getState().acceptDetail(captured, patch)).catch(error => {
      if (!controller.signal.aborted) useWorkbench.getState().rejectDetail(captured, errorMessage(error));
    });
    return () => controller.abort();
  }, [wid, restoring, mode, pid, sequence]);
  useEffect(() => {
    if (timer.current) clearTimeout(timer.current);
    if (!wid || restoring) return;
    const snapshot = serializeView();
    if (!pending.current.has(wid) && persisted.current.get(wid) === stable(snapshot)) return;
    pending.current.set(wid, { view: snapshot });
    timer.current = setTimeout(() => { void savePending(); }, 500);
    return () => { if (timer.current) clearTimeout(timer.current); };
  }, [wid, restoring, view, savePending]);
  useEffect(() => {
    const flush = () => {
      for (const [id, snapshot] of pending.current) {
        // A failed keepalive must not become an unhandled rejection on unload.
        void fetch(`${workspacePath(id)}/view-state`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(snapshot.view), keepalive: true }).catch(() => {});
      }
    };
    window.addEventListener('pagehide', flush);
    const focus = () => { const s = useWorkbench.getState(); if (!s.restoring && s.selectedPatch && s.mode === 'patch') s.invalidateDetail(); };
    window.addEventListener('focus', focus);
    return () => { window.removeEventListener('pagehide', flush); window.removeEventListener('focus', focus); };
  }, [workspacePath]);
  return { viewError: failure?.wid === wid ? failure.message : null, retryView,
    viewRetryAt: failure?.wid === wid ? failure.retryAt : undefined, viewRetrying: savingView || restoringView };
}
