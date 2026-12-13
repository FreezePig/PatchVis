import { useEffect, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { errorMessage } from '../api/client';

export function ErrorNotice({ error, retry, retrying = false, dismiss }: { error: unknown; retry?: () => void; retrying?: boolean; dismiss?: () => void }) {
  if (!error) return null;
  return <div className="error-notice" role="alert">
    <span>{errorMessage(error)}</span>
    {retry && <button type="button" disabled={retrying} onClick={retry}>{retrying ? '重试中…' : '重试'}</button>}
    {dismiss && <button type="button" aria-label="关闭错误" onClick={dismiss}>×</button>}
  </div>;
}
export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="empty-state"><div className="empty-frame" aria-hidden="true"><span /></div><h2>{title}</h2>{children && <div className="empty-copy">{children}</div>}</div>;
}
export function Modal({ title, children, close, wide = false }: { title: string; children: ReactNode; close: () => void; wide?: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const previous = document.activeElement;
    dialog.current?.querySelector<HTMLElement>('button, input, select, textarea')?.focus();
    return () => { if (previous instanceof HTMLElement && previous.isConnected) previous.focus(); };
  }, []);
  return <div className="modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) close(); }}><dialog open className={`modal ${wide ? 'modal-wide' : ''}`} aria-label={title} aria-modal="true" ref={dialog} onKeyDown={e => {
    if (e.key === 'Escape') { e.stopPropagation(); close(); }
    if (e.key === 'Tab') {
      const controls = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('button, input, select, textarea, [tabindex="0"]')).filter(el => !el.hasAttribute('disabled'));
      const first = controls[0], last = controls[controls.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
    }
  }}><div className="modal-heading"><h2>{title}</h2><button type="button" className="icon-button" aria-label="关闭面板" onClick={close}>×</button></div>{children}</dialog></div>;
}
export function useAction() {
  const [busy, setBusy] = useState(false), [error, setError] = useState<unknown>(null);
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError(null);
    try { await action(); } catch (err) { setError(err); } finally { setBusy(false); }
  };
  return { busy, error, run, setError };
}
export function submit(action: () => void) { return (event: FormEvent) => { event.preventDefault(); action(); }; }
export function ReadonlyData({ value }: { value: Record<string, unknown> | undefined }) {
  if (!value || !Object.keys(value).length) return <p className="muted small">无已有字段</p>;
  return <dl className="metadata-list">{Object.entries(value).map(([key, v]) => <div key={key}><dt>{key}</dt><dd>{typeof v === 'object' ? JSON.stringify(v) : String(v ?? '—')}</dd></div>)}</dl>;
}
