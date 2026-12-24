ALTER TABLE writing_runs ADD COLUMN artifact_version_id TEXT REFERENCES artifact_versions(id);
