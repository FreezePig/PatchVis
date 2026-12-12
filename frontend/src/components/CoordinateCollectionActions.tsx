export function CoordinateCollectionActions({ name, busy, canDelete, onOpen, onSave, onDelete }: {
  name: string;
  busy: boolean;
  canDelete: boolean;
  onOpen: () => void;
  onSave: () => void;
  onDelete: () => void;
}) {
  const deleteLabel = canDelete ? '删除集合' : '删除集合需更新后端';

  return <div className="coordinate-collection-actions" role="group" aria-label={`管理坐标集合 ${name}`}>
    <button type="button" disabled={busy} title="打开集合" aria-label="打开集合" onClick={onOpen}>
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M3 18V6a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v2" />
        <path d="m3 18 3-7a1.5 1.5 0 0 1 1.4-1H21a1 1 0 0 1 .94 1.35L19.5 18a2 2 0 0 1-1.9 1.3H4a1 1 0 0 1-1-1.3Z" />
      </svg>
    </button>
    <button type="button" disabled={busy} title="保存 H5" aria-label="保存 H5" onClick={onSave}>
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M12 3v11m-4-4 4 4 4-4M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />
      </svg>
    </button>
    <button type="button" disabled={busy || !canDelete} className="coordinate-collection-delete"
      title={deleteLabel} aria-label={deleteLabel} onClick={onDelete}>
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13m-8 4v5m4-5v5" />
      </svg>
    </button>
  </div>;
}
