import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useApi } from '../api/service-context';
import type { Job } from '../api/types';
import { ErrorNotice, Modal, useAction } from './shared';

const stateLabel: Record<Job['state'], string> = { queued: '等待中', running: '运行中', succeeded: '已完成', failed: '失败', cancelled: '已取消', interrupted: '已中断' };
export function Jobs({ wid, close }: { wid: string; close: () => void }) {
  const api = useApi();
  const query = useQuery({ queryKey: ['jobs', wid], queryFn: ({ signal }) => api.jobs(wid, signal), retry: false, refetchInterval: query => query.state.data?.items.some(job => job.state === 'running' || job.state === 'queued') ? 1200 : 5000 });
  const client = useQueryClient(), previous = useRef('');
  useEffect(() => {
    const signature = JSON.stringify(query.data?.items.map(job => [job.job_id, job.state, job.checkpoint, job.result]));
    if (query.data && previous.current !== signature) { void client.invalidateQueries({ queryKey: ['patches', wid] }); void client.invalidateQueries({ queryKey: ['collections', wid] }); }
    previous.current = signature;
  }, [query.data, client, wid]);
  return <Modal title="任务与导入报告" close={close} wide><section data-testid="jobs" aria-label="任务列表"><ErrorNotice error={query.error} retry={() => void query.refetch()} />{query.isPending && <p role="status">读取任务…</p>}{!query.isPending && !query.data?.items.length && <p className="muted">暂无任务。导入清单后会显示进度和逐行报告。</p>}{query.data?.items.map(job => <JobItem key={job.job_id} job={job} refresh={() => { void query.refetch(); }} />)}</section></Modal>;
}
function JobItem({ job, refresh }: { job: Job; refresh: () => void }) {
  const api = useApi();
  const [open, setOpen] = useState(false), action = useAction();
  const detail = useQuery({ queryKey: ['job', job.job_id], enabled: open, queryFn: ({ signal }) => api.job(job.job_id, signal), retry: false, refetchInterval: open && ['queued', 'running'].includes(job.state) ? 1200 : false });
  const current = detail.data ?? job;
  const result = current.result ?? { succeeded: 0, skipped: 0, conflict: 0, failed: 0 };
  const rows = current.rows?.filter(row => row.status === 'failed' || row.status === 'conflict' || row.issues?.length) ?? [];
  return <article className="job-item"><div className="section-heading"><h3>{job.kind === 'import' ? '清单导入' : job.kind ?? '导入任务'}</h3><span className={`job-state state-${current.state}`}>{stateLabel[current.state]}</span></div><p className="small muted job-id">{job.job_id}</p><div className="job-progress"><progress aria-label={`任务 ${job.job_id} 进度`} max={Math.max(1, current.total)} value={current.checkpoint ?? 0} /><span>{current.checkpoint ?? 0} / {current.total ?? 0}</span></div><p className="job-counts">成功 {result.succeeded}　跳过 {result.skipped}　冲突 {result.conflict}　失败 {result.failed}</p><ErrorNotice error={action.error || current.error} /><div className="job-actions">{['running', 'queued'].includes(current.state) && <button type="button" disabled={action.busy || current.cancel_requested} onClick={() => void action.run(async () => { await api.cancelJob(job.job_id); refresh(); void detail.refetch(); })}>{current.cancel_requested ? '等待取消…' : '取消任务'}</button>}{['cancelled', 'interrupted'].includes(current.state) && <button type="button" disabled={action.busy} onClick={() => void action.run(async () => { await api.resumeJob(job.job_id, 'continue'); refresh(); void detail.refetch(); })}>从检查点恢复</button>}{!['queued', 'running'].includes(current.state) && (result.failed > 0 || result.conflict > 0 || current.state === 'failed') && <button type="button" disabled={action.busy} onClick={() => void action.run(async () => { await api.resumeJob(job.job_id, 'retry_errors'); refresh(); void detail.refetch(); })}>重试错误行</button>}<button type="button" className="quiet" aria-expanded={open} onClick={() => setOpen(value => !value)}>{open ? '收起逐行报告' : '查看逐行报告'}</button></div>{open && <div className="job-report"><ErrorNotice error={detail.error} retry={() => void detail.refetch()} />{detail.isPending ? <p role="status">读取报告…</p> : !rows.length ? <p className="small muted">没有行级错误。</p> : <table><thead><tr><th>External patch ID</th><th>状态</th><th>说明</th></tr></thead><tbody>{rows.map((row, index) => <tr key={`${row.external_patch_id}:${index}`}><td>{row.external_patch_id}</td><td>{row.status}</td><td>{JSON.stringify(row.issues)}</td></tr>)}</tbody></table>}</div>}</article>;
}
