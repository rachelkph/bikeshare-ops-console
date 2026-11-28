# Phase 0 Poller Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python service that polls the public bikeshare station feed on an interval, stores latest state and change-only history in PostgreSQL, logs every poll, rolls history into hourly summaries, and runs unattended on a free cloud server.

**Architecture:** One package `opsconsole` with small modules: `config` (env settings), `feed` (HTTP fetch + pure parsing), `db` (all SQL writes), `poller` (one poll cycle + forever loop), `maintenance` (hourly rollup, retention purge, staleness check, report), and a CLI in `__main__`. Schema is plain SQL migration files applied by a ~30-line runner. Deployment is systemd units on an Ubuntu VM.

**Tech Stack:** Python 3.12, httpx, psycopg 3, PostgreSQL 16, pytest, ruff, uv, systemd, GitHub Actions.

**Spec:** `docs/PLAN.md` (copied from `~/Downloads/PLAN (1).md` on 2026-11-23). Sections that apply: "Rules for Claude Code", "Data sources", "Schema", "Phase 0".

## Global Constraints

- Backend: Python. Database: PostgreSQL. Add Redis only if a measured need appears.
- Ask before adding a major dependency or changing the schema. Approved for this phase once the user approves this plan: runtime `httpx`, `psycopg[binary]`; dev `pytest`, `ruff`. Nothing else without asking.
- Small commits, one concern each. Every commit message ends with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- NEVER commit raw feed data or trip files to git. Test fixtures are small and synthetic.
- Make thresholds and intervals configuration, not constants.
- Descriptive User-Agent header naming the project and repo URL (no personal email). Never poll faster than the feed's ttl (60 s). Do not scrape the website.
- Do not store raw JSON.
- Project, repo and package names never contain "Citi Bike", "Lyft" or "Citigroup". README includes: "Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or Lyft."
- Never claim a feature is done in the README unless it works. Mark unfinished features "in progress".
- Real watched stations (home, work, commute times) never go in the repo.
- All stored times are UTC `timestamptz`. `polled_at` is our fetch time truncated to whole seconds.
- The `exceptions` table and rules are Phase 1, not this plan.

## Review Focus

1. **Duplicate station IDs in one payload** (the archive saw this in 2023): the poll must not fail on a primary-key violation; keep the last occurrence and count duplicates. Test: Task 3 `test_duplicate_station_ids_keep_last`.
2. **Feed returns 200 but stops updating:** `check-staleness` must fail when the newest successful poll's `feed_last_updated` is old, even though polls succeed. Test: Task 8 `test_stale_feed_detected_even_when_polls_succeed`.
3. **Purge deletes the row a station's current value depends on:** a station unchanged for 90+ days must keep its newest pre-cutoff snapshot, or rollups after the cutoff lose it. Test: Task 7 `test_purge_keeps_newest_row_before_cutoff`.
4. **Database unavailable mid-loop:** the loop logs, reconnects next cycle, and never exits. Test: Task 6 `test_run_forever_survives_cycle_errors`.
5. **Station info refresh fails while an unknown station appears:** the status poll is still written with a placeholder station. Test: Task 6 `test_info_failure_does_not_drop_poll`.

---

## File Structure

```
bikeshare-ops-console/
  pyproject.toml              # deps, ruff, pytest config
  .python-version             # 3.12
  .gitignore
  .env.example                # every setting, no secrets
  README.md                   # stub: purpose, not-affiliated line, status table
  .github/workflows/ci.yml    # ruff + pytest with a postgres service
  migrations/001_initial.sql  # stations, polls, station_latest, station_snapshots, station_hourly
  src/opsconsole/
    __init__.py
    __main__.py               # CLI: migrate | poll [--once] | maintain | check-staleness | report
    config.py                 # Settings.from_env
    feed.py                   # fetch_json, make_client, parse_status, parse_info, dataclasses
    db.py                     # connect, ensure_stations, upsert_station_info, write_poll, record_poll, region_station_ids
    migrate.py                # apply_migrations
    poller.py                 # PollerState, run_once, run_forever
    maintenance.py            # rollup_hourly, purge_snapshots, run_maintenance, check_staleness, collection_report
  tests/
    conftest.py               # db fixture (fresh schema per test), feed fixture loader
    fixtures/station_status_small.json
    fixtures/station_information_small.json
    test_config.py  test_migrate.py  test_feed_parse.py  test_feed_fetch.py
    test_db.py  test_poller.py  test_maintenance.py  test_cli.py
  deploy/
    opsconsole-poller.service
    opsconsole-maintain.service  opsconsole-maintain.timer
    opsconsole-staleness.service opsconsole-staleness.timer
    backup.sh  opsconsole-backup.service  opsconsole-backup.timer
  docs/
    PLAN.md
    data-notes.md             # verified feed facts; day-one measurements
    deploy.md                 # server runbook
```

