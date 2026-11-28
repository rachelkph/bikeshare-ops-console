# Phase 1A Operator Console Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the Phase 0 poller's data into a live operator console: exception rules evaluated every poll, a FastAPI backend with REST and a WebSocket that pushes each poll, and the Operator tab (count strip, map, ranked alert list with inline station detail and Acknowledge).

**Architecture:** The poller evaluates exception rules inside its poll transaction and sends `NOTIFY poll_done`. A separate FastAPI process holds one `LISTEN` connection; on each notification it reads the latest state once and broadcasts it to every connected browser. The React app loads once over REST, then applies WebSocket messages; it acknowledges each poll message so the server can measure poll-to-render latency without trusting browser clocks.

**Tech Stack:** Python 3.12, psycopg 3 (+ psycopg-pool), FastAPI, uvicorn; Node 20+, Vite, React 18, TypeScript, MapLibre GL JS, Vitest + Testing Library.

**Spec:** `docs/PLAN.md`, section "Phase 1: MVP console" (local file, not in the public repo). Layout decision from the 2026-11-28 design session: mockup **C** — a count strip across the top (one tile per state, clickable to filter), the map below-left, the ranked alert list on the right, and the selected alert expanding in place to show why it needs help, a 6-hour chart, a note box and Acknowledge. Rider and Planner tabs are out of scope here (Phase 1B/1C); they show an "in progress" placeholder.

## Global Constraints

- Backend: Python. Frontend: TypeScript + React. Database: PostgreSQL. Add Redis only if a measured need appears.
- Ask before adding a major dependency or changing the schema. Approving this plan approves exactly: Python `fastapi`, `uvicorn[standard]`, `psycopg[pool]`; npm `react`, `react-dom`, `maplibre-gl`; npm dev `vite`, `@vitejs/plugin-react`, `typescript`, `vitest`, `jsdom`, `@testing-library/react`, `@testing-library/jest-dom`, `@types/react`, `@types/react-dom`; and migrations `002_exceptions.sql`, `003_delivery_metrics.sql` as specified below. Nothing else.
- Make thresholds and intervals configuration, not constants.
- Never claim a feature is done in the README unless it works. Mark unfinished features "in progress". Planner/Rider tabs show "in progress", never fake data.
- Describe the console as "near real-time" or "live" with the measured freshness. Never claim "real-time" without a number. Show data age in the UI ("updated 3 min ago").
- History endpoints are limited: one station, at most 6 hours.
- No "Citi Bike", "Lyft" or "Citigroup" in UI branding; the footer shows: "Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or Lyft."
- Every commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Small commits, one concern each.
- Existing conventions hold: no DB function commits except the poller/CLI entry points; SQL is fixed text + parameters; all times UTC `timestamptz`.
- No auth in this phase (local single user). Public demo mode and admin login are Phase 1L; the README says so.

## Review Focus

1. **API started before the first poll / empty database:** every endpoint returns empty lists and `polled_at: null`; the UI shows "waiting for first poll". Test: Task 5 `test_live_empty_database`.
2. **A station drops out of the feed while it has an open alert:** it must leave the live map and its alerts must close, not linger as stale forever. Tests: Task 3 `test_absent_station_closes_its_alerts`, Task 5 `test_live_excludes_stations_absent_from_latest_poll`.
3. **A browser disconnects or is slow during a broadcast:** other clients still get the message; the dead socket is dropped. Test: Task 6 `test_broadcast_survives_dead_client`.
4. **The API's LISTEN connection drops:** the listener reconnects and resumes. Test: Task 6 `test_listener_reconnects_after_connection_error`.
5. **Acknowledge on an unknown or already-closed alert:** 404 / 409 with a JSON error, never a 500. Test: Task 5 `test_ack_unknown_and_closed`.

---

## Decisions this plan fixes

**States and severity.** Kinds: `feed_stale` (4), `empty` (3), `full` (3), `draining` (2), `stale` (1). A station's map state is its highest-severity open alert, else `ok`; stations with `is_installed = false` are `inactive` and never alert. The list sorts by severity desc, then `opened_at` asc.

