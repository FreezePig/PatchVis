import { lazy, Suspense, useCallback, useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api as localApi, ApiError, errorMessage, imageBlob, pickLocal } from '../api/client';
import { coordinateApi, type CoordinateCollection, type CoordinateOperation, type CoordinateRow, type CoordinatesApi, type SplitOptions } from '../api/coordinates';
import { isDesktopSource, sourceName, useApi } from '../api/service-context';
import type { DirectoryScan, OpenKind, OpenResult, Resource, ServerProfile, SlideRef, Workspace } from '../api/types';
import { emptyCoordinateFilter, matchingRows, pickCoordinate, reconcileSelection, rowFields } from '../state/coordinate-selection';
import type { CoordinateViewRequest } from './CoordinateCanvas';
import { CoordinateCollectionActions } from './CoordinateCollectionActions';
import { CoordinateExport, CoordinateSplit } from './CoordinateInputs';
import { CoordinatePanelHandle } from './CoordinatePanelHandle';
import { OpenDialog } from './DirectoryWorkspace';
import { Empty, ErrorNotice, Modal, ReadonlyData, submit, useAction } from './shared';

const CoordinateCanvas = lazy(() => import('./CoordinateCanvas').then(module => ({ default: module.CoordinateCanvas })));
const activeOperation = (operation: CoordinateOperation | null | undefined) => !!operation && ['queued', 'running'].includes(operation.state);
const slideRef = (resource: Resource): SlideRef => ({ source_id: resource.source_id, slide_id: resource.slide_id!, content_version: resource.content_version });
const matchesSlide = (item: Resource, ref: SlideRef) => item.source_id === ref.source_id && item.slide_id === ref.slide_id && item.content_version === ref.content_version;
const emptyRows: CoordinateRow[] = [];
const emptySelection = new Set<string>();
const patchTools = [ ['point', '点选'], ['box', '框选'], ['add', '新增 Patch'] ] as const;
const sideTabs = [ ['edit', '编辑栏'], ['detail', 'Patch 详情'] ] as const;

type OperationRequest = () => Promise<CoordinateOperation>;
interface Submission {
  request: OperationRequest;
  label: string;
  input?: 'files' | 'manifest';
}

function readManifest(api: CoordinatesApi, wid: string, policy: 'skip' | 'keep'): Submission {
  return { request: () => api.batch(wid, policy), label: '读取批量清单', input: 'manifest' };
}

// Only a failure of this particular submission may replay its request.
class OperationFailure extends Error {
  constructor(failure: unknown, readonly submission: Submission) {
    super(errorMessage(failure));
  }
}

interface OpenSession {
  slide?: Resource;
  wsi?: string | null;
  directorySlides?: Set<string>;
  job?: Submission & { operation: CoordinateOperation };
}