---

### Task 1: Repo, toolchain and settings

**Files:**
- Create: `pyproject.toml`, `.python-version`, `.gitignore`, `.env.example`, `README.md`, `.github/workflows/ci.yml`, `docs/data-notes.md`, `src/opsconsole/__init__.py`, `src/opsconsole/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `ConfigError(Exception)`; frozen dataclass `Settings` with fields `database_url: str`, `poll_interval_seconds: int = 300`, `retention_days: int = 90`, `region_id: str | None = None`, `status_url: str = "https://gbfs.citibikenyc.com/gbfs/en/station_status.json"`, `info_url: str = "https://gbfs.citibikenyc.com/gbfs/en/station_information.json"`, `user_agent: str = "bikeshare-ops-console/0.1 (+https://github.com/<username>/bikeshare-ops-console)"`, `http_timeout_seconds: float = 20.0`, `max_retries: int = 3`, `info_refresh_hours: int = 24`, `stale_after_minutes: int = 15`, `heartbeat_url: str | None = None`; classmethod `Settings.from_env(env: Mapping[str, str] = os.environ) -> Settings`. Env names are the field names upper-cased. Empty strings mean unset.

- [ ] **Step 1: Install toolchain (macOS dev machine)**

Run: `brew install uv postgresql@16 && brew services start postgresql@16 && uv python install 3.12`
Then: `createdb opsconsole_dev && createdb opsconsole_test`
Expected: `psql -d opsconsole_test -c 'select 1'` prints `1`.

- [ ] **Step 2: `git init`, write `pyproject.toml` (src layout, deps from Global Constraints, `[tool.pytest.ini_options] markers = ["db: needs TEST_DATABASE_URL"]`), `.python-version`, `.gitignore`**

`.gitignore` must include: `.env`, `data/`, `*.parquet`, `*.csv`, `*.zip`, `watchlist*.json`, `.venv/`, `__pycache__/`, `backups/`.
Run: `uv sync`
Expected: exits 0, creates `uv.lock`.

- [ ] **Step 3: Write the failing tests**

```python
from opsconsole.config import Settings, ConfigError
import pytest

BASE = {"DATABASE_URL": "postgresql://localhost/x"}

def test_defaults():
    s = Settings.from_env(BASE)
    assert s.poll_interval_seconds == 300
    assert s.retention_days == 90
    assert s.region_id is None
    assert s.stale_after_minutes == 15
    assert s.status_url == "https://gbfs.citibikenyc.com/gbfs/en/station_status.json"

def test_missing_database_url_raises():
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        Settings.from_env({})

def test_interval_below_feed_ttl_rejected():
    with pytest.raises(ConfigError, match="60"):
        Settings.from_env({**BASE, "POLL_INTERVAL_SECONDS": "30"})

def test_overrides_and_empty_strings():
    s = Settings.from_env({**BASE, "RETENTION_DAYS": "30", "REGION_ID": "", "POLL_INTERVAL_SECONDS": "60"})
    assert s.retention_days == 30 and s.region_id is None and s.poll_interval_seconds == 60

def test_default_user_agent_has_no_email():
    assert "@" not in Settings.from_env(BASE).user_agent
```

- [ ] **Step 4: Run to verify failure** — `uv run pytest tests/test_config.py -v` → FAIL, `ModuleNotFoundError: opsconsole.config`.

- [ ] **Step 5: Implement `Settings.from_env` in `src/opsconsole/config.py`.** Non-numeric ints raise `ConfigError` naming the variable.

- [ ] **Step 6: Run to verify pass** — `uv run pytest tests/test_config.py -v` → 5 passed.

- [ ] **Step 7: Write `.env.example` (every setting, placeholder values), `README.md` stub (one-paragraph purpose, the not-affiliated line verbatim, status table with every phase "in progress" or "not started"), `docs/data-notes.md` (copy the "Live fetch results (Nov 23, 2026)" facts from the spec, plus an empty "Day-one measurements" heading), and `.github/workflows/ci.yml` (Ubuntu, `postgres:16` service, `uv sync`, `uv run ruff check .`, `uv run pytest` with `TEST_DATABASE_URL` set).**

Run: `uv run ruff check .` → `All checks passed!`

- [ ] **Step 8: Commit** — `git add -A && git commit -m "chore: scaffold project and settings"` (with trailer).

---

### Task 2: Schema and migration runner

**Files:**
- Create: `migrations/001_initial.sql`, `src/opsconsole/migrate.py`, `src/opsconsole/db.py` (only `connect` in this task), `tests/conftest.py`
- Test: `tests/test_migrate.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `db.connect(url: str) -> psycopg.Connection` (autocommit off, `TimeZone` set to `UTC`); `migrate.apply_migrations(conn, directory: Path = <repo>/migrations) -> list[str]` returning filenames applied this run, recording each in table `schema_migrations(filename text primary key, applied_at timestamptz default now())`, each file in its own transaction; pytest fixture `db` in `conftest.py` that connects to `TEST_DATABASE_URL`, runs `DROP SCHEMA public CASCADE; CREATE SCHEMA public;`, applies migrations, yields the connection, and skips the test if `TEST_DATABASE_URL` is unset locally (CI always sets it).

