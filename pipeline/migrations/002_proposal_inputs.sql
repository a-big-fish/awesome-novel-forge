ALTER TABLE proposals ADD COLUMN request_id TEXT;
ALTER TABLE proposals ADD COLUMN input_json TEXT NOT NULL DEFAULT '{}';
CREATE UNIQUE INDEX IF NOT EXISTS ux_proposals_request ON proposals(request_id)
    WHERE request_id IS NOT NULL;