**Rules** (all thresholds from Settings):
- `empty`: `bikes == 0 and is_renting` held ≥ `EMPTY_AFTER_MINUTES` (default 10).
- `full`: `docks == 0 and is_returning` held ≥ `FULL_AFTER_MINUTES` (10).
- `draining`: `is_renting and bikes_then - bikes_now >= DRAIN_DROP_BIKES` (5), where `bikes_then` is the station's value as of `now - DRAIN_WINDOW_MINUTES` (30). Opens immediately (no hold).
- `stale`: `last_reported` is NULL or older than `STATION_STALE_MINUTES` (60). Opens immediately.
- `feed_stale` (station NULL): the poll's `feed_last_updated` older than `stale_after_minutes` (existing setting, 15).
- Close: an open alert closes after its condition has been false for `CLOSE_AFTER_CLEAR_MINUTES` (10); if the condition returns first, the clear timer resets. A station absent from the current poll closes all its alerts immediately. Acknowledging never closes.
- Validation: `DRAIN_WINDOW_MINUTES * 60 >= POLL_INTERVAL_SECONDS`; all minutes ≥ 1; `DRAIN_DROP_BIKES` ≥ 1.

**Schema** (`migrations/002_exceptions.sql`): the spec's `exceptions` table and partial unique index exactly as written in `docs/PLAN.md`, plus column `clear_since timestamptz` (when the condition last became false; NULL while true), plus:
```sql
CREATE TABLE station_conditions (     -- when each currently-true condition began
  station  integer NOT NULL REFERENCES stations(id),
  kind     text NOT NULL CHECK (kind IN ('empty','full')),
  since    timestamptz NOT NULL,
  PRIMARY KEY (station, kind)
);
```
`migrations/003_delivery_metrics.sql`:
```sql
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
```

**API shapes** (JSON, `/api` prefix). Public station id is the feed's `station_id` string.
- `GET /api/stations/live` → `{"polled_at": iso|null, "feed_last_updated": iso|null, "stations": [Station], "stale_after_minutes": int}` where `Station = {station_id, name, lat, lon, capacity, bikes, ebikes, docks, is_installed, is_renting, is_returning, last_reported, state}`. Only stations whose `station_latest.polled_at` equals the newest ok poll.
- `GET /api/stations/{station_id}/history?hours=6` → `{"station_id", "points": [{"t": iso, "bikes", "docks"}]}`; `hours` 1–6 (422 otherwise); first point is the value as of the window start; 404 unknown station.
- `GET /api/exceptions?status=open` → `{"exceptions": [Alert]}`, `Alert = {id, station_id|null, name|null, kind, severity, opened_at, acknowledged_at, note, reason}`, sorted as above. `status` only accepts `open`.
- `POST /api/exceptions/{id}/ack` body `{"note": str ≤ 500}` → the updated Alert; 404 unknown, 409 closed.
- `WS /api/ws`: server sends `{"type":"poll", "polled_at", "feed_last_updated", "stations":[Station], "stale_after_minutes", "exceptions":[Alert]}` after each poll, and `{"type":"ack", "exception": Alert}` after an acknowledge. Client sends `{"type":"rendered", "polled_at"}` after applying a poll message.
- `reason` text (server-built): `empty` → "0 bikes for {m} min while renting"; `full` → "0 open docks for {m} min while returning"; `draining` → "lost {drop} bikes in {window} min"; `stale` → "no report for {m} min" (or "never reported"); `feed_stale` → "feed not updated for {m} min". `{m}` = whole minutes since the condition began.

---

## File Structure