`001_initial.sql` is the spec's revised schema for `stations`, `polls`, `station_latest`, `station_snapshots` (with the BRIN index) and `station_hourly`, copied exactly. Omit `exceptions` (Phase 1).

- [ ] **Step 1: Write the failing tests**

```python
import pytest, psycopg
from opsconsole.migrate import apply_migrations
pytestmark = pytest.mark.db

def tables(conn):
    rows = conn.execute("select tablename from pg_tables where schemaname='public'").fetchall()
    return {r[0] for r in rows}

def test_migrate_creates_tables(db):
    assert {"stations", "polls", "station_latest", "station_snapshots",
            "station_hourly", "schema_migrations"} <= tables(db)

def test_migrate_is_idempotent(db):
    assert apply_migrations(db) == []

def test_snapshot_primary_key_rejects_duplicate(db):
    sid = db.execute("insert into stations (station_id) values ('a') returning id").fetchone()[0]
    sql = "insert into station_snapshots (station, polled_at, bikes, docks) values (%s, '2026-11-23T12:00Z', 1, 1)"
    db.execute(sql, (sid,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(sql, (sid,))
```

- [ ] **Step 2: Run to verify failure** — `TEST_DATABASE_URL=postgresql:///opsconsole_test uv run pytest tests/test_migrate.py -v` → FAIL (import error).

- [ ] **Step 3: Write `001_initial.sql`, implement `apply_migrations` (sorted `*.sql`, skip already recorded) and `connect`, write `conftest.py`.**

- [ ] **Step 4: Run to verify pass** — same command → 3 passed.

- [ ] **Step 5: Commit** — `feat: initial schema and migration runner`.

---

### Task 3: Feed parsing

**Files:**
- Create: `src/opsconsole/feed.py` (parsing half), `tests/fixtures/station_status_small.json`, `tests/fixtures/station_information_small.json`
- Test: `tests/test_feed_parse.py`

**Interfaces:**
- Produces (frozen dataclasses in `feed.py`):
  - `StationStatus(station_id: str, legacy_id: str | None, bikes: int, ebikes: int | None, docks: int, bikes_disabled: int | None, docks_disabled: int | None, is_installed: bool | None, is_renting: bool | None, is_returning: bool | None, last_reported: datetime | None)`
  - `FeedStatus(last_updated: datetime, ttl: int | None, version: str | None, stations: list[StationStatus], skipped: int, duplicates: int)`
  - `StationInfo(station_id: str, legacy_id: str | None, name: str | None, short_name: str | None, lat: float | None, lon: float | None, capacity: int | None, region_id: str | None)`
  - `FeedInfo(last_updated: datetime, stations: list[StationInfo], skipped: int)`
  - `FeedShapeError(ValueError)`; `parse_status(payload: Mapping) -> FeedStatus`; `parse_info(payload: Mapping) -> FeedInfo`
- Rules: `bikes` = `num_bikes_available`, `docks` = `num_docks_available`; both plus `station_id` are required, else the station is skipped and counted. `is_*` accept 0/1 or booleans. `last_reported` before 2020-01-01 UTC becomes `None`. Duplicate `station_id`: keep the last occurrence. Missing `last_updated` or `data.stations` raises `FeedShapeError`.

Fixture `station_status_small.json` (synthetic, GBFS 1.1 shape): `last_updated` 1795466857, `ttl` 60, `version` "1.1", four stations: `s1` normal (is_installed 1, last_reported 1795466700); `s2` with `last_reported` 86350; `s3` with `is_installed` 0; `s4` missing `num_docks_available`. Fixture `station_information_small.json`: `s1`, `s2`, `s3` with names, lat/lon, capacity, `region_id` "71" for s1/s2 and "70" for s3.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_status_converts_types(status_payload):
    fs = parse_status(status_payload)
    s1 = next(s for s in fs.stations if s.station_id == "s1")
    assert s1.is_installed is True and isinstance(s1.bikes, int)
    assert s1.last_reported == datetime.fromtimestamp(1795466700, UTC)
    assert fs.ttl == 60 and fs.version == "1.1"

def test_epoch_last_reported_becomes_none(status_payload):
    assert next(s for s in parse_status(status_payload).stations if s.station_id == "s2").last_reported is None

def test_missing_required_field_skips_station(status_payload):
    fs = parse_status(status_payload)
    assert fs.skipped == 1 and "s4" not in {s.station_id for s in fs.stations}

