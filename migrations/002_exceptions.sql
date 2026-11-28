CREATE TABLE exceptions (
  id              bigserial PRIMARY KEY,
  station         integer REFERENCES stations(id),   -- NULL only for feed_stale
  kind            text NOT NULL
                  CHECK (kind IN ('empty','full','draining','stale','feed_stale')),
  severity        smallint NOT NULL,                 -- recomputed each poll while open
  opened_at       timestamptz NOT NULL,
  closed_at       timestamptz,
  acknowledged_at timestamptz,
  note            text,
  clear_since     timestamptz,                       -- when the condition last became false; NULL while true
  CHECK ((kind = 'feed_stale') = (station IS NULL))
);
-- At most one open exception per station and kind.
CREATE UNIQUE INDEX exceptions_one_open
  ON exceptions (coalesce(station, 0), kind) WHERE closed_at IS NULL;

CREATE TABLE station_conditions (     -- when each currently-true condition began
  station  integer NOT NULL REFERENCES stations(id),
  kind     text NOT NULL CHECK (kind IN ('empty','full')),
  since    timestamptz NOT NULL,
  PRIMARY KEY (station, kind)
);
