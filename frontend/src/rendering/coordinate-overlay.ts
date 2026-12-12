import type { CoordinateRow } from '../api/coordinates';

export interface CoordinateRect { x: number; y: number; width: number; height: number }
export interface CoordinatePoint { x: number; y: number }
export type UnselectedMode = 'hidden' | 'alpha' | 'full';
export type BackgroundMode = 'hidden' | 'alpha' | 'checker';
export interface CoordinateEntry {
  row: CoordinateRow;
  /** The original window, including any portion outside the WSI. */
  rect: CoordinateRect | null;
  /** Only this intersection contributes to H5 coverage. */
  clipped: CoordinateRect | null;
  warning: string | null;
}
export interface CoordinateLayout {
  width: number;
  height: number;
  windowSize: number;
  /** Source rows first, then added rows in their original array order. */
  entries: CoordinateEntry[];
  byId: Map<string, CoordinateEntry>;
}
export interface CoordinateProjection { x: number; y: number; scaleX: number; scaleY: number }
export interface CoordinatePreview {
  kind: 'add' | 'box' | 'roi';
  rect: CoordinateRect;
  invalid?: boolean;
}
export interface CoordinateOverlayOptions {
  layout: CoordinateLayout;
  selected: ReadonlySet<string>;
  focus: string | null;
  projection: CoordinateProjection;
  cssWidth: number;
  cssHeight: number;
  dpr: number;
  unselectedMode: UnselectedMode;
  unselectedAlpha: number;
  backgroundMode: BackgroundMode;
  backgroundAlpha: number;
  preview?: CoordinatePreview | null;
}

const colors = {
  mask: '#18222c', checker: '#30414f', selected: '#2387d1',
  boundary: '#8f9ca8', warning: '#f0b34e', focus: '#ffffff',
};
export const COORDINATE_BOUNDARY_WIDTH = 2;

export function intersectRects(a: CoordinateRect, b: CoordinateRect): CoordinateRect | null {
  const x = Math.max(a.x, b.x), y = Math.max(a.y, b.y);
  const right = Math.min(a.x + a.width, b.x + b.width), bottom = Math.min(a.y + a.height, b.y + b.height);
  return right > x && bottom > y ? { x, y, width: right - x, height: bottom - y } : null;
}

export function rectFromPoints(a: CoordinatePoint, b: CoordinatePoint): CoordinateRect {
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(b.x - a.x), height: Math.abs(b.y - a.y) };
}

export function createCoordinateLayout(rows: readonly CoordinateRow[], windowSize: number, width: number, height: number): CoordinateLayout {
  const slide = { x: 0, y: 0, width, height };
  const ordered = rows.map((row, index) => ({ row, index })).sort((a, b) => {
    const aSource = a.row.source_row, bSource = b.row.source_row;
    if (aSource !== null && bSource !== null && aSource !== bSource) return aSource - bSource;
    if (aSource === null && bSource !== null) return 1;
    if (aSource !== null && bSource === null) return -1;
    return a.index - b.index;
  });
  const entries = ordered.map(({ row }): CoordinateEntry => {
    const finite = [row.x, row.y, windowSize, row.x + windowSize, row.y + windowSize].every(Number.isFinite) && windowSize > 0;
    const rect = finite ? { x: row.x, y: row.y, width: windowSize, height: windowSize } : null;
    const clipped = rect && width > 0 && height > 0 ? intersectRects(rect, slide) : null;
    const outside = !!rect && (!clipped || clipped.width !== rect.width || clipped.height !== rect.height);
    return { row, rect, clipped, warning: row.warning || (!rect ? '坐标或窗口无效' : outside ? '窗口超出 WSI 边界，仅显示有效交集' : null) };
  });
  return { width, height, windowSize, entries, byId: new Map(entries.map(entry => [entry.row.patch_id, entry])) };
}

function contains(rect: CoordinateRect, point: CoordinatePoint): boolean {
  return point.x >= rect.x && point.y >= rect.y && point.x < rect.x + rect.width && point.y < rect.y + rect.height;
}

/** Selected windows take precedence when windows overlap. */
export function pickCoordinate(layout: CoordinateLayout, point: CoordinatePoint, selected: ReadonlySet<string>): CoordinateEntry | null {
  let fallback: CoordinateEntry | null = null;
  for (let index = layout.entries.length - 1; index >= 0; index--) {
    const entry = layout.entries[index];
    if (!entry.rect || !contains(entry.rect, point)) continue;
    if (selected.has(entry.row.patch_id)) return entry;
    fallback ??= entry;
  }
  return fallback;
}