```
migrations/002_exceptions.sql, 003_delivery_metrics.sql
src/opsconsole/
  config.py          # + rule thresholds and api settings (modify)
  rules.py           # pure rule functions (new)
  alerts.py          # evaluate_alerts, acknowledge, open_alerts, reason_text (new)
  poller.py          # call evaluate_alerts + NOTIFY (modify)
  api/__init__.py
  api/app.py         # create_app(settings, pool) and routes (new)
  api/queries.py     # live_stations, station_history (new)
  api/live.py        # Hub (WebSocket clients), listen loop, metrics writes (new)
  __main__.py        # + `api` subcommand, report adds latency/freshness (modify)
  maintenance.py     # collection_report gains latency keys (modify)
tests/
  test_rules.py  test_alerts.py  test_poller.py (modify)  test_api.py  test_live.py  test_cli.py (modify)
web/
  package.json  vite.config.ts  tsconfig.json  index.html
  src/main.tsx  src/App.tsx            # tab bar + hash routes + footer
  src/api.ts                            # types + fetch helpers
  src/live.ts                           # applyMessage reducer + useLive hook (WS, reconnect)
  src/operator/OperatorView.tsx  CountStrip.tsx  StationMap.tsx  AlertList.tsx  StationDetail.tsx  Sparkline.tsx
  src/format.ts                         # ago(), sorting, filtering
  src/*.test.ts(x)
README.md  docs/data-notes.md  .github/workflows/ci.yml (modify)
```

---

### Task 1: Rule settings and pure rules

**Files:** Modify `src/opsconsole/config.py`; Create `src/opsconsole/rules.py`; Test `tests/test_rules.py`, `tests/test_config.py` (add)

**Interfaces:**
- Produces: Settings fields `empty_after_minutes: int = 10`, `full_after_minutes: int = 10`, `drain_drop_bikes: int = 5`, `drain_window_minutes: int = 30`, `station_stale_minutes: int = 60`, `close_after_clear_minutes: int = 10`, `api_host: str = "127.0.0.1"`, `api_port: int = 8000`, `cors_origins: str = "http://localhost:5173"` (comma-separated), validated per "Decisions".
- Produces in `rules.py`: `SEVERITY: dict[str, int]` (`{"feed_stale": 4, "empty": 3, "full": 3, "draining": 2, "stale": 1}`); frozen dataclass `StationView(station: int, bikes: int, docks: int, is_installed: bool | None, is_renting: bool | None, is_returning: bool | None, last_reported: datetime | None, bikes_then: int | None)`; `raw_conditions(v: StationView) -> set[str]` returning the subset of `{"empty","full"}` true right now (ignores hold time); `instant_alerts(v: StationView, now: datetime, s: Settings) -> set[str]` returning the subset of `{"draining","stale"}`; `feed_is_stale(feed_last_updated: datetime | None, now: datetime, s: Settings) -> bool`. Uninstalled (`is_installed is False`) → both functions return `set()`.

- [ ] **Step 1: Write failing tests** — table-driven in `tests/test_rules.py`:
```python
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
S = Settings.from_env({"DATABASE_URL": "x"})
def v(**kw): return StationView(**{"station": 1, "bikes": 5, "docks": 5, "is_installed": True, "is_renting": True,
                                   "is_returning": True, "last_reported": NOW, "bikes_then": 5} | kw)

def test_empty_needs_renting():  assert raw_conditions(v(bikes=0)) == {"empty"}; assert raw_conditions(v(bikes=0, is_renting=False)) == set()
def test_full_needs_returning(): assert raw_conditions(v(docks=0)) == {"full"}; assert raw_conditions(v(docks=0, is_returning=False)) == set()
def test_uninstalled_never_alerts():
    u = v(bikes=0, docks=0, is_installed=False, last_reported=None)
    assert raw_conditions(u) == set() and instant_alerts(u, NOW, S) == set()
def test_draining_threshold():
    assert "draining" in instant_alerts(v(bikes=3, bikes_then=8), NOW, S)
    assert "draining" not in instant_alerts(v(bikes=4, bikes_then=8), NOW, S)
    assert "draining" not in instant_alerts(v(bikes=3, bikes_then=None), NOW, S)
def test_stale():
    assert "stale" in instant_alerts(v(last_reported=NOW - timedelta(minutes=61)), NOW, S)
    assert "stale" in instant_alerts(v(last_reported=None), NOW, S)
    assert "stale" not in instant_alerts(v(last_reported=NOW - timedelta(minutes=59)), NOW, S)
def test_feed_is_stale():
    assert feed_is_stale(NOW - timedelta(minutes=16), NOW, S) and not feed_is_stale(NOW - timedelta(minutes=14), NOW, S)
    assert feed_is_stale(None, NOW, S)
```
Config tests: defaults equal the values above; `DRAIN_WINDOW_MINUTES=4` with `POLL_INTERVAL_SECONDS=300` → ConfigError naming `DRAIN_WINDOW_MINUTES`; `DRAIN_DROP_BIKES=0` → ConfigError.
- [ ] **Step 2: Run** `uv run pytest tests/test_rules.py tests/test_config.py -v` → FAIL (import error).
- [ ] **Step 3: Implement** the fields + validation and `rules.py`.
- [ ] **Step 4: Run** same command → PASS; full suite green.
- [ ] **Step 5: Commit** `feat: exception rule settings and pure rule functions`.

