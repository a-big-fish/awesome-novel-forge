CREATE TABLE IF NOT EXISTS book_locks (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    owner_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('write', 'global_review', 'supervisor')),
    acquired_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    released_at TEXT,
    release_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_book_locks_active
    ON book_locks(book_id) WHERE released_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_book_locks_book
    ON book_locks(book_id, acquired_at DESC);

CREATE TABLE IF NOT EXISTS global_review_runs (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted'
    )),
    instructions TEXT NOT NULL DEFAULT '',
    session_id TEXT,
    tokens INTEGER NOT NULL DEFAULT 0,
    result_json TEXT,
    error TEXT,
    events_path TEXT,
    last_message_path TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    first_event_seconds REAL,
    first_agent_message_seconds REAL
);
CREATE INDEX IF NOT EXISTS idx_global_review_runs_book
    ON global_review_runs(book_id, created_at DESC);

CREATE TABLE IF NOT EXISTS supervisor_sessions (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    status TEXT NOT NULL CHECK (status IN (
        'active', 'paused', 'cancelled', 'completed', 'failed'
    )),
    max_batches INTEGER NOT NULL,
    max_chapters INTEGER NOT NULL,
    batches_started INTEGER NOT NULL DEFAULT 0,
    chapters_started INTEGER NOT NULL DEFAULT 0,
    interval_seconds REAL NOT NULL DEFAULT 5,
    backoff_seconds REAL NOT NULL DEFAULT 30,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    next_run_at TEXT,
    last_error TEXT,
    last_run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    paused_at TEXT,
    cancelled_at TEXT,
    request_id TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_supervisor_sessions_book
    ON supervisor_sessions(book_id, created_at DESC);