def test_duplicate_station_ids_keep_last(status_payload):
    dup = dict(status_payload["data"]["stations"][0], num_bikes_available=9)
    status_payload["data"]["stations"].append(dup)
    fs = parse_status(status_payload)
    assert fs.duplicates == 1
    assert [s.bikes for s in fs.stations if s.station_id == "s1"] == [9]

def test_bad_shape_raises():
    with pytest.raises(FeedShapeError):
        parse_status({"last_updated": 1, "data": {}})

def test_parse_info(info_payload):
    fi = parse_info(info_payload)
    assert {s.station_id: s.region_id for s in fi.stations} == {"s1": "71", "s2": "71", "s3": "70"}
```

- [ ] **Step 2: Run to verify failure** — `uv run pytest tests/test_feed_parse.py -v` → FAIL (import error).
- [ ] **Step 3: Implement parsing in `feed.py`; add `status_payload` / `info_payload` fixtures (fresh deep copy per test) to `conftest.py`.**
- [ ] **Step 4: Run to verify pass** → 6 passed.
- [ ] **Step 5: Commit** — `feat: parse station status and information feeds`.

---

### Task 4: HTTP fetch with retry

**Files:**
- Modify: `src/opsconsole/feed.py`
- Test: `tests/test_feed_fetch.py`

**Interfaces:**
- Consumes: `Settings` (Task 1).
- Produces: `FetchError(Exception)`; `make_client(settings: Settings) -> httpx.Client` (sets `User-Agent`, timeout); `fetch_json(client: httpx.Client, url: str, *, max_retries: int, backoff_base: float = 1.0, sleep: Callable[[float], None] = time.sleep) -> dict`. Retries on timeouts, connection errors, 429 and 5xx with sleeps `backoff_base * 2**attempt` (1, 2, 4 s); no retry on other 4xx; invalid JSON raises `FetchError`. Total attempts = `max_retries + 1`.

- [ ] **Step 1: Write the failing tests** (use `httpx.MockTransport`; no network)

```python
def test_retries_then_succeeds():
    calls, sleeps = [], []
    def handler(req):
        calls.append(req)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json={"ok": 1})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_json(client, "https://x/f.json", max_retries=3, sleep=sleeps.append) == {"ok": 1}
    assert len(calls) == 2 and sleeps == [1.0]

def test_gives_up_after_max_retries():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=2, sleep=lambda s: None)

def test_no_retry_on_404():
    calls = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(404)))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=3, sleep=lambda s: None)
    assert len(calls) == 1

def test_invalid_json_raises():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=0)

def test_client_sends_user_agent():
    s = Settings.from_env({"DATABASE_URL": "postgresql://x"})
    assert make_client(s).headers["User-Agent"] == s.user_agent
```

- [ ] **Step 2: Run to verify failure** → FAIL (import error).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass** → 5 passed.
- [ ] **Step 5: Commit** — `feat: fetch feeds with timeouts and backoff`.

---

### Task 5: Database writes

**Files:**
- Modify: `src/opsconsole/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: `connect` (Task 2), `StationStatus`, `StationInfo` (Task 3).
- Produces:
  - `ensure_stations(conn, stations: Iterable[tuple[str, str | None]]) -> tuple[dict[str, int], set[str]]` — input `(station_id, legacy_id)`; inserts placeholders `ON CONFLICT DO NOTHING`; returns `station_id -> id` for all inputs and the set of IDs newly inserted.
  - `upsert_station_info(conn, infos: Sequence[StationInfo]) -> int` — upsert by `station_id`, sets `updated_at = now()`; returns rows touched.
  - `write_poll(conn, polled_at: datetime, statuses: Sequence[StationStatus], ids: Mapping[str, int]) -> int` — returns snapshot rows inserted.
  - `@dataclass PollRecord(polled_at: datetime, ok: bool, feed_last_updated: datetime | None = None, stations_seen: int | None = None, rows_inserted: int | None = None, duration_ms: int | None = None, error: str | None = None)` and `record_poll(conn, rec: PollRecord) -> None`.
  - `region_station_ids(conn, region_id: str) -> set[str]`.
  - None of these commit; the caller owns the transaction.

`write_poll` algorithm (compare against `station_latest` **before** overwriting it):

```sql
CREATE TEMP TABLE incoming (LIKE station_latest) ON COMMIT DROP;
-- COPY all statuses into incoming (station = ids[station_id], polled_at = polled_at)
INSERT INTO station_snapshots (station, polled_at, last_reported, bikes, ebikes, docks,
       bikes_disabled, docks_disabled, is_installed, is_renting, is_returning)
SELECT i.* FROM incoming i LEFT JOIN station_latest l USING (station)
WHERE l.station IS NULL
   OR (i.bikes, i.ebikes, i.docks, i.bikes_disabled, i.docks_disabled,
       i.is_installed, i.is_renting, i.is_returning)
      IS DISTINCT FROM
      (l.bikes, l.ebikes, l.docks, l.bikes_disabled, l.docks_disabled,
       l.is_installed, l.is_renting, l.is_returning);
-- rowcount of the insert above is the return value
INSERT INTO station_latest SELECT * FROM incoming
ON CONFLICT (station) DO UPDATE SET <every column> = EXCLUDED.<column>;
```