export function CoordinateWorkbench({ server, chooseService }: { server: ServerProfile; chooseService: () => void }) {
  const api = useApi(), client = useQueryClient();
  const [wid, setWid] = useState<string | null>(null), [opening, setOpening] = useState<OpenKind | null>(null);
  const [mode, setMode] = useState<'patch' | 'slide'>('patch'), [workspaceBusy, setBusy] = useState(false);
  const action = useAction(), pickerLock = useRef(false);
  const openingBusy = action.busy || opening !== null;
  const busy = workspaceBusy || openingBusy;
  const [session, setSession] = useState<{ revision: number; initial?: OpenSession }>({ revision: 0 });
  const health = useQuery({ queryKey: ['coordinate-health', server.service_id], queryFn: async ({ signal }) => {
    const info = await api.serviceInfo(signal);
    if (server.kind === 'remote' && (!server.service_id || info.service_id !== server.service_id)) throw new ApiError(409, { code: 'provider_changed', message: '服务身份已改变，请重新核对连接配置。' });
    return info;
  }, refetchInterval: 15000, retry: false });
  const workspaces = useQuery({ queryKey: ['workspaces'], enabled: health.isSuccess, queryFn: ({ signal }) => api.workspaces(signal), retry: false });
  const storageKey = `patchvis.coordinate-workspace.${server.server_id}`;
  useEffect(() => {
    if (wid || !workspaces.data) return;
    let previous: string | null = null;
    try { previous = localStorage.getItem(storageKey); } catch { /* optional browser storage */ }
    const available = workspaces.data.items.filter(item => item.state === 'ready' && item.directory);
    setWid((available.find(item => item.workspace_id === previous) ?? available[0])?.workspace_id ?? null);
  }, [workspaces.data, wid, storageKey]);
  const selectWorkspace = (id: string, initial?: OpenSession) => {
    setWid(id);
    setMode(initial && !initial.job ? 'slide' : 'patch');
    // An explicit open, including in the same directory, starts a fresh editing session.
    setSession(previous => ({ revision: previous.revision + 1, initial }));
    try { localStorage.setItem(storageKey, id); } catch { /* optional browser storage */ }
  };
  const opened = async ({ workspace, wsi, h5 }: OpenResult, policy: 'skip' | 'keep') => {
    const ca = coordinateApi(api), id = workspace.workspace_id;
    const initial: OpenSession = { wsi };
    // Submit once from the user's confirmation, never from a mount effect.
    if (wsi && h5.length) {
      const request = () => ca.open(id, wsi, h5, policy);
      initial.job = { request, operation: await request(), label: '读取 WSI / H5', input: 'files' };
    } else if (wsi) {
      if (!workspace.directory_source_id) throw new Error('工作区没有可用的文件来源。');
      initial.slide = await api.register(id, workspace.directory_source_id, { kind: 'slide', relative_locator: wsi });
    } else {
      const listing = await ca.files(id);
      // A manifest may produce no collection. Keep this opening's direct children for that case.
      initial.directorySlides = new Set(listing.files.filter(file => file.kind === 'slide').map(file => file.path));
      if (listing.files.some(file => file.kind === 'manifest')) {
        const batch = readManifest(ca, id, 'skip');
        initial.job = { ...batch, operation: await batch.request() };
      }
    }
    await client.cancelQueries({ queryKey: ['workspaces'] });
    client.setQueryData<{ items: Workspace[] }>(['workspaces'], previous => ({
      items: [...(previous?.items.filter(item => item.workspace_id !== id) ?? []), workspace],
    }));
    setOpening(null);
    selectWorkspace(id, initial);
  };
  const directories = workspaces.data?.items.filter(item => item.directory) ?? [];
  const nameCounts = new Map<string, number>();
  for (const item of directories) nameCounts.set(item.name, (nameCounts.get(item.name) ?? 0) + 1);
  const selectedWorkspace = directories.find(item => item.workspace_id === wid);
  const supported = health.data?.capabilities.coordinate_collections === true;
  const ready = supported && health.isSuccess && workspaces.isSuccess;
  const connectionError = <ErrorNotice error={health.error || workspaces.error} retry={() => { void health.refetch(); void workspaces.refetch(); }} />;
  const active = selectedWorkspace && supported;
  const direct = health.data?.capabilities.direct_open === true;
  const native = direct && health.data?.capabilities.native_picker === true && isDesktopSource(server) && api.base === localApi.base;
  const browse = (kind: OpenKind) => { action.setError(null); setOpening(kind); };
  const open = (kind: OpenKind, policy: 'skip' | 'keep' = 'skip') => {
    if (!native) return browse(kind);
    if (pickerLock.current) return;
    pickerLock.current = true;
    void action.run(async () => {
      try {
        const result = await pickLocal(kind);
        if (result) await opened(result, policy);
      } catch (error) {
        setOpening(kind);
        throw error;
      } finally { pickerLock.current = false; }
    });
  };
  const actions = <div className="open-buttons" role="group" aria-label="打开数据">
    <div className="file-buttons">
      <button type="button" disabled={!ready || busy} onClick={() => open('files')}>
        <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6 M9 17h4" /></svg>
        打开文件
      </button>
      {native && <button type="button" className="file-options" disabled={!ready || busy} aria-haspopup="dialog"
        aria-label="跨目录选择与 H5 高级选项" title="跨目录选择与 H5 高级选项" onClick={() => browse('files')}>
        <span>跨目录</span><svg aria-hidden="true" viewBox="0 0 16 16"><path d="M4 6l4 4 4-4" /></svg>
      </button>}
    </div>
    <button type="button" disabled={!ready || busy} onClick={() => open('directory')}>
      <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M2 19V5h8l3 3h8v3 M2 19h18l2-8H5z" /></svg>
      打开工作区
    </button>
  </div>;
  return <div className="app-shell coordinate-app">
    <a className="skip-link" href="#main-content">跳到空间画布</a>
    <header className={`app-header${active ? '' : ' app-header-empty'}`}>
      <div className="brand"><span className="brand-mark" aria-hidden="true"><i /><i /><i /><i /></span>PatchVis</div>
      {active && <>
        <div className="mode-switch" role="group" aria-label="浏览模式">
          <button type="button" data-testid="mode-patch" aria-pressed={mode === 'patch'} disabled={busy} onClick={() => setMode('patch')}>图块模式</button>
          <button type="button" data-testid="mode-slide" aria-pressed={mode === 'slide'} disabled={busy} onClick={() => setMode('slide')}>切片模式</button>
        </div>
        {actions}
        <label className="workspace-picker"><span>工作区</span>
          <select aria-label="选择工作区" data-testid="workspace-select" title={selectedWorkspace?.directory ?? undefined} value={wid ?? ''} disabled={busy} onChange={e => selectWorkspace(e.target.value)}>
            {directories.map(item => <option key={item.workspace_id} value={item.workspace_id}
              disabled={item.state !== 'ready'}>{item.name}{nameCounts.get(item.name)! > 1 ? ` · ${item.directory}` : ''}</option>)}
          </select>
        </label>
      </>}
      <button type="button" className="connection-button" data-testid="service-button" onClick={chooseService} disabled={busy} title={sourceName(server)}>
        <span className={`status-dot ${health.isSuccess ? 'connected' : ''}`} />
        <span className="connected-service-name">{sourceName(server)}</span>
        <span className="connection-status">{health.isError ? '离线' : health.isSuccess ? '已连接' : '连接中'}</span>
        <span className="change-source">切换来源</span>
      </button>
    </header>
    {!active && connectionError}
    {health.isSuccess && !supported && <ErrorNotice error="当前服务尚不支持坐标编辑集合，请更新 PatchVis 后端或切换来源。" />}
    {selectedWorkspace && supported ? <CoordinateWorkspace key={`${wid}:${session.revision}`} workspace={selectedWorkspace} mode={mode} setMode={setMode}
      openingBusy={openingBusy} onBusy={setBusy} connectionError={connectionError}
      nativeSplit={health.data?.capabilities.native_coordinate_split === true} canDeleteCollections={health.data?.capabilities.coordinate_collection_delete === true}
      initial={session.initial} /> : <main id="main-content" className="coordinate-welcome">
        <section><h1>浏览切片与坐标</h1>
          <p>打开一张 WSI，可同时选择多个 H5。要读取整个目录，请打开工作区。</p>
          {actions}
          <p className="small">从{sourceName(server)}直接读取原文件，无需上传或复制。</p>
        </section>
      </main>}
    {!opening && action.busy && <div className="picker-progress" role="status">请在系统窗口选择或取消，确认后等待打开…</div>}
    {opening && <OpenDialog kind={opening} direct={direct} workspace={selectedWorkspace} action={action}
      pick={native ? policy => open(opening, policy) : undefined}
      chooseService={() => { setOpening(null); chooseService(); }} close={() => setOpening(null)} opened={opened} />}
  </div>;
}

function ScanStatus({ scan, directOnly }: { scan?: DirectoryScan; directOnly: boolean }) {
  if (!scan) return null;
  if (scan.state === 'queued' || scan.state === 'running') return <p role="status" className="small">识别直属目录 WSI…</p>;
  const errors = scan.errors ?? [];
  if (scan.state === 'completed' && !scan.failed && !errors.length) {
    return directOnly && !scan.registered ? <p className="small muted">目录中没有直属 WSI。可用「打开文件」浏览子目录。</p> : null;
  }
  if (scan.state === 'idle') return null;
  const message = scan.state === 'interrupted' ? '目录扫描中断' : scan.state === 'failed' ? '目录扫描失败'
    : scan.failed ? `${scan.failed} 个文件识别失败` : '扫描遇到问题';
  return <div className="coordinate-warning" role="alert">
    <strong>{message}</strong>
    {!!errors.length && <ul>{errors.map((issue, index) => <li key={index}>{issue.relative_locator && `${issue.relative_locator}：`}{issue.message}</li>)}</ul>}
    <p>请检查文件后重新打开工作区。</p>
  </div>;
}

