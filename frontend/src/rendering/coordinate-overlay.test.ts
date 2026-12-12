import { describe, expect, it } from 'vitest';
import type { CoordinateRow } from '../api/coordinates';
import {
  addWindowAt, clippedRoundedRoi, coordinatesInBox, createCoordinateLayout,
  createCoordinateOverlayRenderer, drawCoordinateNavigator, pickCoordinate,
  type CoordinateOverlayOptions,
} from './coordinate-overlay';

function row(patch_id: string, x: number, y: number, source_row: number | null = 0, warning: string | null = null): CoordinateRow {
  return { patch_id, x, y, source_row, warning, grid_indices: [0, 0], tissue_fraction: 0.5, parent_rows: {} };
}

/** Small alpha-only raster surface, so tests inspect composed pixels rather than
 * reproducing the production region calculations or needing a native canvas. */
class RasterCanvas {
  private _width = 1;
  private _height = 1;
  pixels = new Float64Array(1);
  context = new RasterContext(this);
  get width() { return this._width; }
  set width(value: number) { this._width = value; this.pixels = new Float64Array(value * this._height); }
  get height() { return this._height; }
  set height(value: number) { this._height = value; this.pixels = new Float64Array(value * this._width); }
  getContext() { return this.context; }
  alpha(x: number, y: number) { return this.pixels[y * this.width + x]; }
  asCanvas() { return this as unknown as HTMLCanvasElement; }
}
class RasterContext {
  globalAlpha = 1;
  globalCompositeOperation = 'source-over';
  fillStyle: unknown;
  strokeStyle: unknown;
  lineWidth = 1;
  font = '';
  textBaseline = '';
  scaleX = 1;
  scaleY = 1;
  transforms: [number, number][] = [];
  dash: number[] = [];
  path: number[][] = [];
  strokes: { width: number; dash: number[]; rect: number[] }[] = [];
  constructor(readonly canvas: RasterCanvas) {}
  setTransform(scaleX: number, _b: number, _c: number, scaleY: number) { this.scaleX = scaleX; this.scaleY = scaleY; }
  resetTransform() { this.scaleX = this.scaleY = 1; }
  setLineDash(dash: number[]) { this.dash = dash; }
  save() { this.transforms.push([this.scaleX, this.scaleY]); }
  restore() { [this.scaleX, this.scaleY] = this.transforms.pop()!; }
  clip() {}
  beginPath() { this.path = []; }
  rect(...rect: number[]) { this.path.push(rect); }
  strokeRect(...rect: number[]) { this.strokes.push({ width: this.lineWidth, dash: this.dash, rect }); }
  fillText() {}
  measureText(text: string) { return { width: text.length * 6 }; }
  createPattern() { return {}; }
  clearRect() { this.canvas.pixels.fill(0); }
  private inside(rect: number[], x: number, y: number) { return x >= rect[0] && y >= rect[1] && x < rect[0] + rect[2] && y < rect[1] + rect[3]; }
  private paint(sample: (x: number, y: number) => number) {
    for (let y = 0; y < this.canvas.height; y++) for (let x = 0; x < this.canvas.width; x++) {
      const index = y * this.canvas.width + x, destination = this.canvas.pixels[index];
      const source = sample((x + 0.5) / this.scaleX, (y + 0.5) / this.scaleY) * this.globalAlpha;
      this.canvas.pixels[index] = this.globalCompositeOperation === 'destination-out' ? destination * (1 - source)
        : this.globalCompositeOperation === 'source-in' ? source * destination : source + destination * (1 - source);
    }
  }
  fill() { this.paint((x, y) => Number(this.path.some(rect => this.inside(rect, x, y)))); }
  fillRect(...rect: number[]) { this.paint((x, y) => Number(this.inside(rect, x, y))); }
  drawImage(source: RasterCanvas, _x: number, _y: number, width = source.width, height = source.height) {
    this.paint((x, y) => {
      const sx = Math.floor(x / width * source.width), sy = Math.floor(y / height * source.height);
      return sx < source.width && sy < source.height ? source.alpha(sx, sy) : 0;
    });
  }
}
const makeCanvas = () => new RasterCanvas().asCanvas();
function options(rows: CoordinateRow[], overrides: Partial<CoordinateOverlayOptions> = {}): CoordinateOverlayOptions {
  return {
    layout: createCoordinateLayout(rows, 8, 24, 16), selected: new Set(), focus: null,
    projection: { x: 0, y: 0, scaleX: 1, scaleY: 1 }, cssWidth: 24, cssHeight: 16, dpr: 1,
    unselectedMode: 'alpha', unselectedAlpha: 0.4, backgroundMode: 'alpha', backgroundAlpha: 0.3,
    ...overrides,
  };
}

