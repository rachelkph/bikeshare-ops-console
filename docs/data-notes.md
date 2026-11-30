# Data notes

## Live fetch results (Nov 23, 2026)

- GBFS version 1.1.
- `ttl` = 60 s (the feed refreshes every minute).
- 2,519 stations.
- 45 stations with `is_installed = 0`.
- The `is_*` flags come as 0/1 integers, not booleans.
- `last_reported` is normally 1-3 minutes old (median ~104 s, p90 ~170 s),
  but some stations report a value near the Unix epoch; store those as NULL
  (treat anything before 2020 as invalid).

## Day-one measurements

(Fill in from the 24-hour soak checks in docs/deploy.md, Step 10. These are
the deployed-server numbers, over a full day of real traffic; see "Phase 1
measurements (local)" below for the local, short-run numbers gathered
during Phase 1A development.)

## Phase 1 measurements (local)

Measured 2026-11-28, 11:58-12:33 UTC (35 minutes), by running the poller,
API and one browser tab on `#/operator` together and then reading
`python -m opsconsole report`.

Conditions: MacBook (not the deploy VM), `POLL_INTERVAL_SECONDS=60`, a
single browser client connected over the WebSocket. These numbers describe
near real-time delivery under these local conditions, not the deployed
server under real traffic — see "Tradeoffs and what breaks at 100x" in the
README for what changes at higher load.

- **Polls:** 35 total, 35 ok (0 failed).
- **Ingest duration:** p50 354 ms, max 556 ms, fetching and storing 2,519
  stations per poll.
- **Rows written per poll:** 67.6 average, out of 2,519 stations per poll
  (change-only storage: `change_ratio` 2.7%, i.e. ~97% fewer rows written
  than a naive full-snapshot-every-poll design).
- **Poll-to-render latency** (the API receives the poll's `NOTIFY`, which
  the poller sends once per committed poll -> browser acknowledges after
  rendering the pushed full state; an upper bound, since it includes the
  ack's return trip to the server; it excludes the ~350 ms fetch and
  ingest before the commit): p50 149 ms, p95 186 ms, max 188 ms (n = 35;
  the 35 acks ranged 89-188 ms).
- **Server notify -> broadcast sent:** p95 124 ms (server-side only, listener
  picks up `NOTIFY` and fans it out to connected WebSocket clients).
- **Data freshness when shown** (`now - station.last_reported` at the
  moment a poll's data is rendered; this includes the station's own
  reporting delay, the GBFS feed's 60 s refresh cycle, and the poll
  interval): median of per-poll p50 154 s (~2.6 min), median of per-poll
  p95 227 s (~3.8 min). `opsconsole report` prints `freshness_p50_s` (the
  same median of per-poll p50s) but its `freshness_p95_s` is the p95 of
  the per-poll p95s, not their median, so it reads higher; the 227 s
  figure is `SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY
  freshness_p95_s) FROM delivery_metrics`.

## Poll interval changes

Record every change to `POLL_INTERVAL_SECONDS` on the server here, with the
UTC time the poller was restarted with the new value.

Why it matters: maintenance re-rolls the 48 hours before each run using the
*current* interval, and each poll's weight is capped at 2 × that interval.
So after a 300 s → 60 s switch, the 300 s polls in the hours re-rolled
around the switch are capped at 120 s instead of their real ~300 s, and
those hours' `minutes_observed` / `minutes_empty` / `minutes_full` come out
slightly low. The switch time below tells you which hours to discount.

| Restarted at (UTC) | From (s) | To (s) | Notes |
|---|---|---|---|
| (initial deploy) | — | 300 | |

## Collectors

From 2026-11-28 to 2026-11-30 the feed was polled twice: by the Oracle
server and by a development Mac (a local database, not the public one).
The Mac poller was stopped on 2026-11-30, so the server's database is the
only collector and the single source for the public site.
