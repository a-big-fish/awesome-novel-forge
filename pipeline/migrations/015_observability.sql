CREATE TABLE IF NOT EXISTS performance_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    duration_ms REAL NOT NULL,
    book_id TEXT,
    run_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_performance_checkpoints_name
    ON performance_checkpoints(name, created_at DESC);