(`last_reported` is deliberately not in the comparison; it changes every ~2 minutes.)

- [ ] **Step 1: Write the failing tests** (add helper `st(sid, bikes=5, docks=5, last=None, installed=True, renting=True, returning=True) -> StationStatus` to `conftest.py`, other fields `None`; Tasks 6-7 reuse it)

```python
pytestmark = pytest.mark.db
T0 = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
T1 = T0 + timedelta(minutes=5)

def test_ensure_stations_reports_new_once(db):
    ids, new = ensure_stations(db, [("a", None), ("b", "42")])
    assert set(ids) == {"a", "b"} and new == {"a", "b"}
    assert ensure_stations(db, [("a", None)])[1] == set()

def test_first_poll_inserts_every_station(db):
    ids, _ = ensure_stations(db, [("a", None), ("b", None)])
    assert write_poll(db, T0, [st("a"), st("b")], ids) == 2

def test_unchanged_values_insert_nothing_but_update_latest(db):
    ids, _ = ensure_stations(db, [("a", None)])
    write_poll(db, T0, [st("a")], ids)
    assert write_poll(db, T1, [st("a", last=T1)], ids) == 0
    assert db.execute("select polled_at from station_latest").fetchone()[0] == T1

def test_changed_count_inserts_one_row(db):
    ids, _ = ensure_stations(db, [("a", None), ("b", None)])
    write_poll(db, T0, [st("a"), st("b")], ids)
    assert write_poll(db, T1, [st("a", bikes=0), st("b")], ids) == 1

def test_info_fills_placeholder(db):
    ensure_stations(db, [("a", None)])
    upsert_station_info(db, [StationInfo("a", None, "Main St", None, 40.7, -74.0, 20, "71")])
    assert db.execute("select name, region_id from stations where station_id='a'").fetchone() == ("Main St", "71")

def test_record_poll_roundtrip(db):
    record_poll(db, PollRecord(polled_at=T0, ok=False, error="boom"))
    assert db.execute("select ok, error from polls").fetchone() == (False, "boom")
```

- [ ] **Step 2: Run to verify failure** → FAIL (import error).
- [ ] **Step 3: Implement** (use `cursor.copy()` for the temp-table load).
- [ ] **Step 4: Run to verify pass** → 6 passed.
- [ ] **Step 5: Commit** — `feat: change-only snapshot writes and poll log`.

---

### Task 6: Poll cycle and loop

**Files:**
- Create: `src/opsconsole/poller.py`
- Test: `tests/test_poller.py`

**Interfaces:**
- Consumes: Tasks 1, 3, 4, 5.
- Produces:
  - `@dataclass PollerState(last_info_refresh: datetime | None = None)`
  - `run_once(conn, client: httpx.Client, settings: Settings, state: PollerState, *, now: Callable[[], datetime] = utcnow, sleep=time.sleep) -> PollRecord`
  - `run_forever(settings: Settings, *, stop: threading.Event | None = None, cycle=run_once, connect=db.connect) -> None`

`run_once` order: `polled_at = now()` truncated to seconds → fetch + parse status → `ensure_stations` → refresh info if any new IDs **or** `state.last_info_refresh` is `None` or older than `info_refresh_hours` (fetch, parse, `upsert_station_info`, set `state.last_info_refresh`; any error here is logged as a warning and does not fail the poll) → if `region_id` set, keep only statuses in `region_station_ids` → `write_poll` → `record_poll(ok=True, ...)` → commit → if `heartbeat_url` set, GET it and ignore any error. On any other exception: rollback, log, then in a fresh transaction `record_poll(ok=False, error=f"{type(e).__name__}: {e}"[:500])` and commit; if that also fails, log it. Never raise. Log one INFO line per poll: stations seen, rows inserted, duplicates, skipped, feed last_updated, duration.

`run_forever`: connect (retry every `poll_interval_seconds` on failure), then loop: start = monotonic; call `cycle` inside `try/except Exception` (log, close connection, reconnect next tick); wait `max(0, interval - elapsed)` using `stop.wait()` so tests can stop it. Cycles never overlap.

- [ ] **Step 1: Write the failing tests** (test-local helpers: `feeds(status, info) -> httpx.Client` on a `MockTransport` that serves `status` at the status URL and `info` at the info URL, returning 500 for a payload of `None`; `feeds_counting(status, info) -> (client, hits)` where `hits()` returns how many info requests were made; `SETTINGS = Settings.from_env({"DATABASE_URL": "unused"})`; `T0` as in Task 5)

