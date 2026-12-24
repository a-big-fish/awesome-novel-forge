CREATE TABLE IF NOT EXISTS release_profiles (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'confirmed', 'superseded', 'invalidated')),
    file_path TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    fields_json TEXT NOT NULL,
    cover_prompt TEXT NOT NULL,
    cover_strategy TEXT NOT NULL DEFAULT 'platform_auto_cover',
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    confirmed_by TEXT,
    request_id TEXT NOT NULL UNIQUE,
    UNIQUE(book_id, version)
);