function CoordinateWorkspace({ workspace, mode, setMode, openingBusy, onBusy, nativeSplit, canDeleteCollections, initial, connectionError }: {
  openingBusy: boolean; connectionError: ReactNode;
  workspace: Workspace; mode: 'patch' | 'slide'; setMode: (mode: 'patch' | 'slide') => void; onBusy: (busy: boolean) => void;
  nativeSplit: boolean; canDeleteCollections: boolean; initial?: OpenSession;
}) {
  const api = useApi(), ca = useMemo(() => coordinateApi(api), [api]), client = useQueryClient(), wid = workspace.workspace_id;
  const action = useAction();
  const [openedCollection, setOpenedCollection] = useState<{ id: string } | null>(null);
  const cid = openedCollection?.id ?? null;
  const [selected, setSelected] = useState(new Set<string>()), [focus, setFocus] = useState<string | null>(null);
  const homeView = useMemo<CoordinateViewRequest | null>(() => mode === 'patch' && openedCollection ? { kind: 'home' } : null, [mode, openedCollection]);
  const [locatedView, setLocatedView] = useState<{ home: CoordinateViewRequest; request: CoordinateViewRequest } | null>(null);
  const viewRequest = locatedView?.home === homeView ? locatedView.request : homeView;
  const [slide, setSlide] = useState<Resource | null>(initial?.slide ?? null);
  const [inputResult, setInputResult] = useState<{ operationId: string; ref?: SlideRef; locator?: string }>();
  const [slideControlsHost, setSlideControlsHost] = useState<HTMLDivElement | null>(null);
  const [exportTarget, setExportTarget] = useState<{ collection: CoordinateCollection; parentFields: string[] } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<CoordinateCollection | null>(null);
  const [tool, setTool] = useState<'point' | 'box' | 'add' | 'roi'>('point');
  const [multiSelect, setMultiSelect] = useState(false);
  const [sideTab, setSideTab] = useState<'edit' | 'detail'>('edit');
  const [leftWidths, setLeftWidths] = useState<Record<'patch' | 'slide', number | null>>({ patch: null, slide: null });
  const leftWidth = leftWidths[mode];
  const [rightWidth, setRightWidth] = useState<number | null>(null);
  const layoutId = useId();
  const leftId = `${layoutId}-left`, rightId = `${layoutId}-right`;
  const [unselectedMode, setUnselectedMode] = useState<'hidden' | 'alpha' | 'full'>('alpha'), [unselectedAlpha, setUnselectedAlpha] = useState(.4);
  const [backgroundMode, setBackgroundMode] = useState<'hidden' | 'alpha' | 'checker'>('alpha'), [backgroundAlpha, setBackgroundAlpha] = useState(.3);
  const [filter, setFilter] = useState(emptyCoordinateFilter), [draft, setDraft] = useState(emptyCoordinateFilter);
  const [roi, setRoi] = useState<SplitOptions['roi']>(), [batchPolicy, setBatchPolicy] = useState<'skip' | 'keep'>('skip');
  const [operation, setOperation] = useState<CoordinateOperation | null>(initial?.job?.operation ?? null);
  const [submission, setSubmission] = useState<Submission | null>(initial?.job ?? null);
  const [notice, setNotice] = useState(''), [deleteConfirm, setDeleteConfirm] = useState<string[] | null>(null);
  const [rowList, setRowList] = useState(false), [rowPage, setRowPage] = useState(0);
  const initialized = useRef<typeof openedCollection>(null), previousRows = useRef<CoordinateRow[]>([]), handled = useRef<string | null>(null), submitLock = useRef(false);
  const deletedActiveCollection = useRef<string | null>(null);
  const collectionListKey = ['coordinate-collections', wid];
  const collections = useQuery({ queryKey: collectionListKey, queryFn: ({ signal }) => ca.collections(wid, signal), retry: false });
  const discovery = useQuery({ queryKey: ['coordinate-slide-discovery', wid], queryFn: ({ signal }) => api.discovery(wid, signal), enabled: !!workspace.directory_source_id && !initial?.wsi,
    refetchInterval: query => ['queued', 'running'].includes(query.state.data?.state ?? '') ? 1200 : false, retry: false });
  // A confirmed collection can address a nested slide. Otherwise the directory
  // scanner must finish before we can distinguish current slides from stored history.
  const directorySlides = inputResult?.ref ? undefined : initial?.directorySlides;
  const scan = discovery.isFetchedAfterMount && discovery.isSuccess ? discovery.data : undefined;
  const awaitingScan = !!workspace.directory_source_id && !initial?.wsi && !inputResult?.ref &&
    (!!directorySlides || !!inputResult) && (!scan || scan.state === 'queued' || scan.state === 'running');
  // Individual and batch imports both register slides asynchronously. Each terminal
  // result needs its own resource read, including retries and all-error batches.
  const awaitingInput = awaitingScan || (!!submission?.input && !!operation && operation.operation_id !== inputResult?.operationId);
  const resources = useQuery({
    queryKey: ['coordinate-slides', wid, discovery.data?.registered, ...(inputResult ? [inputResult.operationId] : []),
      ...(directorySlides ? [scan?.job_id] : [])],
    queryFn: ({ signal }) => api.resources(wid, workspace.directory_source_id!, signal),
    enabled: !!workspace.directory_source_id && !awaitingInput, retry: false,
  });
  const slides = useMemo(() => {
    if (awaitingInput || ((directorySlides || inputResult) && (!resources.isFetchedAfterMount || !resources.isSuccess))) return [];
    if (directorySlides && !scan?.registered) return [];
    const failed = new Set(scan?.errors?.map(issue => issue.relative_locator));
    return resources.data?.items.filter(item => item.kind === 'slide' &&
      (!directorySlides || (directorySlides.has(item.relative_locator) && !failed.has(item.relative_locator)))) ?? [];
  }, [directorySlides, inputResult, awaitingInput, resources.data, resources.isFetchedAfterMount, resources.isSuccess, scan]);
  const slideMetadata = useQuery({
    queryKey: ['coordinate-slide-metadata', wid, slide?.source_id, slide?.slide_id, slide?.content_version],
    queryFn: async ({ signal }) => {
      const ref = slideRef(slide!);
      const resource = await api.slideMetadata(wid, ref, signal);
      if (!matchesSlide(resource, ref)) {
        throw new Error('切片信息与当前资源版本不一致。');
      }
      return resource;
    },
    enabled: mode === 'slide' && !!slide,
    retry: false,
  });
  const detail = useQuery({ queryKey: ['coordinate-collection', wid, cid], queryFn: ({ signal }) => ca.collection(wid, cid!, signal), enabled: !!cid, retry: false });
  const current = detail.data ?? collections.data?.items.find(item => item.collection_id === cid);
  const rowsQuery = useQuery({ queryKey: ['coordinate-rows', wid, cid], enabled: !!cid, retry: false, queryFn: async ({ signal }) => {
    const items: CoordinateRow[] = []; let total = 0;
    do { const page = await ca.rows(wid, cid!, items.length, signal); total = page.total; if (!page.items.length && items.length < total) throw new Error('坐标分页读取中断，请刷新集合重试。'); items.push(...page.items); } while (items.length < total);
    return items;
  } });
  const rows = rowsQuery.data ?? emptyRows, rowsReady = !!rowsQuery.data && !rowsQuery.isFetching;
  const poll = useQuery({ queryKey: ['coordinate-operation', operation?.operation_id], queryFn: ({ signal }) => ca.operation(operation!.operation_id, signal), enabled: activeOperation(operation), refetchInterval: query => activeOperation(query.state.data ?? operation) ? 600 : false, retry: false });
  const liveOperation = poll.data?.operation_id === operation?.operation_id ? poll.data : operation;
  const cancelOperation = () => { if (liveOperation) void action.run(async () => { await ca.cancel(liveOperation.operation_id); await poll.refetch(); }); };
  const workspaceBusy = action.busy || activeOperation(liveOperation);
  const busy = workspaceBusy || openingBusy, canEdit = !!current && rowsReady && !busy;
  useEffect(() => { onBusy(workspaceBusy); return () => onBusy(false); }, [workspaceBusy, onBusy]);
  useEffect(() => {
    const first = collections.data?.items[0];
    // An explicit file open only activates the requested job result or a manual selection.
    if (!initial?.wsi && !initial?.job && !collections.isFetching && collections.isSuccess && mode === 'patch' && !openedCollection && first) {
      setOpenedCollection({ id: first.collection_id });
    }
  }, [collections.data, collections.isFetching, collections.isSuccess, openedCollection, mode, initial]);
  useEffect(() => {
    if (slide || resources.isFetching || !resources.isSuccess) return;
    const { ref, locator } = inputResult ?? {};
    if (!ref && (discovery.isFetching || (inputResult && !locator && !directorySlides))) return;
    const first = slides.find(item => ref ? matchesSlide(item, ref) : !locator || item.relative_locator === locator);
    if (first) setSlide(first);
  }, [slides, resources.isFetching, resources.isSuccess, discovery.isFetching, slide, inputResult, directorySlides]);
  useEffect(() => {
    if (mode !== 'patch' || !openedCollection) { initialized.current = null; return; }
    if (!rowsReady) return;
    if (initialized.current !== openedCollection) {
      initialized.current = openedCollection;
      const first = rows.find(row => !row.warning) ?? rows[0];
      setSelected(new Set(rows.map(row => row.patch_id))); setFocus(first?.patch_id ?? null);
      setFilter(emptyCoordinateFilter); setDraft(emptyCoordinateFilter); setRowPage(0); setMultiSelect(false);
    } else if (rows !== previousRows.current) {
      const next = reconcileSelection(rows, selected, focus, previousRows.current); setSelected(next.selected); setFocus(next.focus);
    }
    previousRows.current = rows;
    // A new opening or row snapshot updates selection. Manual edits to selection do not.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openedCollection, mode, rows, rowsReady]);
  useEffect(() => {
    if (!cid) return;
    return () => {
      if (deletedActiveCollection.current !== cid) void ca.closeSession(wid, cid).catch(() => { /* Cleanup is best-effort. */ });
    };
  }, [ca, wid, cid]);
  const refresh = useCallback(async () => {
    await Promise.all([client.invalidateQueries({ queryKey: ['coordinate-rows', wid, cid] }), client.invalidateQueries({ queryKey: ['coordinate-collection', wid, cid] }), client.invalidateQueries({ queryKey: ['coordinate-collections', wid] })]);
  }, [client, wid, cid]);
  const submitOperation = useCallback(async (next: Submission) => {
    if (submitLock.current) return;
    submitLock.current = true; setNotice(''); setOperation(null); setSubmission(next);
    await action.run(async () => {
      try {
        const result = await next.request();
        handled.current = null;
        setOperation(result);
      } catch (failure) {
        throw new OperationFailure(failure, next);
      }
    });
    submitLock.current = false;
  }, [action.run]);
  const start = (request: OperationRequest, label: string) => submitOperation({ request, label });
  const openCollection = useCallback((id: string) => {
    // An explicit open starts a new selection even for the current collection.
    setOpenedCollection({ id }); setMode('patch'); setTool('point');
  }, [setMode]);
  useEffect(() => {
    if (!liveOperation || activeOperation(liveOperation) || handled.current === liveOperation.operation_id) return;
    handled.current = liveOperation.operation_id;
    const result = liveOperation.result;
    const first = result?.collection ?? result?.collections?.[0];
    // A failed coordinate import can still have registered a readable WSI.
    if (submission?.input) {
      setInputResult({
        operationId: liveOperation.operation_id,
        ref: first?.slide_ref,
        locator: submission.input === 'files' ? initial?.wsi ?? undefined : slide?.relative_locator,
      });
      setSlide(null);
      setRoi(undefined);
    }
    if (liveOperation.state === 'failed') {
      const reason = liveOperation.error || '操作失败，可重试';
      action.setError(submission ? new OperationFailure(reason, submission) : new Error(reason));
      return;
    }
    if (liveOperation.state === 'cancelled') { setNotice('操作已取消，未完成结果不会作为成功空集合显示。'); return; }
    if (first) {
      openCollection(first.collection_id); setSideTab('edit');
      void refresh();
      if (!submission?.input) void client.invalidateQueries({ queryKey: ['coordinate-slides', wid] });
    }
    if (result?.download_url) {
      if (result.download_url.startsWith('/api/v1/coordinate-operations/')) {
        const link = document.createElement('a');
        link.href = api.base + result.download_url.slice('/api/v1'.length);
        link.download = result.filename ?? 'coordinates.h5';
        document.body.append(link);
        link.click();
        link.remove();
        setNotice(`已发起浏览器下载 ${link.download}。`);
        setExportTarget(null);
      } else {
        action.setError(new Error('服务返回了无效的 H5 下载地址，请重新导出。'));
      }
    }
    if (result?.saved_path) { setNotice(`H5 已另存：${result.saved_path}${result.skipped_count ? `（明确跳过 ${result.skipped_count} 个异常行）` : ''}`); setExportTarget(null); }
    if (result?.collections?.length === 0 && !result.errors?.length) setNotice('清单中没有匹配的坐标文件。');
    void client.invalidateQueries({ queryKey: ['coordinate-collections', wid] });
  }, [liveOperation, submission, initial?.wsi, slide?.relative_locator, api.base, client, wid, refresh, openCollection]);
  const failedSubmission = action.error instanceof OperationFailure ? action.error.submission : null;
  const focused = rows.find(row => row.patch_id === focus) ?? null;
  const hits = useMemo(() => matchingRows(rows, filter), [rows, filter]);
  const pick = (id: string, modifiers = { toggle: false, range: false }) => {
    if (!rowsReady || busy) return;
    const next = pickCoordinate(rows, selected, focus, id, modifiers); setSelected(next);
    setFocus(next.has(id) ? id : rows.find(row => next.has(row.patch_id))?.patch_id ?? null);
  };
  const locatePatch = (patchId: string) => {
    if (homeView) setLocatedView({ home: homeView, request: { kind: 'focus', patchId } });
  };
  const setSelection = (next: Set<string>, locate = false) => {
    const target = rows.find(row => next.has(row.patch_id))?.patch_id ?? null;
    setSelected(next); setFocus(target);
    if (locate && target !== null) locatePatch(target);
  };
  const performDelete = async (ids: string[]) => {
    if (!canEdit || !cid) return;
    setDeleteConfirm(null);
    await action.run(async () => { await ca.remove(wid, cid, ids); await refresh(); });
  };
  const remove = () => { if (!canEdit || !selected.size) return; if (selected.size > 1) setDeleteConfirm([...selected]); else void performDelete([...selected]); };
  const showExport = (item: CoordinateCollection) => {
    setOperation(null); action.setError(null);
    if (item.collection_id === cid && rowsReady) {
      setExportTarget({ collection: item, parentFields: [...new Set(rows.flatMap(row => Object.keys(row.parent_rows)))] });
      return;
    }
    void action.run(async () => {
      const [collection, sample] = await Promise.all([
        ca.collection(wid, item.collection_id), ca.rows(wid, item.collection_id, 0, undefined, 1),
      ]);
      setExportTarget({ collection, parentFields: Object.keys(sample.items[0]?.parent_rows ?? {}) });
    });
  };
  const confirmCollectionDelete = async () => {
    if (!deleteTarget || !canDeleteCollections || busy) return;
    const target = deleteTarget.collection_id;
    await action.run(async () => {
      await ca.deleteCollection(wid, target);
      await client.cancelQueries({ queryKey: collectionListKey });
      const remaining = client.setQueryData<{ items: CoordinateCollection[] }>(collectionListKey, previous => (
        previous && { items: previous.items.filter(item => item.collection_id !== target) }
      ));
      if (cid === target) {
        deletedActiveCollection.current = target;
        const first = initial?.wsi ? undefined : remaining?.items[0];
        setOpenedCollection(first ? { id: first.collection_id } : null);
        setSelected(emptySelection); setFocus(null); setTool('point');
      }
      client.removeQueries({ queryKey: ['coordinate-collection', wid, target] });
      client.removeQueries({ queryKey: ['coordinate-rows', wid, target] });
      setDeleteTarget(null);
      setNotice(`已删除坐标集合「${deleteTarget.name}」。`);
      await client.invalidateQueries({ queryKey: collectionListKey });
    });
  };
  const activeRef = mode === 'patch' ? current?.slide_ref : slide ? slideRef(slide) : null;
  const slideInfo = slideMetadata.data ?? slide;
  const width = mode === 'patch' ? current?.width ?? 0 : slideInfo?.metadata.dimensions_l0?.[0] ?? 0;
  const height = mode === 'patch' ? current?.height ?? 0 : slideInfo?.metadata.dimensions_l0?.[1] ?? 0;
  const slideName = slideInfo?.display_name || slideInfo?.relative_locator;
  const title = mode === 'patch' ? current?.name || '图块画布' : slideName || '切片浏览';
  const subtitle = mode === 'patch'
    ? `${rows.length} 个图块，已选 ${selected.size} · ${current?.slide_name || '请选择坐标集合'}`
    : `${width} × ${height} level-0 px · ${slideInfo?.metadata.mpp_x ? `${slideInfo.metadata.mpp_x} µm/px` : '原生 MPP 未知'}`;
  const windowSize = Number(current?.attrs.window_size_level0) || 1;
  const activeTool = mode === 'slide' ? (tool === 'roi' ? 'roi' : 'point') : (tool === 'roi' ? 'point' : tool);
  const panelStyle = {
    '--coordinate-left-width': leftWidth === null ? undefined : `${leftWidth}px`,
    '--coordinate-right-width': rightWidth === null ? undefined : `${rightWidth}px`,
  } as CSSProperties;
  return <main id="main-content" inert={openingBusy} className={`coordinate-layout ${mode === 'slide' ? 'coordinate-slide-mode' : ''}`} style={panelStyle} onKeyDown={event => {
    if (!(event.target instanceof HTMLElement) || !event.target.closest('.coordinate-viewer') || event.target.closest('input,textarea,select,button,a,[contenteditable="true"]')) return;
    if (mode === 'patch' && (event.key === 'Delete' || event.key === 'Backspace')) { event.preventDefault(); remove(); }
    if (mode === 'patch' && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z' && canEdit && current?.undo_available) { event.preventDefault(); void action.run(async () => { await ca.undo(wid, cid!); await refresh(); }); }
  }}>
    <CoordinatePanelHandle side="left" panelId={leftId} width={leftWidth} mode={mode}
      onWidth={value => setLeftWidths(previous => ({ ...previous, [mode]: value }))} />
    <aside id={leftId} className="coordinate-rail" aria-label={mode === 'patch' ? '坐标集合' : 'WSI 浏览'} data-testid="workspace-sidebar" hidden={leftWidth === 0}>
      {mode === 'patch' && <div className="coordinate-rail-actions">
        <button type="button" disabled={busy} onClick={() => { void submitOperation(readManifest(ca, wid, batchPolicy)); }}>重读批量清单</button>
        <label title="重读批量清单时，处理窗口超出 WSI 边界的 H5 坐标。">H5 越界坐标
          <select aria-label="批量导入时的 H5 越界坐标处理" value={batchPolicy} disabled={busy} onChange={e => setBatchPolicy(e.target.value as 'skip' | 'keep')}>
            <option value="skip">告警并跳过</option><option value="keep">保留待处理</option>
          </select>
        </label>
      </div>}
      <p className="workspace-directory"><span>服务工作目录</span><strong title={workspace.directory ?? ''}>{workspace.directory}</strong></p>
      {mode === 'slide' ? <>
        <div className="slide-controls-slot" ref={setSlideControlsHost} />
        <section className="coordinate-rail-section">
          <h2>WSI</h2>
          {!initial?.wsi && <>
            <ErrorNotice error={discovery.error} retry={() => void discovery.refetch()} />
            <ScanStatus scan={scan} directOnly={!!directorySlides} />
          </>}
          <ErrorNotice error={resources.error} retry={() => void resources.refetch()} />
          {slides.map(item => {
            const active = slide?.source_id === item.source_id && slide?.slide_id === item.slide_id && slide?.content_version === item.content_version;
            return <button type="button" className={`collection-item ${active ? 'active' : ''}`} key={`${item.source_id}:${item.slide_id}:${item.content_version}`}
              disabled={busy} aria-pressed={active} onClick={() => { setSlide(item); setTool('point'); setRoi(undefined); }}><span>{item.display_name || item.relative_locator}</span></button>;
          })}
        </section>
      </> : <>
        <section className="coordinate-rail-section">
          <h2>坐标集合</h2><ErrorNotice error={collections.error} retry={() => void collections.refetch()} />
          {collections.data?.items.map(item => {
            const active = cid === item.collection_id;
            const open = () => openCollection(item.collection_id);
            return <div key={item.collection_id} className="coordinate-collection-row">
              <button type="button" className={`collection-item ${active ? 'active' : ''}`} disabled={busy} aria-pressed={active} onClick={open}>
                <span>{item.name}<small>{String(item.attrs.reference_mpp)} µm/px</small></span>
                <span>{item.count}{item.warning_count ? ' ⚠' : ''}</span>
              </button>
              <CoordinateCollectionActions name={item.name} busy={busy} canDelete={canDeleteCollections}
                onOpen={open} onSave={() => showExport(item)} onDelete={() => { action.setError(null); setDeleteTarget(item); }} />
            </div>;
          })}
          {!collections.isPending && !collections.data?.items.length && <p className="small muted">尚无坐标集合。打开 H5，或从 Slide 切分。</p>}
        </section>
        <p className="rail-note">草稿自动保存；原 H5 与 WSI 保留。选择、筛选和视口仅留在当前页面。</p>
      </>}
    </aside>
    <section className="coordinate-center" aria-label="空间画布">
      <Suspense fallback={<p role="status">读取空间画布…</p>}>
        <CoordinateCanvas
          heading={<div className="coordinate-heading"><h1 title={title}>{title}</h1><p title={subtitle}>{subtitle}</p></div>}
          url={activeRef ? ca.slideUrl(wid, activeRef) : null}
          overviewUrl={activeRef ? ca.thumbnailUrl(wid, activeRef) : undefined}
          slideControls={mode === 'slide' ? {
            host: slideControlsHost,
            name: slideName || '尚未选择切片',
            metadata: slideMetadata.data?.metadata,
            metadataLoading: !!slide && slideMetadata.isPending,
            metadataError: slideMetadata.error ? errorMessage(slideMetadata.error) : null,
            retryMetadata: () => { void slideMetadata.refetch(); },
          } : undefined}
          width={width} height={height} rows={mode === 'patch' ? rows : emptyRows} windowSize={windowSize}
          selected={mode === 'patch' ? selected : emptySelection} focus={mode === 'patch' ? focus : null} viewRequest={viewRequest}
          unselectedMode={unselectedMode} unselectedAlpha={unselectedAlpha}
          backgroundMode={mode === 'patch' ? backgroundMode : 'alpha'} backgroundAlpha={mode === 'patch' ? backgroundAlpha : 1}
          tool={activeTool} multiSelect={mode === 'patch' && multiSelect} disabled={busy} roi={mode === 'slide' ? roi : null}
          onPick={pick} onBox={(ids, additive) => setSelection(new Set(additive ? [...selected, ...ids] : ids))}
          onAdd={(x, y) => {
            if (!canEdit || !cid) return;
            void action.run(async () => {
              const row = await ca.add(wid, cid, x, y);
              await refresh();
              setSelected(new Set([row.patch_id])); setFocus(row.patch_id);
            });
          }}
          onRoi={rect => { setRoi(rect); setTool('point'); }}
        >
          {connectionError}
          <ErrorNotice error={action.error} dismiss={() => action.setError(null)}
            retry={failedSubmission ? () => { void submitOperation(failedSubmission); } : undefined} />
          <ErrorNotice error={poll.error} retry={() => { void poll.refetch(); }} />
          {mode === 'patch' && <ErrorNotice error={detail.error || rowsQuery.error} retry={() => { void refresh(); }} />}
          {notice && <div className="coordinate-notice"><p role="status">{notice}</p>
            <button type="button" aria-label="关闭通知" onClick={() => setNotice('')}>×</button>
          </div>}
          {liveOperation && activeOperation(liveOperation) && <div className="coordinate-progress" role="status">
            <span>{submission?.label} · {liveOperation.state === 'queued' ? '排队' : '进行中'} · {liveOperation.phase === 'tissue'
              ? '识别组织前景' : `${liveOperation.processed}${liveOperation.total !== null ? ` / ${liveOperation.total}` : ''}`}</span>
            <progress max={Math.max(1, liveOperation.total ?? liveOperation.processed)} value={liveOperation.processed} />
            <button type="button" onClick={cancelOperation}>取消操作</button>
          </div>}
          {!!liveOperation?.result?.errors?.length && <details className="coordinate-warning" open>
            <summary>{liveOperation.result.errors.length} 个文件问题；成功文件已分别打开</summary>
            <ul>{liveOperation.result.errors.map((item, index) => <li key={index}>{item.path}：{item.message}</li>)}</ul>
          </details>}
          {mode === 'patch' && current && rowsReady && !rows.length && <p className="coordinate-notice">{current.source_count === 0 ? current.source_h5 ? '源 H5 是合法空集。' : '切分结果为空（未生成 Patch），可调整范围或组织阈值后重试。' : current.skipped_count === current.source_count ? '所有源行均因异常被明确跳过，当前为空集（有告警）。' : '当前草稿为空，可在画布新增或撤销删除。'}</p>}
        </CoordinateCanvas>
      </Suspense>
    </section>
    <CoordinatePanelHandle side="right" panelId={rightId} width={rightWidth} onWidth={setRightWidth} />
    <aside id={rightId} className="coordinate-details" aria-label={mode === 'patch' ? 'Patch 操作侧栏' : 'Slide 切分参数'} hidden={rightWidth === 0}>
      {mode === 'patch' && <>
        <div className="coordinate-panel-tabs" role="tablist" aria-label="Patch 侧栏分页" onKeyDown={event => {
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
          event.preventDefault();
          const next = event.key === 'Home' ? 'edit' : event.key === 'End' ? 'detail' : sideTab === 'edit' ? 'detail' : 'edit';
          setSideTab(next);
          event.currentTarget.querySelector<HTMLButtonElement>(`[data-tab="${next}"]`)?.focus();
        }}>
          {sideTabs.map(([id, label]) => <button type="button" key={id} id={`${rightId}-${id}-tab`}
            data-tab={id} role="tab" aria-selected={sideTab === id} aria-controls={`${rightId}-${id}`}
            tabIndex={sideTab === id ? 0 : -1} onClick={() => setSideTab(id)}>{label}</button>)}
        </div>
        <div id={`${rightId}-edit`} className="coordinate-tab-panel coordinate-editor" role="tabpanel"
          aria-labelledby={`${rightId}-edit-tab`} hidden={sideTab !== 'edit'}>
          {current ? <>
            <section className="coordinate-editor-group" aria-label="画布工具">
              <div className="coordinate-group-heading"><h2>选择与编辑</h2><span>已选 {selected.size}</span></div>
              <div className="coordinate-edit-tools">
                {patchTools.map(([value, label]) => <button type="button" key={value} aria-pressed={activeTool === value}
                  disabled={!canEdit} onClick={() => setTool(value)}>{label}</button>)}
                <button type="button" aria-pressed={multiSelect} disabled={!canEdit}
                  onClick={() => setMultiSelect(value => !value)}>多选</button>
              </div>
              <div className="coordinate-selection-tools">
                <button type="button" className="danger-button" aria-label={`删除所选（${selected.size}）`} disabled={!canEdit || !selected.size} onClick={remove}>删除所选</button>
                <button type="button" disabled={!canEdit || !current.undo_available} onClick={() => { void action.run(async () => { await ca.undo(wid, cid!); await refresh(); }); }}>撤销</button>
                <button type="button" className="primary" disabled={!canEdit} onClick={() => showExport(current)}>导出 H5</button>
                <button type="button" disabled={busy} onClick={() => { void refresh(); }}>刷新集合</button>
              </div>
            </section>
            <section className="coordinate-editor-group" aria-label="筛选 Patch">
              <div className="coordinate-group-heading"><h2>筛选</h2><span>匹配 {hits.length}</span></div>
              <form className="coordinate-filters" onSubmit={submit(() => { setFilter(draft); setSelection(new Set(matchingRows(rows, draft).map(row => row.patch_id)), true); setRowPage(0); })}>
                <input aria-label="搜索 ID 与 metadata" placeholder="搜索 ID 与 metadata" value={draft.search} disabled={!rowsReady || busy} onChange={e => setDraft(previous => ({ ...previous, search: e.target.value }))} />
                <details className="coordinate-field-filter">
                  <summary>字段筛选</summary>
                  <label>顶层字段<input aria-label="筛选字段" value={draft.key} onChange={e => setDraft(previous => ({ ...previous, key: e.target.value }))} placeholder="tissue_fraction / source_row" /></label>
                  <label>精确值<input aria-label="筛选字段值" value={draft.value} onChange={e => setDraft(previous => ({ ...previous, value: e.target.value }))} /></label>
                </details>
                <div className="coordinate-selection-tools">
                  <button type="submit" disabled={!rowsReady || busy}>筛选并选中</button>
                  <button type="button" disabled={busy} onClick={() => { setFilter(emptyCoordinateFilter); setDraft(emptyCoordinateFilter); }}>清除条件</button>
                </div>
              </form>
              <div className="coordinate-selection-tools">
                <button type="button" disabled={!rowsReady || busy} onClick={() => setSelection(new Set(hits.map(row => row.patch_id)))}>全选筛选结果</button>
                <button type="button" disabled={!rowsReady || busy} onClick={() => setSelection(new Set(hits.filter(row => !selected.has(row.patch_id)).map(row => row.patch_id)))}>反选</button>
                <button type="button" disabled={busy} onClick={() => setSelection(new Set())}>取消选择</button>
                <button type="button" disabled={!focus || busy} onClick={() => { if (focus) locatePatch(focus); }}>定位焦点</button>
              </div>
            </section>
            <details className="coordinate-layer-settings">
              <summary>图层显示</summary>
              <div className="coordinate-layers">
                <label>未选中 Patch<select aria-label="未选中 Patch 显示" value={unselectedMode} onChange={e => setUnselectedMode(e.target.value as typeof unselectedMode)}><option value="hidden">隐藏</option><option value="alpha">调整透明度</option><option value="full">完全显示</option></select></label>
                <label>不透明度 {Math.round(unselectedAlpha * 100)}%<input aria-label="未选中 Patch 不透明度" type="range" min="0" max="1" step="0.01" disabled={unselectedMode !== 'alpha'} value={unselectedAlpha} onChange={e => setUnselectedAlpha(Number(e.target.value))} /></label>
                <label>非 H5 背景<select aria-label="非 H5 背景显示" value={backgroundMode} onChange={e => setBackgroundMode(e.target.value as typeof backgroundMode)}><option value="hidden">不显示</option><option value="alpha">调整透明度</option><option value="checker">棋盘格</option></select></label>
                <label>不透明度 {Math.round(backgroundAlpha * 100)}%<input aria-label="非 H5 背景不透明度" type="range" min="0" max="1" step="0.01" disabled={backgroundMode !== 'alpha'} value={backgroundAlpha} onChange={e => setBackgroundAlpha(Number(e.target.value))} /></label>
              </div>
            </details>
            {current.warning_count > 0 && <details className="coordinate-warning"><summary>源 {current.source_count} 行，跳过 {current.skipped_count} 行，异常 {current.warning_count} 行</summary><p>当前草稿 {current.count} 行。异常坐标保持原值，保留的异常行不能完整取图。</p><ul>{current.warnings.map((warning, index) => <li key={index}>ID {warning.patch_id}：{warning.reason}</li>)}</ul></details>}
            {rowsQuery.isFetching && <p className="small" role="status">读取坐标…</p>}
            <div className="coordinate-row-navigation">
              <button type="button" aria-expanded={rowList} onClick={() => setRowList(value => !value)}>坐标列表（{hits.length}）</button>
              <p className="small muted">Ctrl/Cmd 增减选择，Shift 源序连选。方向键切换，Delete 删除，Ctrl/Cmd+Z 撤销。</p>
              {rowList && <>
                <div className="coordinate-row-table"><table><thead><tr><th>选择 / ID</th><th>level-0 x, y</th><th>组织比例</th><th>状态</th></tr></thead><tbody>{hits.slice(rowPage * 100, rowPage * 100 + 100).map(row => <tr key={row.patch_id} aria-selected={selected.has(row.patch_id)}><td><button type="button" disabled={busy} onClick={event => pick(row.patch_id, { toggle: multiSelect || event.ctrlKey || event.metaKey, range: event.shiftKey })}>{selected.has(row.patch_id) ? '☑' : '☐'} {row.patch_id}</button></td><td>{row.x}, {row.y}</td><td>{row.tissue_fraction.toFixed(4)}</td><td>{row.warning ? '⚠ 异常坐标' : '有效'}</td></tr>)}</tbody></table></div>
                <div className="coordinate-selection-tools"><button type="button" disabled={!rowPage} onClick={() => setRowPage(value => value - 1)}>上一页</button><span>{rowPage + 1} / {Math.max(1, Math.ceil(hits.length / 100))}</span><button type="button" disabled={(rowPage + 1) * 100 >= hits.length} onClick={() => setRowPage(value => value + 1)}>下一页</button></div>
              </>}
            </div>
          </> : <Empty title="请选择一个坐标集合"><p>使用「打开文件」选择 WSI 和 H5，或从切片生成。</p></Empty>}
        </div>
        <div id={`${rightId}-detail`} className="coordinate-tab-panel" role="tabpanel"
          aria-labelledby={`${rightId}-detail-tab`} hidden={sideTab !== 'detail'}>
          {sideTab === 'detail' && rightWidth !== 0 && (current && focused
            ? <CoordinateDetails collection={current} row={focused} imageUrl={ca.imageUrl(wid, cid!, focused.patch_id)} selectedCount={selected.size} />
            : <Empty title={current ? '没有焦点 Patch' : '请选择一个坐标集合'}><p>点选一个 Patch 后查看详情。</p></Empty>)}
        </div>
      </>}
      {mode === 'slide' && (!nativeSplit
        ? <Empty title="需要更新后端"><p>当前服务需更新后才能按 WSI 原生金字塔层切分。</p></Empty>
        : !slide
          ? <Empty title="选择一张 WSI"><p>请从左侧列表选择切片，或使用「打开文件」。</p></Empty>
          : <div className="coordinate-tab-panel">
              <ErrorNotice error={slideMetadata.error} retry={() => { void slideMetadata.refetch(); }} />
              {slideMetadata.isPending && <p className="small" role="status">读取当前 WSI 的原生层级…</p>}
              {slideMetadata.data && <CoordinateSplit key={slideMetadata.data.content_version + ':' + slideMetadata.data.slide_id}
                resource={slideMetadata.data} slideRef={slideRef(slide)} roi={roi} busy={busy} start={start}
                splitRequest={options => ca.split(wid, options)} onRoiTool={() => setTool('roi')} />}
            </div>)}
    </aside>
    {deleteConfirm && <Modal title="删除所选 Patch" close={() => setDeleteConfirm(null)}>
      <p>从草稿删除选中的 {deleteConfirm.length} 个 Patch？当前会话可撤销。</p>
      <div className="form-actions">
        <button type="button" onClick={() => setDeleteConfirm(null)}>取消</button>
        <button type="button" className="danger-button" disabled={busy} onClick={() => { void performDelete(deleteConfirm); }}>确认删除 {deleteConfirm.length} 个</button>
      </div>
    </Modal>}
    {deleteTarget && <Modal title="删除坐标集合" close={() => { if (!busy) setDeleteTarget(null); }}>
      <p>将永久删除工作区内的「{deleteTarget.name}」及其草稿修改。原始 H5 与 WSI 文件会保留。</p>
      <ErrorNotice error={action.error} />
      <div className="form-actions">
        <button type="button" disabled={busy} onClick={() => setDeleteTarget(null)}>取消</button>
        <button type="button" className="danger-button" disabled={busy || !canDeleteCollections} onClick={() => { void confirmCollectionDelete(); }}>确认删除集合</button>
      </div>
    </Modal>}
    {exportTarget && <CoordinateExport key={exportTarget.collection.collection_id} collection={exportTarget.collection}
      collections={collections.data?.items ?? []} parentFields={exportTarget.parentFields} busy={busy} error={action.error || poll.error}
      operation={liveOperation} cancel={cancelOperation} start={start} close={() => setExportTarget(null)}
      exportRequest={options => ca.export(wid, exportTarget.collection.collection_id, options)} />}
  </main>;
}

function CoordinateDetails({ collection, row, imageUrl, selectedCount }: { collection: CoordinateCollection; row: CoordinateRow; imageUrl: string; selectedCount: number }) {
  const [image, setImage] = useState<{ url: string; source: string } | null>(null), [failure, setFailure] = useState<unknown>(null), [attempt, setAttempt] = useState(0);
  useEffect(() => {
    setImage(null); setFailure(null);
    if (row.warning) return;
    const controller = new AbortController(); let objectUrl: string | null = null;
    imageBlob(imageUrl, controller.signal, 'no-store').then(blob => { if (!controller.signal.aborted) { objectUrl = URL.createObjectURL(blob); setImage({ url: objectUrl, source: imageUrl }); } }).catch(error => { if (!controller.signal.aborted) setFailure(error); });
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [imageUrl, row.warning, attempt]);
  const attrs = collection.attrs;
  return <><div className="detail-heading"><h2>Patch 详情</h2><span className="version-chip">已选 {selectedCount}</span></div><p className="detail-id">ID {row.patch_id}</p>
    {row.warning ? <div className="coordinate-warning">⚠ {row.warning}<p>只显示有效交集和警示边框，不执行越界完整取图。</p></div> : <><div className="coordinate-original">{image?.source === imageUrl ? <img src={image.url} alt={`Patch ${row.patch_id}`} /> : <p role="status">{failure ? '图像读取失败' : '读取 Patch…'}</p>}</div><ErrorNotice error={failure} retry={() => setAttempt(value => value + 1)} /><div className="image-caption"><span>{String(attrs.reference_size)} × {String(attrs.reference_size)} px</span><a href={imageUrl} target="_blank" rel="noreferrer">打开原图</a></div></>}
    <ReadonlyData value={{ WSI: collection.slide_name, image_uid: attrs.image_uid, coords: [row.x, row.y], window_size_level0: attrs.window_size_level0, reference_mpp: attrs.reference_mpp, effective_reference_mpp: attrs.effective_reference_mpp, field_um: [attrs.field_um_x, attrs.field_um_y], native_mpp: [attrs.native_mpp_x, attrs.native_mpp_y], small_upsampling: attrs.small_upsampling }} />
    <section className="detail-section"><h3>只读 metadata</h3><ReadonlyData value={rowFields(row)} /></section><details className="detail-section"><summary>集合属性与来源</summary><p className="small">{collection.source_h5 || '由 Slide 切分创建'}</p><ReadonlyData value={attrs} /></details>
  </>;
}