```python
def test_success_records_ok_poll(db, status_payload, info_payload):
    rec = run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: T0)
    assert rec.ok and rec.stations_seen == 3 and rec.rows_inserted == 3
    assert db.execute("select count(*) from polls where ok").fetchone()[0] == 1

def test_unknown_station_triggers_info_refresh(db, status_payload, info_payload):
    state = PollerState(last_info_refresh=T0)          # not due by time
    client, info_hits = feeds_counting(status_payload, info_payload)
    run_once(db, client, SETTINGS, state, now=lambda: T0)   # s1..s3 are new
    assert info_hits() == 1

def test_info_failure_does_not_drop_poll(db, status_payload):
    rec = run_once(db, feeds(status_payload, info=None), SETTINGS, PollerState(), now=lambda: T0, sleep=lambda s: None)
    assert rec.ok and db.execute("select count(*) from stations where name is null").fetchone()[0] == 3

def test_bad_payload_records_failed_poll(db):
    rec = run_once(db, feeds({"nope": 1}, {}), SETTINGS, PollerState(), now=lambda: T0)
    assert not rec.ok and "FeedShapeError" in rec.error
    assert db.execute("select ok from polls").fetchone() == (False,)

def test_region_filter(db, status_payload, info_payload):
    s = replace(SETTINGS, region_id="70")
    run_once(db, feeds(status_payload, info_payload), s, PollerState(), now=lambda: T0)
    assert db.execute("select count(*) from station_latest").fetchone()[0] == 1   # only s3

def test_info_refresh_due_after_interval(db, status_payload, info_payload):
    state = PollerState(last_info_refresh=T0 - timedelta(hours=25))
    client, info_hits = feeds_counting(status_payload, info_payload)
    ensure_stations(db, [("s1", None), ("s2", None), ("s3", None)]); db.commit()
    run_once(db, client, SETTINGS, state, now=lambda: T0)
    assert info_hits() == 1 and state.last_info_refresh == T0

def test_run_forever_survives_cycle_errors():
    stop, calls = threading.Event(), []
    def cycle(*a, **k):
        calls.append(1)
        if len(calls) == 1: raise psycopg.OperationalError("db down")
        stop.set()
    run_forever(replace(SETTINGS, poll_interval_seconds=60), stop=stop, cycle=cycle,
                connect=lambda url: MagicMock())
    assert len(calls) == 2
```

(For the last test, `run_forever` must not wait the full interval after an error when `stop` is set; using `stop.wait(timeout)` gives that. If waiting slows the test, pass a tiny interval via a private `_min_interval` override rather than weakening the 60-second config rule.)

- [ ] **Step 2: Run to verify failure** → FAIL (import error).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass** → 7 passed.
- [ ] **Step 5: Commit** — `feat: poll cycle and supervised loop`.

---

### Task 7: Hourly rollup and retention

**Files:**
- Create: `src/opsconsole/maintenance.py`
- Test: `tests/test_maintenance.py`

**Interfaces:**
- Consumes: schema (Task 2), `write_poll`, `record_poll` (Task 5) for test setup.
- Produces:
  - `rollup_hourly(conn, *, start: datetime, end: datetime, interval_seconds: int) -> int` — upserts `station_hourly` for whole UTC hours in `[start, end)`; idempotent.
  - `purge_snapshots(conn, *, cutoff: datetime) -> int` — deletes snapshots with `polled_at < cutoff` **except** each station's newest row before the cutoff.
  - `run_maintenance(conn, settings: Settings, now: datetime) -> tuple[int, int]` — rollup the 48 completed hours before `now`, then purge with `cutoff = now - retention_days`, then commit.

Rollup algorithm: sample each station's state at every successful poll, weight each poll by the time until the next successful poll capped at `2 * interval_seconds` (a poll with no later successful poll gets `interval_seconds`), and attribute the weight to the poll's hour. Skip samples where `is_installed` is false.

```sql
WITH p AS (
  SELECT polled_at,
         LEAST(COALESCE(EXTRACT(EPOCH FROM LEAD(polled_at) OVER (ORDER BY polled_at) - polled_at),
                        %(iv)s), 2 * %(iv)s) AS w
  FROM polls WHERE ok AND polled_at >= %(start)s          -- no end bound here, so the
)                                                          -- last in-range poll sees its real next poll
, pr AS (SELECT * FROM p WHERE polled_at < %(end)s)
SELECT s.id, date_trunc('hour', p.polled_at) AS hour,
       SUM(x.bikes * p.w) / SUM(p.w), MIN(x.bikes), SUM(x.docks * p.w) / SUM(p.w), MIN(x.docks),
       ROUND(SUM(p.w) FILTER (WHERE x.bikes = 0 AND x.is_renting) / 60),
       ROUND(SUM(p.w) FILTER (WHERE x.docks = 0 AND x.is_returning) / 60),
       LEAST(60, ROUND(SUM(p.w) / 60))
FROM pr p CROSS JOIN stations s
JOIN LATERAL (SELECT * FROM station_snapshots z
              WHERE z.station = s.id AND z.polled_at <= p.polled_at
              ORDER BY z.polled_at DESC LIMIT 1) x ON true
WHERE x.is_installed IS DISTINCT FROM false
GROUP BY 1, 2
-- INSERT ... ON CONFLICT (station, hour) DO UPDATE
```