---

### Task 2: Exceptions schema

**Files:** Create `migrations/002_exceptions.sql`; Test `tests/test_migrate.py` (add)

**Interfaces:** Produces tables `exceptions` (spec columns + `clear_since`), index `exceptions_one_open`, and `station_conditions`, per "Decisions".

- [ ] **Step 1: Failing tests:**
```python
def test_exceptions_one_open_per_station_kind(db):  # second open (station, kind) row → UniqueViolation; after setting closed_at, a new open row is allowed
def test_feed_stale_requires_null_station(db):      # kind='feed_stale' with a station → CheckViolation; kind='empty' with NULL station → CheckViolation
def test_two_open_feed_stale_rejected(db):          # coalesce(station,0) makes a second open feed_stale a UniqueViolation
```
- [ ] **Step 2: Run** `TEST_DATABASE_URL=postgresql:///opsconsole_test uv run pytest tests/test_migrate.py -v` → FAIL.
- [ ] **Step 3: Write the migration** (spec DDL verbatim + additions).
- [ ] **Step 4: Run** → PASS. Also `DATABASE_URL=postgresql:///opsconsole_dev uv run python -m opsconsole migrate` prints `002_exceptions.sql`.
- [ ] **Step 5: Commit** `feat: exceptions and station_conditions schema`.

---

### Task 3: Alert evaluation and acknowledge

**Files:** Create `src/opsconsole/alerts.py`; Test `tests/test_alerts.py`

**Interfaces:**
- Consumes: Task 1 `rules.*`, Task 2 tables, Phase 0 `db.write_poll`, `db.record_poll`, conftest `db`, `st()`.
- Produces:
  - `@dataclass Alert(id: int, station_id: str | None, name: str | None, kind: str, severity: int, opened_at: datetime, acknowledged_at: datetime | None, note: str | None, reason: str)` with `to_json() -> dict` (ISO strings).
  - `evaluate_alerts(conn, *, polled_at: datetime, feed_last_updated: datetime | None, settings: Settings) -> AlertChanges` where `@dataclass AlertChanges(opened: int, closed: int)`. Does not commit.
  - `open_alerts(conn, *, now: datetime) -> list[Alert]` sorted severity desc, opened_at asc.
  - `acknowledge(conn, alert_id: int, note: str, *, now: datetime) -> Alert` raising `AlertNotFound` / `AlertClosed` (both subclass `LookupError`). Does not commit.
  - `reason_text(kind: str, *, minutes: int, drop: int | None, window: int) -> str` — exact strings from "Decisions".

