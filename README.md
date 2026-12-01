# Bikeshare Ops Console

A fleet-management-style console for a public docked bikeshare network. A
Python poller ingests live station status from the public GBFS feed into
PostgreSQL and sends one `NOTIFY` per committed poll; a FastAPI backend
pushes the full live state over a WebSocket to a React/MapLibre console that shows
operators which stations are empty, full, draining or offline, near
real-time, on a map.

Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or Lyft.

**Live:** https://rachelkph.github.io/bikeshare-ops-console/#/operator

Anyone who opens that link gets the full Operator console — live map,
alert queue, station detail — with no sign-in: it's read-only by default,
and "acknowledging" an alert as a visitor just records the ack locally in
your browser, labeled "Demo: your acknowledgments aren't saved," without
touching the server. Signing in as admin (the "Admin" link in the footer)
unlocks real, persisted acknowledgments, using a password set on the
server (see `docs/deploy.md`, Step 14) rather than anything stored in this
repo.

## Status

| Phase | Description | Status |
| --- | --- | --- |
| Phase 0 | Poller | done (running on the server) |
| Phase 0.5 | Historical backfill (DuckDB, on the Mac) | done |
| Phase 1A | Operator console (alerts, API, live push, Operator tab) | done |
| Phase 1 (Rider tab) | Live map for riders | done |
| Phase 1 (Planner tab) | 30-minute run-out forecast + track record | done (deploy in progress) |
| Phase 1L | Public launch (GitHub Pages + HTTPS API on the server) | done |
| Phase 2 | Availability forecast | done (change profile; see below) |
| Phase 2.5 | Rider forecasts and commute check | not started |
| Phase 3 | Rebalancing suggestions | not started |
| Stretch | gRPC streaming, LLM operator assistant | not started |

"Done" means the code, tests and the measurements below exist for that
phase; it does not mean the deployed server has run unattended for
multiple weeks yet — see [docs/deploy.md](docs/deploy.md) for the state of
the server deploy.

## How the Planner forecast works

Every 5 minutes the server checks each station's current count against how that station usually changes at this time of day (learned from 11 months of 2-minute history), and warns when there's a 30%+ chance it hits 0 bikes or 0 open docks in the next 30 minutes. Warnings are ranked by chance; a rough time is shown when the station is usually losing bikes fast enough to run out sooner. Each warning is saved and checked 30 minutes later against what really happened, and the Planner shows both the share of warnings that came true and the share of run-outs that got no warning.

Tested on June–September 2026 (months never used to build or tune it): **46.6% of warnings came true and 74.2% of run-outs were warned** (25.8% missed). It warns at about a quarter of the volume of a simple "warn at ≤2 bikes" rule with more than double its hit rate (the simple rule misses fewer run-outs). A gradient-boosting model scored 5.5 points better on hit − miss, below the 10-point bar set in advance, so the simpler method ships. High percentages run somewhat overconfident. Full method, numbers and limitations: [docs/forecast-backtest.md](docs/forecast-backtest.md).

## Architecture

```mermaid
flowchart LR
    feed["GBFS feed<br/>(gbfs.citibikenyc.com)"]
    poller["Poller<br/>(opsconsole poll)"]
    db[("PostgreSQL<br/>station_snapshots, exceptions")]
    notify["LISTEN/NOTIFY"]
    api["FastAPI<br/>REST + WebSocket<br/>(127.0.0.1:8000)"]
    caddy["Caddy<br/>HTTPS reverse proxy"]
    pages["GitHub Pages<br/>React / MapLibre app"]
    browser["Browser<br/>Rider + Operator tabs"]

    feed -->|poll every N s| poller
    poller -->|change-only insert| db
    poller -->|one NOTIFY per poll, on commit| notify
    notify -->|LISTEN| api
    db -->|REST query| api
    pages -->|serves static assets| browser
    browser -->|HTTPS: REST + WebSocket, initial load + ack| caddy
    caddy -->|reverse_proxy /api/*| api
    api -->|full state, once per poll| caddy
```