Cap `minutes_empty` and `minutes_full` at 60 as well.

- [ ] **Step 1: Write the failing tests** (helper `poll_at(db, t, statuses)` = ensure + write_poll + record_poll ok)

```python
pytestmark = pytest.mark.db
H = datetime(2026, 11, 23, 13, 0, tzinfo=UTC)

def test_full_hour_empty(db):
    for k in range(12):
        poll_at(db, H + timedelta(minutes=5 * k), [st("a", bikes=0, renting=True)])
    poll_at(db, H + timedelta(hours=1), [st("a", bikes=0, renting=True)])
    rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    row = hourly(db, "a", H)
    assert row.minutes_empty == 60 and row.minutes_observed == 60 and row.min_bikes == 0

def test_gap_reduces_minutes_observed(db):
    for k in range(6):
        poll_at(db, H + timedelta(minutes=5 * k), [st("a")])
    poll_at(db, H + timedelta(minutes=90), [st("a")])
    rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    assert hourly(db, "a", H).minutes_observed == 35     # 5 x 300 s + one gap capped at 600 s

def test_uninstalled_station_not_rolled_up(db):
    poll_at(db, H, [st("a", installed=False)])
    rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    assert hourly(db, "a", H) is None

def test_rollup_is_idempotent(db):
    poll_at(db, H, [st("a")])
    for _ in range(2):
        rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    assert db.execute("select count(*) from station_hourly").fetchone()[0] == 1

def test_purge_keeps_newest_row_before_cutoff(db):
    poll_at(db, H - timedelta(days=100), [st("a", bikes=1)])
    poll_at(db, H - timedelta(days=95), [st("a", bikes=2)])
    assert purge_snapshots(db, cutoff=H - timedelta(days=90)) == 1
    assert db.execute("select bikes from station_snapshots").fetchall() == [(2,)]
```

- [ ] **Step 2: Run to verify failure** → FAIL (import error).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass** → 5 passed.
- [ ] **Step 5: Commit** — `feat: hourly rollup and retention purge`.

---

### Task 8: Staleness check, report and CLI

**Files:**
- Modify: `src/opsconsole/maintenance.py`
- Create: `src/opsconsole/__main__.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `@dataclass StalenessResult(ok: bool, message: str)`; `check_staleness(conn, now: datetime, stale_after_minutes: int) -> StalenessResult` — not ok if there is no successful poll, the newest successful poll is older than the threshold, or that poll's `feed_last_updated` is older than the threshold. Message names which.
  - `collection_report(conn) -> dict` with keys `snapshots`, `first_polled_at`, `last_polled_at`, `polls_ok`, `polls_failed`, `candidate_rows` (sum of `stations_seen` over ok polls), `change_ratio` (`sum(rows_inserted) / candidate_rows`, or `None`).
  - `main(argv: list[str] | None = None) -> int` with subcommands `migrate`, `poll [--once]`, `maintain`, `check-staleness`, `report`. Settings from env. Exit code 0 on success; `check-staleness` returns 1 when stale and prints the message. `report` prints one `key: value` line per report key.

- [ ] **Step 1: Write the failing tests**

```python
pytestmark = pytest.mark.db
NOW = datetime(2026, 11, 23, 14, 0, tzinfo=UTC)

def test_no_polls_is_stale(db):
    assert not check_staleness(db, NOW, 15).ok

def test_recent_poll_is_fresh(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=5), True, feed_last_updated=NOW - timedelta(minutes=6)))
    assert check_staleness(db, NOW, 15).ok

def test_old_poll_is_stale(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=20), True, feed_last_updated=NOW - timedelta(minutes=21)))
    assert not check_staleness(db, NOW, 15).ok

def test_stale_feed_detected_even_when_polls_succeed(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=1), True, feed_last_updated=NOW - timedelta(minutes=30)))
    r = check_staleness(db, NOW, 15)
    assert not r.ok and "feed" in r.message

def test_report_change_ratio(db):
    record_poll(db, PollRecord(NOW, True, stations_seen=100, rows_inserted=25))
    assert collection_report(db)["change_ratio"] == 0.25

