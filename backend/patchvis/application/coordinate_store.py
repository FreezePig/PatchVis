"""Two-table persistent current coordinate drafts; Undo stays in the manager."""
from __future__ import annotations

from patchvis.domain.errors import AppError
from patchvis.infrastructure.database import dumps, loads

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS coordinate_collections ("
    "workspace_id TEXT NOT NULL REFERENCES workspaces, collection_id TEXT NOT NULL, "
    "record TEXT NOT NULL, next_id TEXT NOT NULL, next_order INTEGER NOT NULL, "
    "PRIMARY KEY(workspace_id,collection_id))",
    "CREATE TABLE IF NOT EXISTS coordinate_rows (workspace_id TEXT NOT NULL, collection_id TEXT NOT NULL, "
    "patch_id TEXT NOT NULL, ordinal INTEGER NOT NULL, record TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0, "
    "PRIMARY KEY(workspace_id,collection_id,patch_id), "
    "FOREIGN KEY(workspace_id,collection_id) REFERENCES coordinate_collections(workspace_id,collection_id))",
    "CREATE INDEX IF NOT EXISTS coordinate_order ON coordinate_rows(workspace_id,collection_id,deleted,ordinal)",
)


class CoordinateStore:
    def __init__(self, db):
        self.db = db
        def create(connection):
            for sql in SCHEMA:
                connection.execute(sql)
        db.write(create)

    def records(self, wid):
        return self.db.read(lambda db: [loads(row[0]) for row in db.execute(
            "SELECT record FROM coordinate_collections WHERE workspace_id=? ORDER BY rowid", (wid,))])

    def record(self, wid, cid):
        result = self.db.read(lambda db: db.execute(
            "SELECT record FROM coordinate_collections WHERE workspace_id=? AND collection_id=?", (wid, cid)).fetchone())
        if result is None:
            raise AppError("coordinate_collection_unavailable", "Coordinate collection not found", 404)
        return loads(result[0])

    def create(self, wid, record, rows, next_id):
        cid = record["collection_id"]
        def save(db):
            db.execute("INSERT INTO coordinate_collections VALUES (?,?,?,?,?)",
                (wid, cid, dumps(record), str(next_id), len(rows)))
            db.executemany("INSERT INTO coordinate_rows VALUES (?,?,?,?,?,0)",
                ((wid, cid, row["patch_id"], i, dumps(row)) for i, row in enumerate(rows)))
        self.db.write(save)

    def discard(self, wid, cid):
        def save(db):
            db.execute("DELETE FROM coordinate_rows WHERE workspace_id=? AND collection_id=?", (wid, cid))
            db.execute("DELETE FROM coordinate_collections WHERE workspace_id=? AND collection_id=?", (wid, cid))
        self.db.write(save)

    def rows(self, wid, cid, offset=0, limit=None, *, require_collection=False):
        def read(db):
            if require_collection and db.execute(
                    "SELECT 1 FROM coordinate_collections WHERE workspace_id=? AND collection_id=?", (wid, cid)).fetchone() is None:
                raise AppError("coordinate_collection_unavailable", "Coordinate collection not found", 404)
            total = db.execute("SELECT count(*) FROM coordinate_rows WHERE workspace_id=? AND collection_id=? AND deleted=0",
                (wid, cid)).fetchone()[0]
            query = "SELECT record FROM coordinate_rows WHERE workspace_id=? AND collection_id=? AND deleted=0 ORDER BY ordinal"
            params = [wid, cid]
            if limit is not None:
                query += " LIMIT ? OFFSET ?"
                params.extend((limit, offset))
            return {"items": [loads(row[0]) for row in db.execute(query, params)], "total": total}
        return self.db.read(read)

    def row(self, wid, cid, pid):
        row = self.db.read(lambda db: db.execute(
            "SELECT record FROM coordinate_rows WHERE workspace_id=? AND collection_id=? AND patch_id=? AND deleted=0",
            (wid, cid, pid)).fetchone())
        if row is None:
            raise AppError("coordinate_row_unavailable", "Coordinate row not found", 404)
        return loads(row[0])

    def append(self, wid, cid, row, attrs):
        def save(db):
            current = db.execute("SELECT next_id,next_order,record FROM coordinate_collections WHERE workspace_id=? AND collection_id=?",
                (wid, cid)).fetchone()
            next_id = int(current["next_id"])
            if next_id > 2**63 - 1:
                raise AppError("patch_id_overflow", "No int64 patch ID remains; existing IDs are never reused", 422)
            added = {**row, "patch_id": str(next_id)}
            record = loads(current["record"])
            record["attrs"].update(attrs)
            db.execute("INSERT INTO coordinate_rows VALUES (?,?,?,?,?,0)",
                (wid, cid, added["patch_id"], current["next_order"], dumps(added)))
            db.execute("UPDATE coordinate_collections SET next_id=?,next_order=?,record=? WHERE workspace_id=? AND collection_id=?",
                (str(next_id + 1), current["next_order"] + 1, dumps(record), wid, cid))
            return added
        return self.db.write(save)

    def set_deleted(self, wid, cid, ids, deleted):
        self.db.write(lambda db: db.executemany(
            "UPDATE coordinate_rows SET deleted=? WHERE workspace_id=? AND collection_id=? AND patch_id=?",
            ((int(deleted), wid, cid, pid) for pid in ids)))
