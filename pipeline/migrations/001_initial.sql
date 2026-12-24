CREATE TABLE IF NOT EXISTS books (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    directory TEXT NOT NULL UNIQUE,
    platform_target TEXT NOT NULL DEFAULT 'fanqie-long',
    platform_mode TEXT NOT NULL DEFAULT 'complete' CHECK (platform_mode IN ('complete', 'serial')),
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    version INTEGER NOT NULL CHECK (version >= 1),
    status TEXT NOT NULL CHECK (status IN ('draft', 'confirmed', 'superseded')),
    parent_id TEXT REFERENCES proposals(id),
    market_intel_ref_json TEXT NOT NULL DEFAULT 'null',
    payload_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    UNIQUE (book_id, version)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT,
    kind TEXT NOT NULL,
    aggregate_type TEXT,
    aggregate_id TEXT,
    actor TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_book_id ON events(book_id, id);

CREATE TABLE IF NOT EXISTS commands (
    request_id TEXT PRIMARY KEY,
    command_type TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifact_versions (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    kind TEXT NOT NULL,
    version_digest TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (book_id, kind, version_digest)
);

CREATE TABLE IF NOT EXISTS gate_results (
    id TEXT PRIMARY KEY,
    artifact_version_id TEXT NOT NULL REFERENCES artifact_versions(id),
    gate_version TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('pass', 'block')),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS continue_authorizations (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    granted_by TEXT NOT NULL,
    delegate TEXT NOT NULL,
    start_chapter INTEGER NOT NULL CHECK (start_chapter >= 1),
    max_batch_chapters INTEGER NOT NULL CHECK (max_batch_chapters BETWEEN 1 AND 3),
    max_total_chapters INTEGER NOT NULL CHECK (max_total_chapters >= 1),
    conditions_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT,
    revoked_by TEXT,
    revoke_reason TEXT
);

CREATE TABLE IF NOT EXISTS review_decisions (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    authorization_id TEXT REFERENCES continue_authorizations(id),
    book_id TEXT NOT NULL REFERENCES books(id),
    artifact_version_id TEXT REFERENCES artifact_versions(id),
    batch_chapters_json TEXT NOT NULL,
    next_chapters_json TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approved_continue', 'approved_stop', 'changes_requested')),
    authority TEXT NOT NULL CHECK (authority IN ('manual', 'delegated')),
    decided_by TEXT NOT NULL,
    reason TEXT,
    gate_passed INTEGER NOT NULL CHECK (gate_passed IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_review_auth ON review_decisions(authorization_id, created_at);
