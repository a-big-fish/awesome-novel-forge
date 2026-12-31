-- 仅在独立远程库初始化，不改变作者库的 user_version。
CREATE TABLE IF NOT EXISTS guest_owner (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), subject TEXT NOT NULL, access_subject TEXT
);
CREATE TABLE IF NOT EXISTS guest_members (
    member TEXT PRIMARY KEY, access_subject TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS guest_activity (
    actor TEXT NOT NULL, operation TEXT NOT NULL, resource TEXT, request_id TEXT UNIQUE, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS guest_jobs (
    id TEXT PRIMARY KEY, book_id TEXT NOT NULL REFERENCES books(id),
    operation TEXT NOT NULL, state TEXT NOT NULL, created TEXT NOT NULL,
    proposal_id TEXT, approval TEXT, binding TEXT, latency_ms INTEGER,
    input_version TEXT NOT NULL, usage INTEGER, model TEXT, output_digest TEXT, policy TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS guest_one_active ON guest_jobs(book_id)
    WHERE state IN ('waiting','checking','running','saving','cancelling','unknown');
CREATE TABLE IF NOT EXISTS guest_requests (
    id TEXT PRIMARY KEY, digest TEXT NOT NULL, response TEXT, status INTEGER
);
CREATE TABLE IF NOT EXISTS guest_opening (
    book_id TEXT PRIMARY KEY REFERENCES books(id), draft TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS guest_progress (
    job_id TEXT PRIMARY KEY REFERENCES guest_jobs(id), elapsed_ms INTEGER NOT NULL,
    first_event_ms INTEGER, tokens INTEGER, lines TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS guest_exports (
    book_id TEXT NOT NULL, digest TEXT NOT NULL, files INTEGER NOT NULL,
    bytes INTEGER NOT NULL, outcome TEXT NOT NULL, created TEXT NOT NULL
);
