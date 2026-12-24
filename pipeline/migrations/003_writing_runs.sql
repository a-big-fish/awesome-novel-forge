CREATE TABLE IF NOT EXISTS writing_runs (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    proposal_id TEXT NOT NULL REFERENCES proposals(id),
    mode TEXT NOT NULL CHECK (mode IN ('planning', 'drafting', 'revision')),
    target_chapters_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'running', 'awaiting_gate', 'awaiting_author', 'check_failed',
        'awaiting_review', 'approved', 'changes_requested', 'blocked', 'failed', 'interrupted', 'cancelled'
    )),
    parent_run_id TEXT REFERENCES writing_runs(id),
    authorization_id TEXT REFERENCES continue_authorizations(id),
    session_id TEXT,
    exit_state TEXT,
    tokens INTEGER NOT NULL DEFAULT 0,
    envelope_json TEXT,
    last_message_path TEXT,
    events_path TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_writing_runs_book ON writing_runs(book_id, created_at);
