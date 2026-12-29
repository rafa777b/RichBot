CREATE UNIQUE INDEX context_feed_url ON context_events(url) WHERE created_by='coletor';
CREATE TABLE paper_trades (id TEXT PRIMARY KEY, instrument_id TEXT NOT NULL, side TEXT NOT NULL CHECK (side IN ('compra','venda')),
  signal_open INTEGER NOT NULL, created_at INTEGER NOT NULL, status TEXT NOT NULL CHECK (status IN ('pending','open','closed','cancelled')),
  signal_json TEXT NOT NULL, initial_stop REAL NOT NULL, stop REAL NOT NULL, tp1 REAL NOT NULL, tp2 REAL,
  entry REAL, entry_time INTEGER, remaining REAL NOT NULL DEFAULT 1, result_r REAL NOT NULL DEFAULT 0, last_bar INTEGER NOT NULL,
  closed_at INTEGER, UNIQUE (instrument_id, signal_open));
CREATE UNIQUE INDEX paper_one_active ON paper_trades(instrument_id) WHERE status IN ('pending','open');
CREATE TABLE paper_events (id INTEGER PRIMARY KEY, trade_id TEXT NOT NULL REFERENCES paper_trades(id), bar_open INTEGER NOT NULL,
  kind TEXT NOT NULL, price REAL, fraction REAL, r REAL NOT NULL, at INTEGER NOT NULL);
CREATE TRIGGER paper_events_no_update BEFORE UPDATE ON paper_events BEGIN SELECT RAISE(ABORT,'evento é imutável'); END;
CREATE TRIGGER paper_events_no_delete BEFORE DELETE ON paper_events BEGIN SELECT RAISE(ABORT,'evento é imutável'); END;