describe('coverage compositing', () => {
  it('masks actual imagery once per region, with selected overlap taking priority', () => {
    const canvas = new RasterCanvas(), render = createCoordinateOverlayRenderer(makeCanvas).render;
    const rows = [row('a', 0, 0), row('b', 4, 0), row('selected', 8, 0)];
    render(canvas.asCanvas(), options(rows, { selected: new Set(['selected']) }));
    expect(canvas.alpha(2, 3)).toBeCloseTo(0.6); // unselected imagery is 40% visible
    expect(canvas.alpha(6, 3)).toBeCloseTo(0.6); // overlapping unselected windows stay 40%
    expect(canvas.alpha(10, 3)).toBe(0); // selected wins over overlapping unselected
    expect(canvas.alpha(14, 3)).toBe(0);
    expect(canvas.alpha(20, 3)).toBeCloseTo(0.7); // non-H5 background
  });
  it('retains all-row coverage after clearing selection and uses opaque hidden/checker masks', () => {
    const canvas = new RasterCanvas(), render = createCoordinateOverlayRenderer(makeCanvas).render;
    const rows = [row('a', 0, 0), row('b', 4, 0)];
    render(canvas.asCanvas(), options(rows, { selected: new Set(['a']), unselectedMode: 'hidden', backgroundMode: 'checker' }));
    expect(canvas.alpha(6, 3)).toBe(0);
    expect(canvas.alpha(10, 3)).toBe(1);
    expect(canvas.alpha(20, 3)).toBe(1);
    render(canvas.asCanvas(), options(rows, { selected: new Set(), unselectedMode: 'full', backgroundMode: 'hidden' }));
    expect(canvas.alpha(6, 3)).toBe(0);
    expect(canvas.alpha(10, 3)).toBe(0);
    expect(canvas.alpha(20, 3)).toBe(1);
  });
  it('allows a complete slide with no coordinates and alpha=1', () => {
    const canvas = new RasterCanvas();
    createCoordinateOverlayRenderer(makeCanvas).render(canvas.asCanvas(), options([], { backgroundAlpha: 1 }));
    expect([...canvas.pixels].every(value => value === 0)).toBe(true);
  });
  it('covers the outermost right and bottom image pixels without darkening selected edge patches', () => {
    const canvas = new RasterCanvas(), { render } = createCoordinateOverlayRenderer(makeCanvas);
    const frame = { cssWidth: 25, cssHeight: 19, dpr: 1.5, projection: { x: 1.1, y: 1.25, scaleX: 1, scaleY: 1 } };
    const layout = createCoordinateLayout([row('corner', 12, 4)], 8, 20, 12);
    render(canvas.asCanvas(), options([], { ...frame, layout, unselectedMode: 'hidden' }));
    expect([canvas.width, canvas.height]).toEqual([38, 29]);
    expect(canvas.alpha(32, 5)).toBeCloseTo(0.7); // right edge, non-H5 background
    expect(canvas.alpha(9, 20)).toBeCloseTo(0.7); // bottom edge, non-H5 background
    expect(canvas.alpha(32, 20)).toBe(1); // unselected Patch at the WSI corner
    expect(canvas.alpha(33, 5)).toBe(0); // don't paint a strip beyond the image
    expect(canvas.alpha(9, 21)).toBe(0);

    render(canvas.asCanvas(), options([], { ...frame, layout, selected: new Set(['corner']) }));
    expect(canvas.alpha(32, 20)).toBe(0);
  });
  it('paints all backing pixels when the slide extends across the viewport at fractional DPR', () => {
    const canvas = new RasterCanvas();
    createCoordinateOverlayRenderer(makeCanvas).render(canvas.asCanvas(), options([], {
      cssWidth: 25, cssHeight: 19, dpr: 1.5,
      projection: { x: -2, y: -2, scaleX: 2, scaleY: 2 }, backgroundMode: 'hidden',
    }));
    expect(canvas.alpha(canvas.width - 1, canvas.height - 1)).toBe(1);
  });
  it('uses exactly 2 CSS px boundaries at high zoom and DPR and draws original anomaly bounds', () => {
    const canvas = new RasterCanvas(), layout = createCoordinateLayout([row('edge', -2, 0, 0, 'outside')], 8, 24, 16);
    createCoordinateOverlayRenderer(makeCanvas).render(canvas.asCanvas(), options([], {
      layout, selected: new Set(['edge']), dpr: 2, projection: { x: 4, y: 0, scaleX: 2, scaleY: 2 },
    }));
    expect(canvas.width).toBe(48);
    expect(canvas.height).toBe(32);
    expect(canvas.context.scaleX).toBe(2);
    expect(canvas.context.scaleY).toBe(2);
    expect(canvas.context.strokes.every(stroke => stroke.width === 2)).toBe(true);
    expect(canvas.context.strokes).toContainEqual({ width: 2, dash: [], rect: [4, 0, 12, 16] });
    expect(canvas.context.strokes).toContainEqual({ width: 2, dash: [6, 4], rect: [0, 0, 16, 16] });
  });
  it('draws the focused rectangle last above the right and bottom neighbors', () => {
    const canvas = new RasterCanvas();
    const rows = [row('focus', 0, 0, 0), row('right', 8, 0, 1), row('bottom', 0, 8, 2)];
    createCoordinateOverlayRenderer(makeCanvas).render(canvas.asCanvas(), options(rows, {
      focus: 'focus', selected: new Set(['focus', 'right', 'bottom']),
    }));
    expect(canvas.context.strokes.at(-1)).toEqual({ width: 2, dash: [6, 4], rect: [0, 0, 8, 8] });
  });
  it('updates navigator selected markers after deletion and additions', () => {
    const canvas = new RasterCanvas(), projection = { x: 0, y: 0, scaleX: 0.2, scaleY: 0.2 };
    drawCoordinateNavigator(canvas.asCanvas(), createCoordinateLayout([row('old', 0, 0)], 8, 24, 16), new Set(['old']), projection, 24, 16, 2);
    expect(canvas.context.strokes).toHaveLength(1);
    canvas.context.strokes = [];
    drawCoordinateNavigator(canvas.asCanvas(), createCoordinateLayout([row('new', 8, 0)], 8, 24, 16), new Set(['old']), projection, 24, 16, 2);
    expect(canvas.context.strokes).toHaveLength(0);
    expect([...canvas.pixels].every(value => value === 0)).toBe(true);
    drawCoordinateNavigator(canvas.asCanvas(), createCoordinateLayout([row('new', 8, 0)], 8, 24, 16), new Set(['new']), projection, 24, 16, 2);
    expect(canvas.context.strokes).toHaveLength(1);
  });
});

