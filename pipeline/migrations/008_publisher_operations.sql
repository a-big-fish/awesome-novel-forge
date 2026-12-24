CREATE TABLE IF NOT EXISTS publisher_operations (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id),
    profile_id TEXT REFERENCES release_profiles(id),
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    request_identifier TEXT,
    request_json TEXT NOT NULL,
    job_id TEXT,
    state TEXT NOT NULL,
    result_json TEXT,
    prepared_job TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