Algorithm for `evaluate_alerts` (one call per poll, after `write_poll`):
1. Load `StationView`s for stations present in this poll (`station_latest.polled_at = polled_at`) with `bikes_then` = the as-of snapshot value at `polled_at - drain_window` (LATERAL like `maintenance.rollup_hourly`).
2. `station_conditions`: insert `(station, kind, polled_at)` for raw conditions newly true; delete rows whose condition is now false or whose station is absent.
3. Desired open set = {(station, kind) for empty/full whose `since <= polled_at - hold`} ∪ instant alerts ∪ {(NULL, 'feed_stale')} if stale.
4. For each desired: if no open row, insert (opened_at = polled_at, severity = SEVERITY[kind]); if open with `clear_since` set, reset it to NULL.
5. For each open row not desired: if its station is absent from this poll → close now; elif `clear_since` is NULL → set `clear_since = polled_at`; elif `clear_since <= polled_at - close_after_clear` → close (`closed_at = polled_at`).

- [ ] **Step 1: Failing tests** (helper `poll(db, t, statuses, feed=t)` = ensure + write_poll + record_poll + evaluate_alerts):
```python
def test_empty_opens_only_after_hold(db):       # bikes=0 at T, T+5 → no alert; T+10 → one open 'empty', opened_at == T+10
def test_draining_opens_immediately(db):        # bikes 8 at T-30, 3 at T → 'draining' open at T
def test_close_after_clear_with_reset(db):      # open empty; recovers T+15 (clear_since set), empty again T+20 (reset), recovers T+25, still open T+30, closed at T+35
def test_absent_station_closes_its_alerts(db):  # open alert for "b"; next poll omits "b" → closed at that poll; station_conditions has no "b" rows
def test_feed_stale_single_row(db):             # feed_last_updated 20 min old for two polls → exactly one open feed_stale (station NULL)
def test_ack_sets_note_but_stays_open(db):      # acknowledge → acknowledged_at, note set, closed_at NULL; open_alerts still lists it
def test_ack_unknown_and_closed_raise(db):      # AlertNotFound for 999; AlertClosed for a closed id
def test_open_alerts_order(db):                 # feed_stale, then empty (older first), then draining, then stale
def test_reason_text():                         # each kind's exact string
```
- [ ] **Step 2: Run** `... pytest tests/test_alerts.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; full suite green.
- [ ] **Step 5: Commit** `feat: evaluate exception alerts each poll and acknowledge`.

---

### Task 4: Poller integration and NOTIFY

**Files:** Modify `src/opsconsole/poller.py`; Test `tests/test_poller.py` (add)

**Interfaces:**
- Consumes: Task 3 `evaluate_alerts`.
- Produces: `poller.py` imports the module (`from opsconsole import alerts`) and calls `alerts.evaluate_alerts` (so tests can monkeypatch `opsconsole.poller.alerts.evaluate_alerts`). After `write_poll` and before `record_poll`, `run_once` calls it inside `with conn.transaction():` (a rule failure logs a WARNING and the poll stays ok), then executes `SELECT pg_notify('poll_done', %s)` with payload `json.dumps({"polled_at": polled_at.isoformat()})`. Channel name constant `POLL_CHANNEL = "poll_done"` in `poller.py`. The notification is delivered on commit.

- [ ] **Step 1: Failing tests:**
```python
def test_poll_sends_notify_on_commit(db, status_payload, info_payload):
    # open a second connection (autocommit) that LISTENs on poll_done; run_once; then listener.notifies(timeout=2) yields one Notify whose payload has polled_at == T0 iso
def test_failed_poll_sends_no_notify(db): ...      # bad payload → no notification within 0.5 s
def test_rule_error_does_not_fail_poll(db, status_payload, info_payload, monkeypatch):
    # monkeypatch poller.alerts.evaluate_alerts to run `select 1/0` on conn → rec.ok is True, station_latest has 3 rows
```
- [ ] **Step 2: Run** `... pytest tests/test_poller.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; full suite green.
- [ ] **Step 5: Commit** `feat: poller evaluates alerts and notifies listeners`.

---

### Task 5: REST API

**Files:** Modify `pyproject.toml` (deps), `src/opsconsole/__main__.py` (`api` subcommand); Create `src/opsconsole/api/__init__.py`, `api/app.py`, `api/queries.py`; Test `tests/test_api.py`