def test_cli_check_staleness_exit_code(db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    db.commit()
    assert main(["check-staleness"]) == 1
```

- [ ] **Step 2: Run to verify failure** → FAIL (import error).
- [ ] **Step 3: Implement.** Configure logging once in `main` (`%(asctime)s %(levelname)s %(name)s %(message)s`, level from `LOG_LEVEL`, default INFO).
- [ ] **Step 4: Run all tests** — `TEST_DATABASE_URL=postgresql:///opsconsole_test uv run pytest -v` → all passed; `uv run ruff check .` → clean.
- [ ] **Step 5: Local smoke test against the real feed (one request).**

Run: `DATABASE_URL=postgresql:///opsconsole_dev uv run python -m opsconsole migrate && DATABASE_URL=postgresql:///opsconsole_dev uv run python -m opsconsole poll --once && DATABASE_URL=postgresql:///opsconsole_dev uv run python -m opsconsole report`
Expected: the poll log line shows about 2,500 stations seen; `report` shows `polls_ok: 1`, `snapshots` equal to stations seen.
- [ ] **Step 6: Commit** — `feat: staleness check, collection report and CLI`.

---

### Task 9: Deployment files and runbook

**Files:**
- Create: everything under `deploy/`, `docs/deploy.md`

**Interfaces:**
- Consumes: CLI from Task 8.
- Produces: units that run as user `opsconsole` from `/opt/opsconsole`, reading `/etc/opsconsole.env` (mode 600):
  - `opsconsole-poller.service`: `ExecStart=/opt/opsconsole/.venv/bin/python -m opsconsole poll`, `Restart=always`, `RestartSec=10`.
  - `opsconsole-maintain.timer`: daily `OnCalendar=*-*-* 09:15:00 UTC`, `Persistent=true`.
  - `opsconsole-staleness.timer`: every 5 minutes. Its service runs `check-staleness`; a failure shows in `systemctl --failed` and the journal. Optional `HEARTBEAT_URL` (a dead-man's-switch service that emails when pings stop) is the actual alert; picking a provider is a user decision, flagged in `deploy.md`.
  - `backup.sh` + timer: nightly `pg_dump -Fc` to `/var/backups/opsconsole/`, keep 7 days, then run `$BACKUP_UPLOAD_CMD` if set (off-server copy; the tool is a user decision, flagged in `deploy.md`).

`docs/deploy.md` covers, in order: create the free-tier VM (Ubuntu 24.04) and note the spec's UNVERIFIED items to check at signup (free shapes, ARM capacity, idle-instance reclamation and what prevents it); install `postgresql-16` and `uv`; create the database and `opsconsole` user; clone to `/opt/opsconsole`, `uv sync --frozen`; write `/etc/opsconsole.env`; `python -m opsconsole migrate`; install and enable units; how to read logs (`journalctl -u opsconsole-poller -f`); how to restore a backup.

- [ ] **Step 1: Write the files.**
- [ ] **Step 2: Verify unit syntax** — on the server (or any Linux box): `systemd-analyze verify deploy/*.service deploy/*.timer` → no errors. On macOS, skip and note it for Task 10.
- [ ] **Step 3: Verify backup script** — `bash -n deploy/backup.sh` → no output.
- [ ] **Step 4: Commit** — `ops: systemd units, backups and deploy runbook`.

---

### Task 10: Deploy and 24-hour soak (Phase 0 done criteria)

**Files:**
- Modify: `docs/data-notes.md`, `README.md`

No new code. This task is the spec's Phase 0 "Done when".

- [ ] **Step 1: Follow `docs/deploy.md` on the free-tier VM.** Expected: `systemctl status opsconsole-poller` shows active; the journal shows one poll line every 5 minutes.
- [ ] **Step 2: Reboot the VM once.** Expected: the poller comes back on its own and `report` shows at most one missed interval around the reboot.
- [ ] **Step 3: Wait 24 hours, then run `python -m opsconsole report` and `check-staleness`.** Expected: `polls_failed` explained by the journal (or 0), about 288 ok polls, `check-staleness` exit 0, and `select count(*), min(polled_at), max(polled_at) from station_snapshots` consistent with the report.
- [ ] **Step 4: Run `python -m opsconsole maintain` by hand once.** Expected: `station_hourly` has rows for each completed hour with `minutes_observed` near 60.
- [ ] **Step 5: Record in `docs/data-notes.md`:** the measured `change_ratio`, stored rows and on-disk size per day (`select pg_total_relation_size('station_snapshots')`), and the decision on moving `POLL_INTERVAL_SECONDS` to 60 (estimate 90-day size at 60 s from the measured ratio; switch only if it fits the VM's disk with room to spare).
- [ ] **Step 6: Update the README status table:** Phase 0 "done", with the 24-hour numbers; everything else unchanged.
- [ ] **Step 7: Commit** — `docs: phase 0 soak results`.
