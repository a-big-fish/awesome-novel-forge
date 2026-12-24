CREATE TABLE IF NOT EXISTS workspace_snapshots (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    reason TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    snapshot_dir TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workspace_snapshots_book ON workspace_snapshots(book_id, created_at);
