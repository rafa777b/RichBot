CREATE TABLE users (
  id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  role TEXT NOT NULL CHECK (role IN ('owner','admin','operator','viewer')),
  telegram_id INTEGER UNIQUE, password_hash TEXT, active INTEGER NOT NULL DEFAULT 1,
  failed_logins INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
);
CREATE TABLE invites (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  expires_at INTEGER NOT NULL, used_at INTEGER);
CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  csrf TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
CREATE TABLE settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_by TEXT NOT NULL,
  updated_at INTEGER NOT NULL, reason TEXT NOT NULL);
CREATE TABLE settings_history (id INTEGER PRIMARY KEY, key TEXT NOT NULL, old_json TEXT, new_json TEXT NOT NULL,
  actor TEXT NOT NULL, reason TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE audit (id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor_id INTEGER, actor TEXT NOT NULL,
  channel TEXT NOT NULL, event TEXT NOT NULL, detail_json TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'auditoria é imutável'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'auditoria é imutável'); END;
CREATE TABLE approvals (id TEXT PRIMARY KEY, action TEXT NOT NULL, payload_json TEXT NOT NULL, payload_hash TEXT NOT NULL,
  before_json TEXT NOT NULL, before_hash TEXT NOT NULL, after_json TEXT NOT NULL, summary TEXT NOT NULL, impact TEXT NOT NULL,
  risk INTEGER NOT NULL, required_votes INTEGER NOT NULL, requester_id INTEGER NOT NULL REFERENCES users(id),
  reason TEXT NOT NULL, channel TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','executing','executed','failed','rejected','expired','invalidated')),
  result_json TEXT, decided_at INTEGER);
CREATE INDEX approvals_status ON approvals(status, expires_at);
CREATE TABLE challenges (nonce_hash TEXT PRIMARY KEY, approval_id TEXT NOT NULL REFERENCES approvals(id),
  user_id INTEGER NOT NULL REFERENCES users(id), channel TEXT NOT NULL, stage INTEGER NOT NULL,
  expires_at INTEGER NOT NULL, used_at INTEGER);
CREATE TABLE votes (approval_id TEXT NOT NULL REFERENCES approvals(id), user_id INTEGER NOT NULL REFERENCES users(id),
  at INTEGER NOT NULL, channel TEXT NOT NULL, PRIMARY KEY (approval_id, user_id));
CREATE TABLE tg_updates (update_id INTEGER PRIMARY KEY, at INTEGER NOT NULL);
CREATE TABLE instruments (id TEXT PRIMARY KEY, provider TEXT NOT NULL, provider_symbol TEXT NOT NULL, venue TEXT NOT NULL,
  market_type TEXT NOT NULL, asset_class TEXT NOT NULL, base TEXT, currency TEXT NOT NULL, volume_unit TEXT NOT NULL,
  timezone TEXT NOT NULL, status TEXT NOT NULL, tick_size TEXT, step_size TEXT, min_notional TEXT, updated_at INTEGER NOT NULL);
CREATE TABLE candles (instrument_id TEXT NOT NULL REFERENCES instruments(id), interval TEXT NOT NULL,
  open_time INTEGER NOT NULL, close_time INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
  close REAL NOT NULL, volume REAL NOT NULL, quote_volume REAL, trades INTEGER, taker_buy REAL,
  closed INTEGER NOT NULL, ingested_at INTEGER NOT NULL, source TEXT NOT NULL, adjustment TEXT NOT NULL,
  PRIMARY KEY (instrument_id, interval, open_time)) WITHOUT ROWID;
CREATE TABLE candle_revisions (id INTEGER PRIMARY KEY, instrument_id TEXT NOT NULL, interval TEXT NOT NULL,
  open_time INTEGER NOT NULL, old_json TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE observations (series_id TEXT NOT NULL, event_time INTEGER NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL,
  source TEXT NOT NULL, ingested_at INTEGER NOT NULL, PRIMARY KEY (series_id, event_time)) WITHOUT ROWID;
CREATE TABLE connectors (name TEXT PRIMARY KEY, status TEXT NOT NULL, last_ok INTEGER, last_error TEXT,
  last_error_at INTEGER, failures INTEGER NOT NULL DEFAULT 0, blocked_until INTEGER NOT NULL DEFAULT 0);
CREATE TABLE context_events (id INTEGER PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, source TEXT NOT NULL,
  published_at INTEGER NOT NULL, consulted_at INTEGER NOT NULL, recorded_at INTEGER NOT NULL, region TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('fact','estimate','scenario')), verification TEXT NOT NULL,
  channels TEXT NOT NULL, uncertainty TEXT NOT NULL, created_by TEXT NOT NULL);
CREATE TABLE fii_snapshots (id INTEGER PRIMARY KEY, ticker TEXT NOT NULL, as_of INTEGER NOT NULL, source TEXT NOT NULL,
  data_json TEXT NOT NULL, created_by TEXT NOT NULL, recorded_at INTEGER NOT NULL);
CREATE TABLE cases (case_id TEXT PRIMARY KEY, namespace TEXT NOT NULL CHECK (namespace IN ('forecast','simulation')),
  schema_version INTEGER NOT NULL, created_at INTEGER NOT NULL, cutoff INTEGER NOT NULL, instrument_id TEXT NOT NULL,
  interval TEXT NOT NULL, horizon_bars INTEGER NOT NULL, model_version TEXT NOT NULL, code_version TEXT NOT NULL,
  body_json TEXT NOT NULL, content_hash TEXT NOT NULL,
  UNIQUE (namespace, instrument_id, interval, cutoff, horizon_bars, model_version));
CREATE TRIGGER cases_no_update BEFORE UPDATE ON cases BEGIN SELECT RAISE(ABORT,'caso é imutável'); END;
CREATE TRIGGER cases_no_delete BEFORE DELETE ON cases BEGIN SELECT RAISE(ABORT,'caso é imutável'); END;
CREATE TABLE case_events (id INTEGER PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(case_id), at INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('matured','invalid','revised','user_reported')), body_json TEXT NOT NULL, actor TEXT NOT NULL);
CREATE UNIQUE INDEX case_outcome_once ON case_events(case_id) WHERE kind IN ('matured','invalid');
CREATE TRIGGER case_events_no_update BEFORE UPDATE ON case_events BEGIN SELECT RAISE(ABORT,'evento é imutável'); END;
CREATE TRIGGER case_events_no_delete BEFORE DELETE ON case_events BEGIN SELECT RAISE(ABORT,'evento é imutável'); END;
CREATE TABLE models (version TEXT PRIMARY KEY, created_at INTEGER NOT NULL, interval TEXT NOT NULL, horizon_bars INTEGER NOT NULL,
  dataset_hash TEXT NOT NULL, params_json TEXT NOT NULL, metrics_json TEXT NOT NULL, gate_passed INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('candidate','active','retired')), trained_by TEXT NOT NULL,
  promoted_by TEXT, promoted_at INTEGER);
CREATE UNIQUE INDEX one_active_model ON models(status) WHERE status='active';
CREATE TABLE simulations (id TEXT PRIMARY KEY, kind TEXT NOT NULL, params_json TEXT NOT NULL, result_json TEXT NOT NULL,
  created_by TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE alerts (id INTEGER PRIMARY KEY, key TEXT NOT NULL, severity TEXT NOT NULL CHECK (severity IN ('info','warning','critical')),
  message TEXT NOT NULL, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 1,
  resolved_at INTEGER);
CREATE UNIQUE INDEX alert_open ON alerts(key) WHERE resolved_at IS NULL;
