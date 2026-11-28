-- One row per station ever seen. Integer key keeps snapshot rows small.
CREATE TABLE stations (
  id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  station_id    text NOT NULL UNIQUE,        -- feed UUID
  legacy_id     text,                        -- old numeric ID, for matching archive rows
  name          text,                        -- NULL until station_information has it
  short_name    text,
  lat           double precision,
  lon           double precision,
  capacity      integer,
  region_id     text,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

-- One row per poll, successful or not. Snapshots are change-only,
-- so this table (not missing snapshot rows) is how gaps are detected.
CREATE TABLE polls (
  polled_at         timestamptz PRIMARY KEY,
  feed_last_updated timestamptz,
  ok                boolean NOT NULL,
  stations_seen     integer,
  rows_inserted     integer,
  duration_ms       integer,
  error             text
);

-- Latest state per station, overwritten every poll. Serves the live map
-- and stale detection without scanning history.
CREATE TABLE station_latest (
  station        integer PRIMARY KEY REFERENCES stations(id),
  polled_at      timestamptz NOT NULL,
  last_reported  timestamptz,
  bikes          smallint NOT NULL,
  ebikes         smallint,
  docks          smallint NOT NULL,
  bikes_disabled smallint,
  docks_disabled smallint,
  is_installed   boolean,
  is_renting     boolean,
  is_returning   boolean
);

-- History, change-only: a row is written only when counts or flags differ
-- from the station's previous row (last_reported alone does not count; it
-- changes every ~2 minutes). Values hold until the next row.
CREATE TABLE station_snapshots (
  station        integer NOT NULL REFERENCES stations(id),
  polled_at      timestamptz NOT NULL,       -- first poll where these values were seen
  last_reported  timestamptz,                -- NULL if the feed value is invalid
  bikes          smallint NOT NULL,          -- num_bikes_available
  ebikes         smallint,
  docks          smallint NOT NULL,          -- num_docks_available
  bikes_disabled smallint,
  docks_disabled smallint,
  is_installed   boolean,
  is_renting     boolean,
  is_returning   boolean,
  PRIMARY KEY (station, polled_at)
);
CREATE INDEX ON station_snapshots USING brin (polled_at);

-- Hourly rollup, kept forever. Filled before raw snapshots age out.
CREATE TABLE station_hourly (
  station        integer NOT NULL REFERENCES stations(id),
  hour           timestamptz NOT NULL,       -- UTC, start of hour
  avg_bikes      real,
  min_bikes      smallint,
  avg_docks      real,
  min_docks      smallint,
  minutes_empty  smallint,
  minutes_full   smallint,
  minutes_observed smallint,                 -- less than 60 means gaps
  PRIMARY KEY (station, hour)
);