export function coordinatesInBox(layout: CoordinateLayout, rect: CoordinateRect): string[] {
  return layout.entries.filter(entry => entry.rect && intersectRects(entry.rect, rect)).map(entry => entry.row.patch_id);
}

/** Integer level-0 edges, clipped before returning a positive-area ROI. */
export function clippedRoundedRoi(rect: CoordinateRect, width: number, height: number): CoordinateRect | null {
  if (![rect.x, rect.y, rect.width, rect.height, width, height].every(Number.isFinite) || width <= 0 || height <= 0) return null;
  const clipped = intersectRects(rect, { x: 0, y: 0, width, height });
  if (!clipped) return null;
  const x = Math.max(0, Math.round(clipped.x)), y = Math.max(0, Math.round(clipped.y));
  const right = Math.min(Math.floor(width), Math.round(clipped.x + clipped.width));
  const bottom = Math.min(Math.floor(height), Math.round(clipped.y + clipped.height));
  return right > x && bottom > y ? { x, y, width: right - x, height: bottom - y } : null;
}

export function addWindowAt(point: CoordinatePoint, windowSize: number, width: number, height: number): { rect: CoordinateRect; valid: boolean } {
  const rect = { x: Math.round(point.x), y: Math.round(point.y), width: windowSize, height: windowSize };
  const valid = [rect.x, rect.y, windowSize, width, height].every(Number.isFinite) && windowSize > 0 && rect.x >= 0 && rect.y >= 0 && rect.x + windowSize <= width && rect.y + windowSize <= height;
  return { rect, valid };
}

export function projectRect(rect: CoordinateRect, projection: CoordinateProjection): CoordinateRect {
  return { x: projection.x + rect.x * projection.scaleX, y: projection.y + rect.y * projection.scaleY, width: rect.width * projection.scaleX, height: rect.height * projection.scaleY };
}

export function describeCoordinate(entry: CoordinateEntry, windowSize: number): string {
  const { row } = entry;
  return `Patch ${row.patch_id} · (${row.x}, ${row.y}) · ${windowSize} × ${windowSize} level-0 px${entry.warning ? ` · 异常：${entry.warning}` : ''}`;
}

type Layer = { canvas: HTMLCanvasElement; context: CanvasRenderingContext2D };
type CanvasFactory = () => HTMLCanvasElement;
function layer(canvas: HTMLCanvasElement): Layer {
  const context = canvas.getContext('2d');
  if (!context) throw new Error('当前浏览器无法创建 Canvas 2D 坐标图层');
  return { canvas, context };
}

/** All drawing coordinates are CSS pixels; the backing store alone uses DPR. */
export function prepareCoordinateCanvas(canvas: HTMLCanvasElement, cssWidth: number, cssHeight: number, dpr: number): CanvasRenderingContext2D {
  const ratio = Number.isFinite(dpr) && dpr > 0 ? dpr : 1;
  const width = Math.max(1, Math.round(cssWidth * ratio)), height = Math.max(1, Math.round(cssHeight * ratio));
  if (canvas.width !== width) canvas.width = width;
  if (canvas.height !== height) canvas.height = height;
  const context = canvas.getContext('2d');
  if (!context) throw new Error('当前浏览器无法创建 Canvas 2D 坐标图层');
  // Backing dimensions are integers; the two effective scales can differ from DPR.
  context.setTransform(cssWidth > 0 ? width / cssWidth : ratio, 0, 0, cssHeight > 0 ? height / cssHeight : ratio, 0, 0);
  context.globalCompositeOperation = 'source-over';
  context.globalAlpha = 1;
  context.clearRect(0, 0, cssWidth, cssHeight);
  return context;
}

function opacity(value: number): number { return Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0; }
function visible(rect: CoordinateRect, width: number, height: number): boolean {
  // Keep a small margin so a boundary centered just outside the viewport is drawn.
  return !!intersectRects(rect, { x: -4, y: -4, width: width + 8, height: height + 8 });
}
function outline(context: CanvasRenderingContext2D, rect: CoordinateRect, color: string, dashed = false): void {
  context.strokeStyle = color;
  context.lineWidth = COORDINATE_BOUNDARY_WIDTH;
  context.setLineDash(dashed ? [6, 4] : []);
  context.strokeRect(rect.x, rect.y, rect.width, rect.height);
}

