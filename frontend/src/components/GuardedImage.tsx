import { useEffect, useRef, useState } from 'react';
import { imageBlob, errorMessage } from '../api/client';

interface Props {
  src: string; identity: string; alt: string; className?: string; lazy?: boolean;
  valid?: () => boolean; onReady?: () => void; retryable?: boolean;
}
export function GuardedImage({ src, identity, alt, className = '', lazy = false, valid, onReady, retryable = true }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const active = useRef({ identity, src }); active.current = { identity, src };
  const generation = useRef(0);
  const validity = useRef(valid); validity.current = valid;
  const readyCallback = useRef(onReady); readyCallback.current = onReady;
  const [visible, setVisible] = useState(!lazy), [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ identity: string; src: string; generation: number; url?: string; error?: string; loaded?: boolean } | null>(null);
  useEffect(() => {
    if (!lazy || !host.current || typeof IntersectionObserver === 'undefined') { setVisible(true); return; }
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) { setVisible(true); observer.disconnect(); } }, { rootMargin: '180px' });
    observer.observe(host.current);
    return () => observer.disconnect();
  }, [lazy]);
  useEffect(() => {
    setResult(null);
    if (!visible || (validity.current && !validity.current())) return;
    const controller = new AbortController(), requestGeneration = ++generation.current;
    const isActive = () => !controller.signal.aborted && generation.current === requestGeneration && active.current.identity === identity && active.current.src === src && (!validity.current || validity.current());
    let objectUrl: string | undefined;
    imageBlob(src, controller.signal).then(blob => {
      if (!isActive()) return;
      objectUrl = URL.createObjectURL(blob);
      setResult({ identity, src, generation: requestGeneration, url: objectUrl });
    }).catch(error => { if (isActive()) setResult({ identity, src, generation: requestGeneration, error: errorMessage(error) }); });
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [src, identity, visible, attempt]);
  const current = result?.identity === identity && result.src === src && (!valid || valid()) ? result : null;
  const isActiveFrame = () => !!current && active.current.identity === identity && active.current.src === src && generation.current === current.generation && (!validity.current || validity.current());
  return <div ref={host} className={`guarded-image ${className}`} aria-busy={visible && !current?.loaded && !current?.error}>
    {current?.url && <img src={current.url} alt={alt} className={current.loaded ? 'image-ready' : 'image-pending'} draggable={false} onLoad={() => {
      if (isActiveFrame()) { setResult(previous => previous?.generation === current.generation && previous.url === current.url ? { ...previous, loaded: true } : previous); readyCallback.current?.(); }
    }} onError={() => { if (isActiveFrame()) setResult({ identity, src, generation: current.generation, error: '图像无法解码，请重试' }); }} />}
    {current?.error ? <div className="image-error" role="alert"><span>{current.error}</span>{retryable && <button type="button" onClick={event => { event.stopPropagation(); setAttempt(x => x + 1); }}>重试图像</button>}</div> : !current?.loaded && <span className="image-loading">{visible ? '读取图像…' : '等待显示'}</span>}
  </div>;
}
