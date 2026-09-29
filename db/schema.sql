-- 笔阵 M0 数据模型(见 ARCHITECTURE.md §5)
CREATE TABLE IF NOT EXISTS books(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  dir TEXT NOT NULL,
  target_words INTEGER DEFAULT 300000,
  status TEXT DEFAULT 'active',
  config_json TEXT DEFAULT '{}',
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS workflows(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER NOT NULL REFERENCES books(id),
  kind TEXT NOT NULL,                -- research | batch | volume_end
  state TEXT NOT NULL,               -- 见 engine.STATES
  loop_round INTEGER DEFAULT 0,
  volume INTEGER, batch INTEGER,
  config_json TEXT DEFAULT '{}',
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workflow_id INTEGER NOT NULL REFERENCES workflows(id),
  role TEXT NOT NULL,                -- author|reader-m|reader-f|reviewer|archivist|analyst|researcher
  spec TEXT,                         -- runner 指令(mock:... 或 codex 提示引用)
  session_id TEXT,                   -- codex 会话指针(M0 为 mock 会话号)
  status TEXT DEFAULT 'queued',      -- queued|running|done|failed|waiting
  exit_code INTEGER, tokens INTEGER DEFAULT 0, cost_yuan REAL DEFAULT 0,
  result_ref TEXT,
  started_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS task_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workflow_id INTEGER, task_id INTEGER,
  type TEXT, payload_json TEXT,
  ts TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS feedbacks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER, reader_role TEXT,
  score REAL, abandon_risk TEXT, payload_json TEXT
);
CREATE TABLE IF NOT EXISTS reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER, verdict TEXT,     -- pass | red_card
  red_cards_json TEXT, score REAL
);
CREATE TABLE IF NOT EXISTS approvals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workflow_id INTEGER, kind TEXT, payload_json TEXT,
  decision TEXT DEFAULT 'pending',   -- pending|approved|rejected
  note TEXT, decided_at TEXT
);
CREATE TABLE IF NOT EXISTS canon_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER, path TEXT, git_commit TEXT, note TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS chapters(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER, volume INTEGER, number INTEGER,
  words INTEGER DEFAULT 0, status TEXT DEFAULT 'draft', file TEXT
);
-- 市场风向 Agent 的异步任务表
CREATE TABLE IF NOT EXISTS market_jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  status TEXT DEFAULT 'queued',      -- queued|running|cancelling|cancelled|done|failed
  report_path TEXT,
  session_id TEXT, tokens INTEGER DEFAULT 0,
  error TEXT,
  activity TEXT DEFAULT '',
  log_path TEXT, pid INTEGER,
  events_json TEXT DEFAULT '[]',
  board_progress_json TEXT DEFAULT '{}',
  collector_mode TEXT DEFAULT 'http',
  rank_workers INTEGER DEFAULT 2,
  phase TEXT DEFAULT 'queued',       -- queued|collect|analyze|publish|done|failed|cancelled
  profile TEXT DEFAULT 'fanqie-long',
  module TEXT DEFAULT 'market',        -- market|platform
  user_log_path TEXT,
  full_log_dir TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT,
  finished_at TEXT
);