**Interfaces:**
- Consumes: Task 3 `open_alerts`, `acknowledge`, errors; Settings.
- Produces:
  - `create_app(settings: Settings, *, pool: psycopg_pool.ConnectionPool | None = None, start_listener: bool = True) -> FastAPI` (pool created from `settings.database_url` when None; CORS from `settings.cors_origins`).
  - `queries.live_stations(conn) -> dict` (the `/stations/live` body) and `queries.station_history(conn, station_id: str, hours: int, *, now: datetime) -> dict | None`.
  - CLI `python -m opsconsole api` runs uvicorn on `settings.api_host:api_port`.
  - The `state` of each live Station comes from its highest-severity open alert, else `inactive` if `is_installed is False`, else `ok`.

- [ ] **Step 1: Failing tests** (FastAPI `TestClient`, `create_app(..., start_listener=False)` with a pool on TEST_DATABASE_URL, seeded via Phase 0 helpers + `evaluate_alerts`):
```python
def test_live_empty_database(client):           # 200, polled_at None, stations []
def test_live_states(client, seeded):           # empty station has state "empty", uninstalled "inactive", others "ok"; fields per Station shape
def test_live_excludes_stations_absent_from_latest_poll(client, seeded)
def test_history_limits(client, seeded):        # hours=7 → 422; unknown station → 404; hours=6 → first point is as-of window start, then change points, ascending t
def test_exceptions_open_sorted(client, seeded) # status=closed → 422
def test_ack_flow(client, seeded):              # POST note → 200 with acknowledged_at and note; GET shows same; note of 501 chars → 422
def test_ack_unknown_and_closed(client, seeded) # 404 / 409 with {"detail": ...}
def test_cors_header(client):                   # Origin http://localhost:5173 → access-control-allow-origin echoed
```
- [ ] **Step 2: Run** `... pytest tests/test_api.py -v` → FAIL.
- [ ] **Step 3: Add deps** with `uv add fastapi "uvicorn[standard]" "psycopg[pool]"`; implement.
- [ ] **Step 4: Run** → PASS; full suite + ruff green.
- [ ] **Step 5: Commit** `feat: REST API for live stations, history and alerts`.

---

### Task 6: WebSocket, NOTIFY listener and delivery metrics

**Files:** Create `migrations/003_delivery_metrics.sql`, `src/opsconsole/api/live.py`; Modify `api/app.py`, `maintenance.py` (`collection_report`), `__main__.py`; Test `tests/test_live.py`, `tests/test_cli.py` (add)

