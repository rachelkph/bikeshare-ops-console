CREATE TABLE delivery_metrics (       -- one row per poll broadcast by the API
  polled_at         timestamptz PRIMARY KEY,
  notified_at       timestamptz NOT NULL,   -- API received NOTIFY
  sent_at           timestamptz NOT NULL,   -- broadcast finished
  clients           integer NOT NULL,
  freshness_p50_s   real,                   -- now - last_reported across live stations, at send
  freshness_p95_s   real
);
CREATE TABLE render_acks (
  polled_at         timestamptz NOT NULL,
  received_at       timestamptz NOT NULL,   -- server time the browser's ack arrived
  poll_to_render_ms integer NOT NULL,       -- received_at - notified_at (upper bound: includes the ack's trip back)
  PRIMARY KEY (polled_at, received_at)
);
