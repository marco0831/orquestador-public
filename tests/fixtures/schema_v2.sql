CREATE TABLE schema_version (version INTEGER NOT NULL);
INSERT INTO schema_version (version) VALUES (2);

CREATE TABLE tasks (
  id            TEXT PRIMARY KEY,            -- = thread_id de LangGraph
  repo_short    TEXT NOT NULL,
  title         TEXT NOT NULL,
  jira_key      TEXT,
  priority      INTEGER NOT NULL DEFAULT 0,
  status        TEXT NOT NULL CHECK (status IN
                ('pending','running','waiting_gate','blocked','failed','done','cancelled')),
  branch        TEXT,
  worktree_path TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

CREATE TABLE task_dependencies (
  task_id            TEXT NOT NULL REFERENCES tasks(id),
  depends_on_task_id TEXT NOT NULL REFERENCES tasks(id),
  PRIMARY KEY (task_id, depends_on_task_id),
  CHECK (task_id <> depends_on_task_id)
);

CREATE TABLE runs (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  agent_name    TEXT NOT NULL,
  model_alias   TEXT NOT NULL CHECK (model_alias IN ('haiku','sonnet','opus')),
  effort        TEXT NOT NULL CHECK (effort IN ('low','medium')),
  model_id      TEXT,
  session_id    TEXT,
  attempt       INTEGER NOT NULL DEFAULT 1,
  status        TEXT NOT NULL CHECK (status IN
                ('running','ok','error','timeout','cancelled','denied')),
  exit_code     INTEGER,
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  log_path      TEXT
);

CREATE TABLE costs (
  id                    INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id                TEXT NOT NULL REFERENCES runs(id),
  model_id              TEXT NOT NULL,
  cost_usd              REAL NOT NULL,
  input_tokens          INTEGER,
  output_tokens         INTEGER,
  cache_read_tokens     INTEGER,
  cache_creation_tokens INTEGER
);

CREATE TABLE gates (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  gate          TEXT NOT NULL CHECK (gate IN ('GATE-PLAN','GATE-RELEASE','HUMAN-INTERVENTION')),
  plan_hash     TEXT,
  status        TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
  requested_at  TEXT NOT NULL,
  decided_at    TEXT,
  decided_by    TEXT
);

CREATE INDEX idx_runs_task ON runs(task_id);
CREATE INDEX idx_costs_run ON costs(run_id);
CREATE INDEX idx_gates_task ON gates(task_id);
CREATE INDEX idx_deps_on ON task_dependencies(depends_on_task_id);
