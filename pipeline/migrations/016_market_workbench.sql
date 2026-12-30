CREATE TABLE IF NOT EXISTS market_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK(kind IN ('market', 'platform')),
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'cancelling', 'cancelled', 'done', 'failed')),
    phase TEXT NOT NULL DEFAULT 'queued',
    activity TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT 'original-market',
    collector_mode TEXT NOT NULL DEFAULT 'http',
    rank_workers INTEGER NOT NULL DEFAULT 2,
    analysis_depth TEXT NOT NULL DEFAULT 'fast',
    requested_date TEXT,
    report_path TEXT,
    log_path TEXT,
    stderr_path TEXT,
    full_log_dir TEXT,
    session_id TEXT,
    tokens INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    events_json TEXT NOT NULL DEFAULT '[]',
    board_progress_json TEXT NOT NULL DEFAULT '{}',
    request_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_jobs_kind ON market_jobs(kind, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_market_jobs_status ON market_jobs(status);
CREATE INDEX IF NOT EXISTS idx_market_jobs_created_at ON market_jobs(created_at DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