The frontend is a static site on GitHub Pages; it never talks to Postgres
or the poller directly. The browser's REST calls and WebSocket connection
go over HTTPS to Caddy (`deploy/Caddyfile`), which terminates TLS and
reverse-proxies `/api/*` to the FastAPI backend, listening only on
`127.0.0.1:8000` (`deploy/opsconsole-api.service`) — nothing but Caddy can
reach it. See `docs/deploy.md` Step 14 for how that's wired up on the
server.

The poller fetches `station_status` (and `station_information` once a
day), diffs each station against its last-known state, and writes only
the rows that changed (see "change-only storage" below). Inside the poll's
transaction it issues one `NOTIFY` carrying the poll's `polled_at`,
delivered when the poll commits — once per poll, not once per change. The
API's single listener process picks that up, queries the full live state
(all ~2,519 stations, about 700 KB of JSON, plus the open alerts) and
broadcasts it to every connected WebSocket client. The browser also polls
`/api/stations/live` and `/api/exceptions` once on load (and on
reconnect) so it has a consistent full state before the first push
arrives.

## Development setup

This sets up the project locally, for development. Tested on macOS with
Homebrew. Admin login and rate limiting exist in the API (see "Live" above),
but `.env.example`'s `ADMIN_PASSWORD_HASH`/`ADMIN_TOKEN_SECRET` default to
blank, which leaves admin login disabled locally — set them (see
`.env.example`'s comments) if you need to test the admin-only ack path;
otherwise the demo ack path works with no setup. This section runs
everything unproxied on `localhost`, not behind HTTPS, so still don't
expose it to a public network as set up here — see `docs/deploy.md` for
how the server runs it behind Caddy.

Prerequisites:

- [uv](https://docs.astral.sh/uv/) (Python package/venv manager)
- PostgreSQL 16 (`brew install postgresql@16`)
- Node 20+ (`brew install node`)

```bash
# Clone and install Python deps
uv sync

# Create the database and apply migrations
createdb opsconsole
cp .env.example .env   # fill in DATABASE_URL=postgresql:///opsconsole
uv run --env-file .env python -m opsconsole migrate
```

The app reads configuration from the process environment, not from `.env`
directly, so pass `--env-file .env` on every `uv run` invocation below (or
`export` the variables in each shell yourself).

```bash
# Start the poller (runs forever; Ctrl-C to stop)
uv run --env-file .env python -m opsconsole poll

# In another terminal: start the API
uv run --env-file .env python -m opsconsole api

# In another terminal: start the web app
cd web
npm ci
npm run dev
```

Open `http://localhost:5173/#/operator`. The console should show a count
strip, a map of stations colored by state, and an exception queue that
fills in as the poller runs.

Useful one-off commands (see `uv run python -m opsconsole --help` for the
full list):

```bash
uv run --env-file .env python -m opsconsole poll --once   # fetch and store a single poll, then exit
uv run --env-file .env python -m opsconsole maintain      # roll up old snapshots, purge past RETENTION_DAYS
uv run --env-file .env python -m opsconsole check-staleness  # exit 1 if the feed is stale (for cron/monitoring)
uv run --env-file .env python -m opsconsole report        # print the measurements shown below
```

Run the tests:

```bash
createdb opsconsole_test   # once, for the tests marked `db`
uv run --env-file .env pytest   # Python (uses TEST_DATABASE_URL from .env)
uv run ruff check .              # lint
cd web && npx vitest run         # web
```

## Data sources and attribution

- Live station status/information: the GBFS feeds published by Citi Bike's
  operator at `gbfs.citibikenyc.com` (see `docs/data-notes.md` for the
  specific facts verified against the live feed).
- Historical availability backfill (planned, Phase 0.5): "Citi Bike Stations"
  by Ethan Rosenthal, Kaggle, CC BY 4.0.
- Weather (planned, Phase 2): Open-Meteo.

This project only builds a product on top of this public data; it does not
republish it as a standalone dataset, and raw feed data is never committed to
this repository (see `.gitignore`).

## Measured latency (local, Phase 1A)

Measured by running the poller, API and one browser tab on `#/operator`
together for 35 minutes on a MacBook, with `POLL_INTERVAL_SECONDS=60` and a
single browser client. Full numbers and conditions are in
[docs/data-notes.md](docs/data-notes.md#phase-1-measurements-local); these
are local-development numbers, not a production SLA.

- 35 polls, 35 ok.
- Ingest: p50 354 ms, max 556 ms, for 2,519 stations per poll.
- Change-only storage: 67.6 rows written per poll on average (change ratio
  2.7%) — roughly 97% fewer rows than writing a full snapshot every poll.
- Poll-to-render (the API receives the poll's `NOTIFY`, after the poller
  commits, to the browser acknowledging the render; an upper bound,
  including the ack's return trip; it excludes the ~350 ms fetch and ingest
  before the commit): p50 149 ms, p95 186 ms, max 188 ms (35 acks, 89-188
  ms).
- Server notify-to-broadcast: p95 124 ms.
- Data freshness shown to the operator (time since the station itself last
  reported, which includes the station's own reporting delay, the feed's
  60 s refresh, and the poll interval): median per-poll p50 154 s (~2.6
  min), median per-poll p95 227 s (~3.8 min). Both are medians over the
  polls' `delivery_metrics` rows. Note that `opsconsole report`'s
  `freshness_p95_s` is a different statistic, the p95 of the per-poll p95s,
  so it reads higher than 227 s; to reproduce the number here, run
  `SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY freshness_p95_s) FROM
  delivery_metrics`.

Together these mean an operator sees a station's state change "near
real-time" — on the order of 150-200 ms after the poll has been stored —
while the underlying data itself is, by the nature of the feed, a couple
of minutes old.

## Tradeoffs and what breaks at 100x

This was built and measured at ~2,500 stations and one browser client.
Scaling to roughly 100x (a few hundred thousand stations/devices, or many
operator clients) would break these simplifications first:

- **Full-state broadcast per poll.** The API currently sends every
  connected client the full state each poll — all ~2,519 stations (about
  700 KB of JSON) plus the open alerts — which is simple, and fine at
  ~2,500 stations and a few clients. At 100x, broadcast diffs per client
  (track what each client has already seen) instead of resending the full
  state.
- **One `LISTEN` process.** A single asyncio task in one API process holds
  the Postgres `LISTEN` connection and fans out in-process to WebSocket
  clients. That doesn't scale past one process. At 100x, move the fan-out
  to a pub/sub layer (e.g. Redis) so multiple API instances can each
  `SUBSCRIBE` and serve their own clients.
- **Single Postgres instance, unpartitioned snapshots.** `station_snapshots`
  grows by data volume, not device count, and is already capped by
  change-only storage and `RETENTION_DAYS`; at 100x the data rate, this
  table should be time-partitioned (or moved to a time-series extension
  like TimescaleDB) so maintenance and queries stay bounded by recent
  partitions instead of scanning the whole table.
- **One WebSocket per browser.** Fine for a handful of operator clients.
  At 100x read-only clients (e.g. a public rider-facing map), a plain
  WebSocket-per-client doesn't scale on connection count alone; read-only
  clients could instead use Server-Sent Events behind a load balancer, or
  poll a CDN-cached snapshot that's invalidated on change.
- **Alerts evaluated inside the poll transaction.** Alert rules run
  synchronously as part of every poll, which is fine at this size (the
  whole poll is sub-second). At 100x stations, move alert evaluation to a
  separate worker that consumes poll results asynchronously, so a slow or
  buggy rule can't delay ingestion.
