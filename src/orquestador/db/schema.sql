CREATE TABLE schema_version (version INTEGER NOT NULL);
INSERT INTO schema_version (version) VALUES (9);

CREATE TABLE tasks (
  id            TEXT PRIMARY KEY,            -- = thread_id de LangGraph
  repo_short    TEXT NOT NULL,
  title         TEXT NOT NULL,
  jira_key      TEXT,
  priority      INTEGER NOT NULL DEFAULT 0,
  status        TEXT NOT NULL CHECK (status IN
                ('pending','running','waiting_gate','waiting_lock','blocked','failed','done','cancelled')),
  branch        TEXT,
  worktree_path TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  mode          TEXT NOT NULL DEFAULT 'full' CHECK (mode IN ('analysis','experiment','verify','full')),
  max_usd       REAL CHECK (max_usd IS NULL OR max_usd > 0),      -- tope de gasto de ESTA tarea (NULL = el global)
  requirement_sha256 TEXT                                         -- hash del requerimiento (el archivo vive fuera de los repos)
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
  model_id      TEXT,                          -- ej. claude-sonnet-5-5, conocido tras la ejecución
  session_id    TEXT,
  attempt       INTEGER NOT NULL DEFAULT 1,
  status        TEXT NOT NULL CHECK (status IN
                ('running','ok','error','timeout','cancelled','denied','interrupted')),
  exit_code     INTEGER,
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  log_path      TEXT,
  pid           INTEGER,                       -- proceso `claude` del run (para matar huérfanos al reanudar)
  pid_started   INTEGER                        -- hora de creación del proceso (FILETIME): evita confundir un PID reutilizado
);

CREATE TABLE costs (
  id                    INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id                TEXT NOT NULL REFERENCES runs(id),
  model_id              TEXT NOT NULL,
  cost_usd              REAL NOT NULL,         -- modelUsage.<id>.costUSD, precio de lista
  input_tokens          INTEGER,
  output_tokens         INTEGER,
  cache_read_tokens     INTEGER,
  cache_creation_tokens INTEGER
);

CREATE TABLE gates (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  gate          TEXT NOT NULL CHECK (gate IN ('GATE-PLAN','GATE-CIERRE','GATE-RELEASE','HUMAN-INTERVENTION')),
  plan_hash     TEXT,
  status        TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
  requested_at  TEXT NOT NULL,
  decided_at    TEXT,
  decided_by    TEXT
);

-- FileLockManager: un archivo (o directorio, por prefijo) de un repo solo lo escribe una tarea a la vez.
CREATE TABLE file_locks (
  repo_short  TEXT NOT NULL,
  path_norm   TEXT NOT NULL,                   -- ruta normalizada (posix, minúsculas)
  path        TEXT NOT NULL,                   -- ruta tal como la declaró el plan
  task_id     TEXT NOT NULL REFERENCES tasks(id),
  acquired_at TEXT NOT NULL,
  PRIMARY KEY (repo_short, path_norm)
);

-- Tarea que espera bloqueos (guarda lo pedido para poder reintentar sin leer LangGraph).
CREATE TABLE lock_waits (
  task_id     TEXT PRIMARY KEY REFERENCES tasks(id),
  repo_short  TEXT NOT NULL,
  files_json  TEXT NOT NULL,
  since       TEXT NOT NULL,
  holders     TEXT NOT NULL DEFAULT ''
);

-- Bitácora de nodos con escritura (criterio 13): `node_start` ANTES de lanzar el agente y `node_end` al terminar, cada uno con el
-- hash del estado del worktree (diff + archivos nuevos). `checkpoint_id` = checkpoint de LangGraph desde el que arrancó el nodo.
CREATE TABLE node_journal (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  node          TEXT NOT NULL,
  attempt       INTEGER NOT NULL,
  event         TEXT NOT NULL CHECK (event IN ('node_start','node_end')),
  status        TEXT CHECK (status IN ('ok','error')),            -- solo en node_end
  checkpoint_id TEXT NOT NULL,
  start_id      INTEGER,                                          -- en node_end: id del node_start que cierra
  head          TEXT NOT NULL,
  state_hash    TEXT NOT NULL,
  at            TEXT NOT NULL
);

-- v7 (Etapa 9): hash del snapshot inmutable de la evidencia de cada gate (el texto vive en logs/<tarea>/). Sin UPDATE ni DELETE.
CREATE TABLE gate_evidence (
  gate_id    INTEGER PRIMARY KEY REFERENCES gates(id),
  path       TEXT NOT NULL,
  sha256     TEXT NOT NULL CHECK (length(sha256) = 64),
  bytes      INTEGER NOT NULL CHECK (bytes >= 0),
  created_at TEXT NOT NULL
);
CREATE TRIGGER gate_evidence_no_update BEFORE UPDATE ON gate_evidence
BEGIN SELECT RAISE(ABORT, 'gate_evidence es inmutable: no se actualiza'); END;
CREATE TRIGGER gate_evidence_no_delete BEFORE DELETE ON gate_evidence
BEGIN SELECT RAISE(ABORT, 'gate_evidence es inmutable: no se borra'); END;

-- v8 (Etapa 10a.3): huella de estado de GATE-CIERRE (base, árbol y harness). Sin UPDATE ni DELETE.
CREATE TABLE gate_fingerprints (
  gate_id    INTEGER PRIMARY KEY REFERENCES gates(id),
  base       TEXT NOT NULL CHECK (length(base) = 40),
  tree       TEXT NOT NULL CHECK (length(tree) = 40),
  harness    TEXT NOT NULL CHECK (length(harness) = 64),
  created_at TEXT NOT NULL
);
CREATE TRIGGER gate_fingerprints_no_update BEFORE UPDATE ON gate_fingerprints
BEGIN SELECT RAISE(ABORT, 'gate_fingerprints es inmutable: no se actualiza'); END;
CREATE TRIGGER gate_fingerprints_no_delete BEFORE DELETE ON gate_fingerprints
BEGIN SELECT RAISE(ABORT, 'gate_fingerprints es inmutable: no se borra'); END;

-- v9 (Etapa 12 F3a): permiso de escritura POR TAREA en un repo `access = "read"` (`tasks create --allow-write`, solo consola real).
-- Inmutable: un permiso no se cambia ni se borra; entra en el plan_hash y GATE-PLAN lo muestra.
CREATE TABLE task_write_grants (
  task_id    TEXT PRIMARY KEY REFERENCES tasks(id),
  repo_short TEXT NOT NULL,
  granted_by TEXT NOT NULL,
  granted_at TEXT NOT NULL
);
CREATE TRIGGER task_write_grants_no_update BEFORE UPDATE ON task_write_grants
BEGIN SELECT RAISE(ABORT, 'task_write_grants es inmutable: no se actualiza'); END;
CREATE TRIGGER task_write_grants_no_delete BEFORE DELETE ON task_write_grants
BEGIN SELECT RAISE(ABORT, 'task_write_grants es inmutable: no se borra'); END;

CREATE INDEX idx_runs_task ON runs(task_id);
CREATE INDEX idx_journal_task_node ON node_journal(task_id, node);
CREATE INDEX idx_costs_run ON costs(run_id);
CREATE INDEX idx_gates_task ON gates(task_id);
CREATE INDEX idx_deps_on ON task_dependencies(depends_on_task_id);
CREATE INDEX idx_locks_task ON file_locks(task_id);
