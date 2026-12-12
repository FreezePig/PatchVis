import { useRef, type KeyboardEvent, type PointerEvent } from 'react';

export type PanelSide = 'left' | 'right';

interface Props {
  side: PanelSide;
  panelId: string;
  width: number | null;
  onWidth: (width: number | null) => void;
  mode?: 'patch' | 'slide';
}

const limits = {
  left: { min: 168, fraction: 0.31 },
  right: { min: 248, fraction: 0.39 },
};
const SNAP_WIDTH = 28;

export function CoordinatePanelHandle({ side, panelId, width, onWidth, mode }: Props) {
  const scope = mode ?? 'shared';
  const lastWidths = useRef<Partial<Record<typeof scope, number | null>>>({});
  const drag = useRef<{ id: number; x: number; width: number; layoutWidth: number; scope: typeof scope } | null>(null);
  const dragged = useRef(false);
  const collapsed = width === 0;
  const sideLabel = side === 'left' ? '左侧栏' : '右侧栏';
  const direction = side === 'left' ? 1 : -1;
  const arrow = (side === 'left') === collapsed ? '›' : '‹';

  const measure = (button: HTMLButtonElement) => ({
    width: document.getElementById(panelId)?.getBoundingClientRect().width ?? 0,
    layoutWidth: button.closest('.coordinate-layout')?.getBoundingClientRect().width ?? 0,
  });
  const resize = (candidate: number, layoutWidth: number) => {
    const limit = limits[side];
    const maximum = Math.max(limit.min, Math.floor(layoutWidth * limit.fraction));
    onWidth(candidate <= SNAP_WIDTH ? 0 : Math.min(maximum, Math.max(limit.min, Math.round(candidate))));
  };
  const toggle = () => {
    if (collapsed) onWidth(lastWidths.current[scope] ?? null);
    else { lastWidths.current[scope] = width; onWidth(0); }
  };
  const start = (event: PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return;
    dragged.current = false;
    if (!window.matchMedia('(min-width: 901px)').matches) return;
    drag.current = { id: event.pointerId, x: event.clientX, scope, ...measure(event.currentTarget) };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const move = (event: PointerEvent<HTMLButtonElement>) => {
    const state = drag.current;
    if (!state || state.id !== event.pointerId || state.scope !== scope) return;
    const delta = (event.clientX - state.x) * direction;
    if (Math.abs(delta) < 4 && !dragged.current) return;
    if (!dragged.current && state.width > 0) lastWidths.current[scope] = width;
    dragged.current = true;
    resize(state.width + delta, state.layoutWidth);
  };
  const stop = (event: PointerEvent<HTMLButtonElement>) => {
    if (drag.current?.id === event.pointerId) drag.current = null;
  };
  const key = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    if ((event.key === 'ArrowLeft' || event.key === 'ArrowRight') && !window.matchMedia('(min-width: 901px)').matches) return;
    event.preventDefault();
    if (event.key === 'Home') {
      if (!collapsed) toggle();
    } else if (event.key === 'End') {
      if (collapsed) toggle();
    } else {
      const measured = measure(event.currentTarget);
      const step = event.key === 'ArrowRight' ? direction : -direction;
      // Keyboard adjustment at the minimum width reaches the collapsed stop.
      if (step < 0 && measured.width <= limits[side].min) { if (!collapsed) toggle(); }
      else resize(measured.width + step * 24 + (collapsed && step > 0 ? SNAP_WIDTH : 0), measured.layoutWidth);
    }
  };

  return <button type="button" className={`coordinate-divider coordinate-divider-${side}`}
    aria-controls={panelId} aria-expanded={!collapsed} aria-label={`${collapsed ? '展开' : '收起'}${sideLabel}`}
    title={`拖动调整${sideLabel}宽度，点击${collapsed ? '展开' : '收起'}`}
    onPointerDown={start} onPointerMove={move} onPointerUp={stop} onPointerCancel={stop} onLostPointerCapture={stop}
    onKeyDown={key} onClick={event => {
      if (!dragged.current || event.detail === 0) toggle();
      dragged.current = false;
    }}>
    <span className="coordinate-divider-arrow" aria-hidden="true">{arrow}</span>
    <span className="coordinate-divider-label" aria-hidden="true">{collapsed ? '展开' : '收起'}{sideLabel}</span>
  </button>;
}
