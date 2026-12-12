import { describe, expect, it } from 'vitest';
import type { CoordinateRow } from '../api/coordinates';
import { emptyCoordinateFilter, matchingRows, pickCoordinate, reconcileSelection } from './coordinate-selection';

const rows: CoordinateRow[] = [
  { patch_id: '2', x: 0, y: 0, source_row: 0, grid_indices: [0, 0], tissue_fraction: .2, parent_rows: { parent_mpp_1p000: 5 }, warning: null },
  { patch_id: '10', x: 448, y: 0, source_row: 1, grid_indices: [1, 0], tissue_fraction: .7, parent_rows: { parent_mpp_1p000: -1 }, warning: null },
  { patch_id: '9007199254740997', x: 896, y: 0, source_row: 2, grid_indices: [2, 0], tissue_fraction: .9, parent_rows: { parent_mpp_1p000: 2 }, warning: 'outside slide' },
];
describe('one coordinate selection for filters and manual editing', () => {
  it('filters all rows in source order without losing int64 identity', () => {
    const hits = matchingRows(rows, { search: '9007199254740997', key: '', value: '' });
    expect(hits.map(row => row.patch_id)).toEqual(['9007199254740997']);
    expect(matchingRows(rows, { search: 'OUTSIDE SLIDE', key: '', value: '' })).toEqual([rows[2]]);
    expect(matchingRows(rows, { search: '', key: Object.keys(rows[1].parent_rows)[0], value: '-1' })).toEqual([rows[1]]);
    expect(matchingRows(rows, emptyCoordinateFilter)).toEqual(rows);
  });
  it('uses source order for Shift range, never lexicographic ID ordering', () => {
    expect([...pickCoordinate(rows, new Set(['2']), '2', rows[2].patch_id, { range: true, toggle: false })]).toEqual(['2', '10', '9007199254740997']);
    expect([...pickCoordinate(rows, new Set(['2', '10']), '10', '10', { range: false, toggle: true })]).toEqual(['2']);
  });
  it('moves deletion focus to the surviving next source row', () => {
    const next = reconcileSelection([rows[0], rows[2]], new Set(['10']), '10', rows);
    expect(next.focus).toBe('9007199254740997');
    expect([...next.selected]).toEqual(['9007199254740997']);
  });
  it('keeps deliberate zero-hit selection empty on refresh and handles final deletion', () => {
    expect(reconcileSelection(rows, new Set(), null, rows)).toEqual({ selected: new Set(), focus: null });
    expect(reconcileSelection([], new Set(['10']), '10', rows)).toEqual({ selected: new Set(), focus: null });
  });
});
