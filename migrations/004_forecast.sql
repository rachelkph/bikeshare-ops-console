-- 30-minute run-out forecast: profile built offline by the DuckDB pipeline
-- (Task 3), loaded by opsconsole.forecast.store.load_profile, and read by
-- the server to compute live Risk objects (opsconsole.forecast.model).

-- One row per (station, day_type, slot). Fully replaced on every load, never
-- updated in place. bikes_drop_ge[k - 1] / docks_drop_ge[k - 1] is the
-- historical probability of a run-out within the horizon starting from k
-- bikes/docks (k = 1..MAX_K); the net_median columns are the median change
-- over the horizon.
CREATE TABLE forecast_profile (
  station           integer REFERENCES stations(id),
  day_type          smallint,
  slot              smallint,
  n                 int,
  bikes_drop_ge     real[] NOT NULL,
  docks_drop_ge     real[] NOT NULL,
  bikes_net_median  real,
  docks_net_median  real,
  PRIMARY KEY (station, day_type, slot),
  CHECK (cardinality(bikes_drop_ge) = 15 AND cardinality(docks_drop_ge) = 15)
);

-- Profile build metadata, replaced alongside forecast_profile. Keys:
-- "threshold" (number), "backtest" (object, the backtest summary), and
-- "profile_built_at" (ISO string).
CREATE TABLE forecast_meta (
  key   text PRIMARY KEY,
  value jsonb NOT NULL
);

-- One row per run-out warning issued to an operator, for later scoring
-- against forecast_events (hit / false_alarm / unscored).
CREATE TABLE forecast_warnings (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  made_at     timestamptz NOT NULL,
  station     integer NOT NULL REFERENCES stations(id),
  kind        text NOT NULL CHECK (kind IN ('bikes', 'docks')),
  probability real NOT NULL,
  eta_minutes smallint NOT NULL,
  reason      text NOT NULL,
  outcome     text CHECK (outcome IN ('hit', 'false_alarm', 'unscored')), -- NULL = not scored yet
  scored_at   timestamptz,
  UNIQUE (made_at, station, kind)
);
CREATE INDEX ON forecast_warnings (station, kind, made_at);
CREATE INDEX ON forecast_warnings USING brin (made_at);

-- Observed run-outs (empties or fills), for computing the miss rate against
-- forecast_warnings.
CREATE TABLE forecast_events (
  station     int,
  kind        text,
  occurred_at timestamptz,
  warned      boolean,
  outcome     text CHECK (outcome IN ('scored', 'unscored')),
  PRIMARY KEY (station, kind, occurred_at)
);