/**
 * Reuses three viewport-sized scratch buffers. Coverage and selected masks are
 * each filled as ONE union path. Opacity is applied once per disjoint region,
 * never once per patch, so overlapping rows cannot compound transparency.
 */
export function createCoordinateOverlayRenderer(makeCanvas: CanvasFactory = () => document.createElement('canvas')) {
  const coverage = layer(makeCanvas()), selected = layer(makeCanvas()), region = layer(makeCanvas());
  const buffers = [coverage, selected, region];
  let checker: CanvasPattern | null = null;
  const render = (canvas: HTMLCanvasElement, options: CoordinateOverlayOptions): void => {
    const { layout, projection, cssWidth, cssHeight, dpr } = options;
    const context = prepareCoordinateCanvas(canvas, cssWidth, cssHeight, dpr);
    if (cssWidth <= 0 || cssHeight <= 0 || layout.width <= 0 || layout.height <= 0 || projection.scaleX <= 0 || projection.scaleY <= 0) return;
    for (const buffer of buffers) prepareCoordinateCanvas(buffer.canvas, cssWidth, cssHeight, dpr);
    const slide = projectRect({ x: 0, y: 0, width: layout.width, height: layout.height }, projection);
    // The outermost pixels may contain tile or thumbnail image data even when
    // the projected edge only partially covers them. Mask those pixels without
    // moving the WSI or the actual Patch outlines.
    const scaleX = canvas.width / cssWidth, scaleY = canvas.height / cssHeight;
    const left = Math.floor(slide.x * scaleX) / scaleX, top = Math.floor(slide.y * scaleY) / scaleY;
    const right = Math.ceil((slide.x + slide.width) * scaleX) / scaleX;
    const bottom = Math.ceil((slide.y + slide.height) * scaleY) / scaleY;
    const entries = layout.entries.flatMap(entry => {
      const clipped = entry.clipped;
      if (!clipped) return [];
      const rect = projectRect(clipped, projection);
      return visible(rect, cssWidth, cssHeight) ? [{ entry, clipped, rect }] : [];
    });
    for (const [buffer, selectedOnly] of [[coverage, false], [selected, true]] as const) {
      const mask = buffer.context;
      mask.fillStyle = '#ffffff';
      mask.beginPath();
      for (const { entry, clipped, rect } of entries) {
        if (selectedOnly && !options.selected.has(entry.row.patch_id)) continue;
        // Coverage touching the WSI perimeter must own the same pixels there.
        const x = clipped.x === 0 ? left : rect.x;
        const y = clipped.y === 0 ? top : rect.y;
        const r = clipped.x + clipped.width === layout.width ? right : rect.x + rect.width;
        const b = clipped.y + clipped.height === layout.height ? bottom : rect.y + rect.height;
        mask.rect(x, y, r - x, b - y);
      }
      mask.fill();
    }
    const copy = (destination: CanvasRenderingContext2D, source: HTMLCanvasElement) => {
      // All layers have the same backing size. Do not filter/re-scale their alpha.
      destination.save();
      destination.resetTransform();
      destination.drawImage(source, 0, 0);
      destination.restore();
    };
    const paintRegion = (alpha: number, checkerboard = false) => {
      if (alpha <= 0) return;
      const mask = region.context;
      mask.globalCompositeOperation = 'source-in';
      mask.fillStyle = colors.mask;
      if (checkerboard) {
        if (!checker) {
          const tile = makeCanvas(); tile.width = 16; tile.height = 16;
          const tileContext = layer(tile).context;
          tileContext.fillStyle = colors.mask; tileContext.fillRect(0, 0, 16, 16);
          tileContext.fillStyle = colors.checker; tileContext.fillRect(0, 0, 8, 8); tileContext.fillRect(8, 8, 8, 8);
          checker = mask.createPattern(tile, 'repeat');
        }
        mask.fillStyle = checker ?? colors.mask;
      }
      mask.fillRect(0, 0, cssWidth, cssHeight);
      context.globalAlpha = alpha;
      copy(context, region.canvas);
      context.globalAlpha = 1;
    };
    // Background = WSI minus the union of ALL rows, including hidden rows.
    region.context.fillStyle = '#ffffff';
    region.context.fillRect(left, top, right - left, bottom - top);
    region.context.globalCompositeOperation = 'destination-out';
    copy(region.context, coverage.canvas);
    paintRegion(options.backgroundMode === 'alpha' ? 1 - opacity(options.backgroundAlpha) : 1, options.backgroundMode === 'checker');

    // Unselected = coverage minus selected union. Selected has no dark mask.
    prepareCoordinateCanvas(region.canvas, cssWidth, cssHeight, dpr);
    copy(region.context, coverage.canvas);
    region.context.globalCompositeOperation = 'destination-out';
    copy(region.context, selected.canvas);
    paintRegion(options.unselectedMode === 'full' ? 0 : options.unselectedMode === 'hidden' ? 1 : 1 - opacity(options.unselectedAlpha));

    // Draw screen-space boundaries last: always exactly 2 CSS px, at any zoom/DPR.
    context.save();
    context.beginPath(); context.rect(slide.x, slide.y, slide.width, slide.height); context.clip();
    for (const selectedPass of [false, true]) {
      for (const { entry, rect } of entries) {
        const isSelected = options.selected.has(entry.row.patch_id);
        if (isSelected !== selectedPass || (!isSelected && options.unselectedMode === 'hidden' && !entry.warning)) continue;
        outline(context, rect, isSelected ? colors.selected : colors.boundary);
      }
    }
    context.restore();
    // Keep the ORIGINAL anomalous bound visible; only its clipped intersection
    // contributes to coverage. Completely off-slide rows remain keyboard reachable.
    for (const entry of layout.entries) {
      if (!entry.warning || !entry.rect) continue;
      const rect = projectRect(entry.rect, projection);
      if (visible(rect, cssWidth, cssHeight)) outline(context, rect, colors.warning, true);
    }
    if (options.preview) {
      const preview = options.preview, rect = projectRect(preview.rect, projection);
      context.fillStyle = preview.invalid ? 'rgba(240,179,78,0.15)' : 'rgba(35,135,209,0.12)';
      context.fillRect(rect.x, rect.y, rect.width, rect.height);
      outline(context, rect, preview.invalid ? colors.warning : colors.focus, true);
      const label = `${preview.invalid ? '越界，不能新增' : preview.kind === 'add' ? '新增左上角' : preview.kind === 'roi' ? 'ROI' : '框选'} · (${Math.round(preview.rect.x)}, ${Math.round(preview.rect.y)}) · ${Math.round(preview.rect.width)} × ${Math.round(preview.rect.height)}`;
      context.font = '12px Arial'; context.textBaseline = 'top';
      const x = Math.max(4, Math.min(cssWidth - 16, rect.x + 4)), y = Math.max(4, Math.min(cssHeight - 22, rect.y + 4));
      context.fillStyle = colors.mask; context.fillRect(x - 3, y - 3, Math.min(cssWidth - x, context.measureText(label).width + 6), 20);
      context.fillStyle = '#ffffff'; context.fillText(label, x, y, Math.max(1, cssWidth - x - 4));
    }
    // Adjacent windows share edges. Draw the focused outline above every
    // neighboring stroke so later source rows cannot cover its right or bottom.
    const focus = options.focus ? layout.byId.get(options.focus) : undefined;
    if (focus?.rect) {
      const rect = projectRect(focus.rect, projection);
      if (visible(rect, cssWidth, cssHeight)) {
        outline(context, rect, focus.warning ? colors.warning : colors.selected);
        outline(context, rect, colors.focus, true);
      }
    }
    context.setLineDash([]);
  };
  const dispose = () => {
    for (const { canvas } of buffers) canvas.width = canvas.height = 0;
    checker = null;
  };
  return { render, dispose };
}

/** OSD supplies the navigator imagery and viewport box; this draws selected markers. */
export function drawCoordinateNavigator(canvas: HTMLCanvasElement, layout: CoordinateLayout, selected: ReadonlySet<string>, projection: CoordinateProjection, cssWidth: number, cssHeight: number, dpr: number): void {
  const context = prepareCoordinateCanvas(canvas, cssWidth, cssHeight, dpr);
  for (const entry of layout.entries) {
    if (!selected.has(entry.row.patch_id) || !entry.clipped) continue;
    const projected = projectRect(entry.clipped, projection);
    const rect = { ...projected, width: Math.max(3, projected.width), height: Math.max(3, projected.height) };
    context.fillStyle = 'rgba(35,135,209,0.25)'; context.fillRect(rect.x, rect.y, rect.width, rect.height);
    outline(context, rect, entry.warning ? colors.warning : colors.selected, !!entry.warning);
  }
  context.setLineDash([]);
}
