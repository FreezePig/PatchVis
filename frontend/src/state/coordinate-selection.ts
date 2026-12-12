import type { CoordinateRow } from '../api/coordinates';

export interface CoordinateFilter { search: string; key: string; value: string }
export const emptyCoordinateFilter: CoordinateFilter = { search: '', key: '', value: '' };
export function rowFields(row: CoordinateRow): Record<string, unknown> {
  return { external_patch_id: row.patch_id, patch_id: row.patch_id, coords: [row.x, row.y], x: row.x, y: row.y,
    source_row: row.source_row, grid_indices: row.grid_indices, tissue_fraction: row.tissue_fraction,
    ...row.parent_rows, warning: row.warning };
}
export function matchingRows(rows: CoordinateRow[], filter: CoordinateFilter): CoordinateRow[] {
  const query = filter.search.trim().toLocaleLowerCase();
  return rows.filter(row => {
    const fields = rowFields(row);
    if (query && !JSON.stringify(fields).toLocaleLowerCase().includes(query)) return false;
    if (!filter.key.trim()) return true;
    const value = fields[filter.key.trim()];
    return value !== undefined && (typeof value === 'object' ? JSON.stringify(value) : String(value)) === filter.value;
  });
}
export function pickCoordinate(rows: CoordinateRow[], selected: Set<string>, anchor: string | null, id: string,
  modifiers: { toggle: boolean; range: boolean }): Set<string> {
  if (modifiers.range && anchor !== null) {
    const from = rows.findIndex(row => row.patch_id === anchor), to = rows.findIndex(row => row.patch_id === id);
    if (from >= 0 && to >= 0) {
      const next = modifiers.toggle ? new Set(selected) : new Set<string>();
      rows.slice(Math.min(from, to), Math.max(from, to) + 1).forEach(row => next.add(row.patch_id));
      return next;
    }
  }
  if (modifiers.toggle) {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  }
  return new Set([id]);
}
export function reconcileSelection(rows: CoordinateRow[], selected: Set<string>, focus: string | null,
  previousRows: CoordinateRow[] = []): { selected: Set<string>; focus: string | null } {
  const active = new Set(rows.map(row => row.patch_id));
  const next = new Set([...selected].filter(id => active.has(id)));
  if (focus && active.has(focus) && next.has(focus)) return { selected: next, focus };
  if (next.size) return { selected: next, focus: rows.find(row => next.has(row.patch_id))!.patch_id };
  // Following deletion, advance in source order; refresh with a deliberate empty selection stays empty.
  if (!selected.size && !focus) return { selected: next, focus: null };
  const previousIndex = previousRows.findIndex(row => row.patch_id === focus);
  const successor = previousRows.slice(previousIndex + 1).find(row => active.has(row.patch_id));
  const row = successor ?? rows[Math.min(Math.max(previousIndex, 0), rows.length - 1)];
  return row ? { selected: new Set([row.patch_id]), focus: row.patch_id } : { selected: next, focus: null };
}
