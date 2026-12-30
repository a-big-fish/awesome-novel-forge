CREATE TABLE IF NOT EXISTS document_versions (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    path TEXT NOT NULL,
    version INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('initial', 'manual', 'run', 'restore')),
    source_run_id TEXT,
    note TEXT NOT NULL DEFAULT '',
    restored_from_id TEXT,
    UNIQUE(book_id, path, version)
);
CREATE INDEX IF NOT EXISTS idx_document_versions_book_path
    ON document_versions(book_id, path, version DESC);

ALTER TABLE writing_runs ADD COLUMN document_bundle_digest TEXT;
ALTER TABLE writing_runs ADD COLUMN output_document_bundle_digest TEXT;
ALTER TABLE writing_runs ADD COLUMN superseded_by_run_id TEXT;