**Interfaces:**
- Consumes: Task 5 app/queries, Task 3 `open_alerts`, Task 4 `POLL_CHANNEL`.
- Produces:
  - `class Hub` with `async add(ws)`, `remove(ws)`, `async broadcast(message: dict) -> int` (returns delivered count; a send that raises or exceeds 5 s removes that client and continues).
  - `async listen_loop(settings, hub, pool, *, stop: asyncio.Event, connect=psycopg.AsyncConnection.connect, retry_seconds: float = 5.0)` — LISTEN on `POLL_CHANNEL`; per notification: record `notified_at`, build the poll message (live_stations + open_alerts), broadcast, write a `delivery_metrics` row (freshness p50/p95 over live stations' `now - last_reported`). On connection error: log, wait `retry_seconds` (or until stop), reconnect.
  - WS `/api/ws` registers with the hub; incoming `{"type":"rendered","polled_at"}` inserts a `render_acks` row (`poll_to_render_ms = received_at - notified_at` of that poll; ignored if the poll is unknown). POST ack broadcasts `{"type":"ack","exception": Alert}`.
  - `collection_report` adds `poll_to_render_p95_ms`, `freshness_p50_s`, `freshness_p95_s` (over all rows; None when none).

- [ ] **Step 1: Failing tests:**
```python
def test_ws_receives_poll_message(db, ...):          # app with listener on; connect WS; run_once + commit; receive type "poll" within 3 s with stations and exceptions
def test_rendered_ack_records_latency(db, ...):     # send rendered for that poll → render_acks row with poll_to_render_ms >= 0
def test_ack_is_broadcast(...):                     # POST ack → WS receives type "ack" with the alert id
def test_broadcast_survives_dead_client():          # Hub with one fake ws whose send raises and one good → returns 1, dead removed
def test_listener_reconnects_after_connection_error(): # connect stub raises OperationalError once then returns a working conn → second attempt LISTENs; stop ends loop
def test_report_includes_latency_keys(db):          # collection_report has the three new keys
```
- [ ] **Step 2: Run** `... pytest tests/test_live.py -v` → FAIL.
- [ ] **Step 3: Implement** (migration, hub, loop started in FastAPI lifespan when `start_listener`).
- [ ] **Step 4: Run** → PASS; full suite + ruff green.
- [ ] **Step 5: Commit** `feat: push each poll over WebSocket and record delivery latency`.

---

### Task 7: Frontend scaffold and live data layer

**Files:** Create `web/` (package.json, vite.config.ts with `/api` proxy to `http://127.0.0.1:8000` including `ws: true`, tsconfig, index.html, `src/main.tsx`, `src/App.tsx`, `src/api.ts`, `src/live.ts`, `src/format.ts`); Test `web/src/live.test.ts`, `web/src/format.test.ts`, `web/src/App.test.tsx`

**Interfaces:**
- Consumes: Task 5/6 shapes.
- Produces:
  - `api.ts`: TS types `Station`, `Alert`, `LiveSnapshot`, `PollMessage`, `AckMessage`; `getLive()`, `getAlerts()`, `getHistory(stationId, hours=6)`, `postAck(id, note)`; base URL from `import.meta.env.VITE_API_BASE ?? ""`.
  - `live.ts`: pure `applyMessage(state: LiveState, msg: PollMessage | AckMessage): LiveState`; hook `useLive(): {state: LiveState, connected: boolean}` — initial REST load, then WS; on close, reconnect with backoff 1 s → 2 s → … capped 30 s; after applying a poll message, sends `{"type":"rendered","polled_at"}`.
  - `format.ts`: `ago(iso, now): string` ("just now", "3 min ago", "2 h ago"); `sortAlerts(alerts)`; `countByState(stations) -> Record<State, number>`.
  - `App.tsx`: tab bar (Rider · Operator · Planner) on hash routes `#/`, `#/operator`, `#/planner`; Rider and Planner render "In progress — coming in a later phase."; footer with the not-affiliated line verbatim.

- [ ] **Step 1: Install toolchain check** `node --version` (≥ 20) then `cd web && npm create vite@latest . -- --template react-ts` (or hand-write the same files) and `npm install` the approved packages only.
- [ ] **Step 2: Failing tests** (Vitest + jsdom):
```ts
test("applyMessage poll replaces stations and alerts and sets polledAt")
test("applyMessage ack updates the one alert in place")
test("ago formats minutes and hours")
test("sortAlerts: severity desc then openedAt asc")
test("countByState counts every state including ok and inactive")
test("App shows the Operator tab at #/operator and placeholders elsewhere; footer text present")
```
- [ ] **Step 3: Run** `cd web && npx vitest run` → FAIL.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run** `npx vitest run` → PASS; `npm run build` succeeds with no TS errors.
- [ ] **Step 6: Commit** `feat: web app scaffold, tabs and live data layer`.

---

### Task 8: Operator view

**Files:** Create `web/src/operator/{OperatorView,CountStrip,StationMap,AlertList,StationDetail,Sparkline}.tsx`; Test `web/src/operator/*.test.tsx`

**Interfaces:**
- Consumes: Task 7 `useLive`, `api.*`, `format.*`.
- Produces the layout-C screen:
  - **CountStrip:** tiles for `empty`, `full`, `draining`, `stale`, `ok` (and `inactive` muted) with counts from `countByState`; clicking a tile toggles a filter applied to map and list; header shows "updated {ago(polled_at)}" and a red "Feed not updating" banner when a `feed_stale` alert is open; "Waiting for first poll" when `polled_at` is null.
  - **StationMap:** MapLibre with style URL `import.meta.env.VITE_MAP_STYLE_URL ?? "https://tiles.openfreemap.org/styles/positron"` (UNVERIFIED free style; if it fails to load, fall back to a blank style with a solid background so dots still render); one GeoJSON circle layer colored by state (ok green, empty orange-red, full amber, draining orange, stale grey, inactive light grey), radius larger for alerting states; click selects the station; centered on NYC (`[-73.97, 40.73]`, zoom 11.5).
  - **AlertList:** ranked alerts; each row = kind pill, station name, minutes open; selecting a row (or a map dot with an alert) expands **StationDetail** in place.
  - **StationDetail:** reason text; counts (bikes / e-bikes / docks of capacity); `Sparkline` of the last 6 h bikes (SVG, scaled 0..capacity, endpoint dot); note textarea (≤ 500) and **Acknowledge** → `postAck`, then shows "Acknowledged {ago}" and the note; errors shown inline.
  - Selecting a station with no alert shows its counts and chart without the acknowledge controls.
- Colors: use semantic tokens, not hard-coded per component; must read in light and dark OS themes.

- [ ] **Step 1: Failing tests** (mock `api.ts`; MapLibre is mocked in jsdom):
```tsx
test("CountStrip shows counts and toggles a filter on click")
test("AlertList expands the selected alert with its reason and Acknowledge")
test("Acknowledge posts the note and shows acknowledged state; shows an error on 409")
test("Sparkline scales points to capacity and draws an endpoint")
test("Waiting for first poll when polledAt is null")
test("Feed not updating banner when a feed_stale alert is open")
```
- [ ] **Step 2: Run** `npx vitest run` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; `npm run build` OK.
- [ ] **Step 5: Manual check (live data):** with the Mac poller running against `opsconsole` and `DATABASE_URL=postgresql:///opsconsole uv run python -m opsconsole api` plus `cd web && npm run dev`, open `http://localhost:5173/#/operator`: dots render, counts sum to the live station count, clicking an alert expands it, Acknowledge works, and the next poll updates the page without refresh. Take one screenshot for the README.
- [ ] **Step 6: Commit** `feat: operator view with count strip, map and alert queue`.

---

### Task 9: Measurements, README and CI

**Files:** Modify `README.md`, `docs/data-notes.md`, `.github/workflows/ci.yml`

**Interfaces:** Consumes everything above.

- [ ] **Step 1: CI:** add a `web` job (Node 20: `npm ci`, `npx vitest run`, `npm run build` in `web/`); keep the Python job.
- [ ] **Step 2: Measure:** keep the poller, API and one browser tab on `#/operator` running for at least 2 hours, then `DATABASE_URL=postgresql:///opsconsole uv run python -m opsconsole report`. Record in `docs/data-notes.md` under "Phase 1 measurements (local)": polls, rows per poll, ingest duration p50, change_ratio, `poll_to_render_p95_ms`, `freshness_p50_s`/`p95_s`, and the conditions (Mac, 300 s interval, 1 client).
- [ ] **Step 3: README:** architecture diagram (Mermaid: feed → poller → Postgres → NOTIFY → API → WebSocket → browser), setup for a stranger (prereqs; `uv sync`; `createdb`; `migrate`; `poll`; `api`; `cd web && npm install && npm run dev`), "Tradeoffs and what breaks at 100×" (full-state broadcast per poll, one LISTEN process, single DB; what changes: diffs, pub/sub fan-out, partitioning), status table (Phase 0 done; Phase 1A operator view done; Rider/Planner/public launch in progress), the measured numbers with conditions and the words "near real-time", and the screenshot.
- [ ] **Step 4: Verify the spec's done-when** from a fresh clone in a temp dir: follow the README exactly; poller + API + web show live data and the queue; `uv run pytest` and `npx vitest run` pass.
- [ ] **Step 5: Commit** `docs: README with architecture, setup, tradeoffs and measured latency` (and `ci: run web tests and build` separately).
