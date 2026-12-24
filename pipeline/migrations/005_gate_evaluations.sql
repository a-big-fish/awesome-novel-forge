CREATE TABLE IF NOT EXISTS gate_evaluations (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES writing_runs(id),
    artifact_version_id TEXT REFERENCES artifact_versions(id),
    gate_version TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('pass', 'block')),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gate_evaluations_run ON gate_evaluations(run_id, created_at);