describe('coordinate interactions', () => {
  it('orders navigation by stable source rows, leaving added rows last', () => {
    const layout = createCoordinateLayout([row('added', 0, 0, null), row('sparse-id-900', 0, 0, 4), row('source-first', 0, 0, 1), row('added-2', 0, 0, null)], 8, 24, 16);
    expect(layout.entries.map(entry => entry.row.patch_id)).toEqual(['source-first', 'sparse-id-900', 'added', 'added-2']);
  });
  it('clips coverage but keeps anomalous original geometry available for picking and box selection', () => {
    const layout = createCoordinateLayout([row('edge', -4, 2), row('off-slide', 30, 2)], 8, 24, 16);
    expect(layout.entries[0].rect).toEqual({ x: -4, y: 2, width: 8, height: 8 });
    expect(layout.entries[0].clipped).toEqual({ x: 0, y: 2, width: 4, height: 8 });
    expect(layout.entries[1].clipped).toBeNull();
    expect(pickCoordinate(layout, { x: -2, y: 3 }, new Set())?.row.patch_id).toBe('edge');
    expect(coordinatesInBox(layout, { x: 29, y: 0, width: 2, height: 4 })).toEqual(['off-slide']);
    expect(coordinatesInBox(layout, { x: 4, y: 2, width: 1, height: 8 })).toEqual([]); // touching is not intersection
  });
  it('prioritizes selected overlaps and ignores unusable coordinate geometry', () => {
    const layout = createCoordinateLayout([row('a', 0, 0), row('b', 2, 0), row('invalid', NaN, 0)], 8, 24, 16);
    expect(pickCoordinate(layout, { x: 4, y: 3 }, new Set(['a']))?.row.patch_id).toBe('a');
    expect(pickCoordinate(layout, { x: 4, y: 3 }, new Set())?.row.patch_id).toBe('b');
    expect(layout.entries[2].rect).toBeNull();
    expect(layout.entries[2].warning).toBeTruthy();
  });
  it('rounds and clips level-0 ROI edges and rejects empty and invalid ROIs', () => {
    expect(clippedRoundedRoi({ x: -3.2, y: 1.6, width: 14, height: 30 }, 24, 16)).toEqual({ x: 0, y: 2, width: 11, height: 14 });
    expect(clippedRoundedRoi({ x: 30, y: 0, width: 2, height: 2 }, 24, 16)).toBeNull();
    expect(clippedRoundedRoi({ x: 1, y: 1, width: 0.1, height: 0.1 }, 24, 16)).toBeNull();
    expect(clippedRoundedRoi({ x: NaN, y: 0, width: 2, height: 2 }, 24, 16)).toBeNull();
  });
  it('anchors an add preview at its rounded left-top without shifting an out-of-bounds window', () => {
    expect(addWindowAt({ x: 7.6, y: 2.2 }, 8, 24, 16)).toEqual({ rect: { x: 8, y: 2, width: 8, height: 8 }, valid: true });
    expect(addWindowAt({ x: 23, y: 3 }, 8, 24, 16)).toEqual({ rect: { x: 23, y: 3, width: 8, height: 8 }, valid: false });
    expect(addWindowAt({ x: -2, y: 3 }, 8, 24, 16).valid).toBe(false);
  });
});
