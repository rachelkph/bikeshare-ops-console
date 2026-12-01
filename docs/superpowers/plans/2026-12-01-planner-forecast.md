# Planner Run-Out Forecast Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every poll, predict which in-service stations will run out of bikes or docks in the next 30 minutes. Show them on the Planner tab (layout A) next to an honest track record of how often past warnings came true and how many run-outs were missed.

**Architecture:** On the Mac, DuckDB turns the 2-minute history into a compact per-station **change profile**. A profile row holds, for one station × day type × 15-minute local time slot, the empirical P(the next-30-minute drop ≥ k) for bikes and for docks. The same Mac pipeline produces a backtest summary. A loader CLI copies both into new Postgres tables on the server. After each poll, the poller turns `station_latest` + the profile into warnings and stores them. The 5-minute staleness job scores warnings whose window has ended against `station_snapshots`. The API serves the current warnings and the 7-day track record (backtest until live data covers 7 days), and the Planner tab renders them.

**Tech Stack:** Python 3.12, psycopg 3, FastAPI; **DuckDB** (new, free, Mac-only via a `forecast` uv dependency group, never installed on the server); React 18 + TS + MapLibre 6.20, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-01-planner-forecast-design.md`

## Global Constraints

- **Budget:** $0. The only new library is `duckdb`, in `[dependency-groups] forecast`. Nothing new is added to `[project] dependencies` or to `web/package.json`.
- **Definitions (spec):**
  - **Run out** = the station *touches* `bikes == 0` (kind `bikes`) or `docks == 0` (kind `docks`) at any 5-minute poll in `(t, t+30 min]`.
  - **Eligibility matches `rules.raw_conditions`:**
    - `bikes` needs `is_installed is not False and is_renting`;
    - `docks` needs `is_installed is not False and is_returning`.
  - Stations already at 0 for that kind are never forecast.
- **Horizon:** `HORIZON_MINUTES = 30`. Slots are 15-minute buckets of **America/New_York local time**: `slot = local.hour*4 + local.minute//15`, range 0–95. `day_type = 0` Mon–Fri and `1` Sat/Sun. Holidays are ignored.
- **Profile arrays:** `bikes_drop_ge` / `docks_drop_ge` are `real[15]`. Element `k-1` = P(drop over the next 30 min ≥ k) for k = 1..15. A current count > 15 uses element 14. Buckets with fewer than `MIN_SAMPLES = 20` observations are not written.
- **Training window:** 2025-06-01 → 2026-04-30 local. **Threshold selection window:** 2026-05-01 → 2026-05-31. **Test window:** 2026-06-01 → 2026-09-27. Never tune on the test window. The 2023/2024 files are not used; state that in the backtest doc.
- **Track record:**
  - **hit rate** = scored warnings that came true ÷ scored warnings;
  - **miss rate** = run-out events with no warning for that station+kind in the 30 min before ÷ scored run-out events;
  - **unscored** counts are shown, never dropped.
  - The card shows `source: "backtest"` until the oldest scored live warning is ≥ 7 days old, then `"live"`.
- **UI copy (exact):**
  - panel title "Likely to run out", subtitle "next 30 min";
  - group headers "Out of bikes" / "Out of docks";
  - track-record title "Track record";
  - backtest label "Tested on past data (Jun–Sep 2026)";
  - live label "Last 7 days";
  - already-empty note "Stations that are already empty or full are on the Operator tab."
  - No "AI" or "machine learning" wording unless an ML model is actually shipped.
- **Server limits:** forecast tables + 30 days of warnings must stay under 300 MB. Prediction work per poll must stay under 2 s on the E2.1.Micro. The poller must never fail a poll because of forecasting (savepoint + log, like alerts).
- The existing look applies: green healthy dots, red = out of bikes, amber = out of docks, Figtree, light/dark, the not-affiliated footer.
- Tests: `TEST_DATABASE_URL=postgresql:///opsconsole_test uv run pytest`, `uv run ruff check .`, `cd web && npx vitest run && npm run build`. Commit after each task with the harness's Co-Authored-By trailer.
- Stop for the owner's OK before pushing to `main`, and before any server change that is hard to undo.

## Review Focus

1. **Profile not loaded yet** (empty forecast tables on a fresh deploy): polls still succeed, `/api/forecast` returns `status: "no_profile"` with no items, and the Planner says "Forecast data hasn't been loaded yet." Tests: Task 4 `test_predict_without_profile_is_noop`, Task 6 `test_forecast_no_profile`, Task 7 `shows no-profile message`.
2. **Station with no profile bucket** (new station, or a sparse slot): no warning, no crash, and the count is returned. Test: Task 4 `test_station_without_bucket_skipped`.
3. **Poll gap or stale station inside a window:** the warning is `unscored`, never `hit` or `false_alarm`. The same applies to run-out events. Test: Task 5 `test_gap_in_window_is_unscored`.
4. **Backtest (SQL) and live (Python) disagree** about the same input: a parity test feeds one synthetic history through both. Test: Task 3 `test_sql_and_python_agree`.
5. **Time zone and DST:** slots use New York local time. 2026-03-08 and 2026-11-01 boundaries map correctly. Test: Task 1 `test_slot_uses_new_york_local_time`.

---

## File Structure

```
src/opsconsole/forecast/__init__.py
src/opsconsole/forecast/model.py      # pure: slot/day_type, probability, ETA, reason text, Risk
src/opsconsole/forecast/store.py      # DB: load profile CSV, predict+record, score, track record, purge
migrations/004_forecast.sql
scripts/forecast/build_profile.py     # Mac, DuckDB: parquet -> data/forecast/profile.csv
scripts/forecast/backtest.py          # Mac, DuckDB: threshold pick + test metrics -> data/forecast/backtest.json
scripts/forecast/sql.py               # shared DuckDB SQL builders (5-min grid, drops, outcomes)
docs/forecast-backtest.md             # committed results (Task 8)
tests/test_forecast_model.py, tests/test_forecast_store.py, tests/test_forecast_pipeline.py, tests/test_api.py
web/src/api.ts                        # + getForecast, getTrackRecord, types
web/src/planner/{PlannerView,ForecastList,TrackRecord}.tsx, planner/plannerModel.ts (+ tests)
web/src/operator/StationMap.tsx       # + optional `rings` prop
```

---

### Task 1: Forecast model (pure functions)

**Files:** Create `src/opsconsole/forecast/__init__.py`, `src/opsconsole/forecast/model.py`; Test `tests/test_forecast_model.py`

**Interfaces (produces):**
- `HORIZON_MINUTES = 30`, `MAX_K = 15`, `MIN_SAMPLES = 20`, `NY = ZoneInfo("America/New_York")`.
- `slot_of(t: datetime) -> tuple[int, int]` → `(day_type, slot)` in NY local time.
- `run_out_probability(current: int, drop_ge: Sequence[float]) -> float`:
  - `current <= 0` → 1.0;
  - otherwise `drop_ge[min(current, MAX_K) - 1]`.
- `eta_minutes(current: int, net_median: float) -> int`:
  - if `net_median < 0`: `30 * current / -net_median`, rounded to the nearest 5 and clamped to 5–30;
  - otherwise 30.
- `reason_text(kind: str, current: int, net_median: float, day_type: int, slot: int) -> str`:
  - e.g. `"3 bikes now, usually loses ~6 in the next 30 min on weekdays around 5:30 pm"`;
  - kind `docks` reads `"2 open docks now, usually fills ~5 …"`;
  - `~N` = `round(abs(net_median))`;
  - weekend reads "on weekends".
- `@dataclass(frozen=True) class Risk`: `station: int, kind: Literal["bikes","docks"], probability: float, eta_minutes: int, reason: str, current: int`.

- [ ] **Step 1: Failing tests** (`tests/test_forecast_model.py`):
  - `test_slot_uses_new_york_local_time`:
    - `2026-07-15T21:40Z` (Wed) → `(0, 70)`, which is 17:40 EDT;
    - `2026-01-10T15:05Z` (Sat) → `(1, 40)`;
    - `2026-03-08T07:00Z` → `(1, 12)`, which is 03:00 EDT after the switch;
    - `2026-11-01T05:30Z` → `(1, 6)`, which is 01:30 EDT (the first one).
  - `test_probability_indexes_by_current_count`:
    - `drop_ge = [0.9 - 0.06 * i for i in range(15)]`;
    - `current=1` → `drop_ge[0]`, `current=3` → `drop_ge[2]`, `current=40` → `drop_ge[14]`, `current=0` → `1.0`.
  - `test_eta`:
    - `eta_minutes(3, -6.0) == 15`, `eta_minutes(1, -12.0) == 5`, `eta_minutes(8, -2.0) == 30`, `eta_minutes(3, 1.0) == 30`.
  - `test_reason_text`:
    - `reason_text("bikes", 3, -6.2, 0, 70) == "3 bikes now, usually loses ~6 in the next 30 min on weekdays around 5:30 pm"`;
    - the docks/weekend variant gives `"2 open docks now, usually fills ~5 in the next 30 min on weekends around 9:00 am"` for `("docks", 2, -5.0, 1, 36)`.
    - In profile terms, docks `net_median` is the median change in **docks**, so negative means docks fill.
- [ ] **Step 2:** `uv run pytest tests/test_forecast_model.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement `model.py`. The time slot in the reason is the slot's start time, formatted `h:mm am/pm`.
- [ ] **Step 4:** Tests + ruff green.
- [ ] **Step 5: Commit** `feat: forecast model (slots, run-out probability, ETA, reason)`.

---

### Task 2: Forecast tables and profile loader

**Files:** Create `migrations/004_forecast.sql`, `src/opsconsole/forecast/store.py` (loader part); Modify `src/opsconsole/__main__.py` (subcommand `forecast-load`); Test `tests/test_forecast_store.py`, `tests/test_cli.py`

**Interfaces (produces):**
- **Table `forecast_profile`:**
  - columns: `station int REFERENCES stations(id)`, `day_type smallint`, `slot smallint`, `n int`, `bikes_drop_ge real[] NOT NULL`, `docks_drop_ge real[] NOT NULL`, `bikes_net_median real`, `docks_net_median real`;
  - primary key `(station, day_type, slot)`;
  - CHECK `cardinality(bikes_drop_ge) = 15 AND cardinality(docks_drop_ge) = 15`.
- **Table `forecast_meta`:** `key text PRIMARY KEY`, `value jsonb NOT NULL`. Keys: `"threshold"` (number), `"backtest"` (object, see Task 3), `"profile_built_at"` (ISO string).
- **Table `forecast_warnings`:**
  - columns: `made_at timestamptz NOT NULL`, `station int NOT NULL REFERENCES stations(id)`, `kind text NOT NULL CHECK (kind IN ('bikes','docks'))`, `probability real NOT NULL`, `eta_minutes smallint NOT NULL`, `current smallint NOT NULL` (the count the warning was made from; the reason text is rebuilt at read time), `outcome text CHECK (outcome IN ('hit','false_alarm','unscored'))` (NULL = not scored yet), `scored_at timestamptz`;
  - `PRIMARY KEY (station, kind, made_at)`, no surrogate id;
  - BRIN on `made_at` (the only other index);
  - `WITH (fillfactor = 85)`.
- **Table `forecast_events`** (run-outs, for the miss rate): `station int`, `kind text`, `occurred_at timestamptz`, `warned boolean`, `outcome text CHECK (outcome IN ('scored','unscored'))`, primary key `(station, kind, occurred_at)`, BRIN on `occurred_at`.
- `load_profile(conn, profile_csv: Path, meta_json: Path) -> LoadResult(rows: int, unknown_stations: int)`:
  - replaces `forecast_profile` and the three meta keys in one transaction;
  - CSV columns: `station_id` (feed UUID), `day_type`, `slot`, `n`, `bikes_drop_ge`, `docks_drop_ge` (Postgres array literals `{…}`), `bikes_net_median`, `docks_net_median`;
  - maps `station_id` → `stations.id` and counts the ones it can't map.
- CLI: `python -m opsconsole forecast-load PROFILE_CSV META_JSON` prints `loaded N profile rows (M unknown stations skipped)`.

- [ ] **Step 1: Failing tests** (db-marked):
  - `test_migration_creates_forecast_tables`;
  - `test_load_profile_replaces_and_maps_ids`: load twice with different CSVs → only the second remains; an unknown UUID is counted;
  - `test_load_profile_rejects_bad_array_length`: the whole load rolls back;
  - `test_forecast_load_cli`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Use `COPY … FROM STDIN` into a temp table, then `INSERT … SELECT JOIN stations`.
- [ ] **Step 4:** Full suite green.
- [ ] **Step 5: Commit** `feat: forecast tables and profile loader`.

---

### Task 3: Offline profile build and backtest (Mac, DuckDB)

**Files:** Modify `pyproject.toml` (add `[dependency-groups] forecast = ["duckdb>=1.1"]`); Create `scripts/forecast/sql.py`, `scripts/forecast/build_profile.py`, `scripts/forecast/backtest.py`; Test `tests/test_forecast_pipeline.py` (skipped when `duckdb` isn't importable)

**Interfaces:**
- Consumes `opsconsole.forecast.model` (Task 1) and the CSV/meta formats (Task 2).
- `sql.py`:
  - `grid_sql(parquet_glob: str, start: str, end: str) -> str` produces one row per (`station_id` = `current_station_id`, 5-minute NY-local bucket):
    - takes the last observation in each bucket;
    - columns `bikes`, `docks`, `is_installed`, `is_renting`, `is_returning`.
  - `windows_sql(grid: str) -> str` adds:
    - `bikes_min30` / `docks_min30`: the min over the next 6 buckets `(t, t+30]`;
    - `bikes_net30` / `docks_net30`: the value at `t+30` minus the value at `t`;
    - `complete`: true only if all 6 future buckets exist.
- `build_profile.py --data data/backfill --start 2025-06-01 --end 2026-05-01 --out data/forecast/profile.csv`:
  - aggregates per (`station_id`, `day_type`, `slot`) over rows with `complete`;
  - `drop = value − min30`, and `*_drop_ge[k-1]` = share of rows with `drop ≥ k`;
  - writes buckets with `n ≥ 20`.
- `backtest.py --data data/backfill --profile data/forecast/profile.csv --select 2026-05-01..2026-06-01 --test 2026-06-01..2026-09-28 --out data/forecast/backtest.json`:
  - **Threshold:** pick it from `[0.3, 0.4, 0.5, 0.6, 0.7]` on the select window. Maximise `hit_rate − miss_rate`; on a tie, take the higher threshold.
  - **Test metrics:** report on the test window.
  - **Output JSON:** `{"threshold", "method": "change-profile", "train": [start, end], "test": [start, end], "hit_rate", "miss_rate", "warnings", "events", "unscored", "per_threshold": [{"threshold","hit_rate","miss_rate","warnings"}], "unmapped_stations"}`.
  - The pipeline scores like the server does:
    - a warning is a hit if `min30 == 0` within the window;
    - an event is a 5-minute bucket where the value is 0 and the previous bucket was > 0;
    - an event is missed if no warning for that station+kind fired in the 6 buckets before it;
    - incomplete windows are unscored.
- `python scripts/forecast/build_profile.py --help` and `backtest.py --help` work. Run them with `uv run --group forecast`.

- [ ] **Step 1: Failing tests** (`tests/test_forecast_pipeline.py`, using a tiny synthetic parquet written by the test):
  - `test_grid_takes_last_obs_per_5min`;
  - `test_drop_ge_from_known_history`: one station, a hand-made week, expected `bikes_drop_ge[0..2]`;
  - `test_sql_and_python_agree`: for every eligible grid row, the SQL probability equals `model.run_out_probability`, and the SQL warning flag equals `p >= threshold`;
  - `test_backtest_counts_miss_and_unscored`.
- [ ] **Step 2:** `uv run --group forecast pytest tests/test_forecast_pipeline.py -v` → FAIL.
- [ ] **Step 3:** Implement. DuckDB must stream the full files on a 16 GB Mac. Set `memory_limit='6GB'` and a temp directory under `data/forecast/tmp`, and process one month at a time, appending to aggregates.
- [ ] **Step 4:** Pipeline tests green, plus the full suite. CI must still pass without duckdb (the tests skip).
- [ ] **Step 5: Commit** `feat: offline change-profile build and backtest (DuckDB)`.

---

### Task 4: Live predictions after each poll

**Files:** Modify `src/opsconsole/forecast/store.py`, `src/opsconsole/poller.py`; Test `tests/test_forecast_store.py`, `tests/test_poller.py`

**Interfaces (produces):**
- `predict_and_record(conn, polled_at: datetime) -> PredictResult(warnings: int, eligible: int, no_bucket: int, status: Literal["ok","no_profile"])`. It:
  - reads `threshold` from `forecast_meta`;
  - joins `station_latest` to `forecast_profile` on `slot_of(polled_at)`;
  - applies the eligibility rules (Global Constraints);
  - inserts a `forecast_warnings` row for each `Risk` with `probability >= threshold`, using `model.reason_text` and `model.eta_minutes`;
  - is idempotent on `(made_at, station, kind)`.
- In `run_once`: call it after alert evaluation inside its own `conn.transaction()` savepoint. Log on failure and never fail the poll. Add `forecast_warnings=` to the poll log line.

- [ ] **Step 1: Failing tests:**
  - `test_predict_without_profile_is_noop` (`status == "no_profile"`, no rows);
  - `test_predicts_bikes_and_docks_with_eligibility`:
    - `is_renting=False` → no bikes warning;
    - `is_returning=False` → no docks warning;
    - already 0 → none;
  - `test_station_without_bucket_skipped` (`no_bucket` counted);
  - `test_threshold_from_meta`;
  - `test_poll_survives_forecast_error` (monkeypatch → raises → poll `ok`).
- [ ] **Steps 2–4:** RED, implement, GREEN (full suite).
- [ ] **Step 5: Commit** `feat: record run-out warnings after each poll`.

---

### Task 5: Scoring, run-out events, track record, retention

**Files:** Modify `src/opsconsole/forecast/store.py`, `src/opsconsole/__main__.py` (`check-staleness` also runs scoring), `src/opsconsole/maintenance.py` (purge); Test `tests/test_forecast_store.py`

**Interfaces (produces):**
- `score_due(conn, now: datetime) -> ScoreResult(hits, false_alarms, unscored, events)`. It handles warnings with `made_at + 30 min <= now - 5 min` and `outcome IS NULL`:
  - **Unscored:** fewer than 5 ok `polls` in `(made_at, made_at+30]`, or the station's `last_reported` stale (older than `settings.station_stale_minutes`) at the window end.
  - **Hit:** `station_snapshots` show the kind's value at 0 at any point in the window. This includes a value carried in from before the window, because snapshots are change-only.
  - **False alarm:** otherwise.
- The same pass records `forecast_events`:
  - an event is a snapshot row where the value is 0 and the station's previous snapshot was > 0, with its window ended;
  - `warned` = a warning for that station+kind exists with `made_at` in `[occurred_at − 30 min, occurred_at)`;
  - `unscored` uses the same coverage rule over `[occurred_at − 30 min, occurred_at)`;
  - events for ineligible stations (not renting/returning) are skipped.
- `track_record(conn, now: datetime, days: int = 7) -> dict` returns:
  - `{"source": "live"|"backtest", "label": str, "hit_rate", "miss_rate", "checked", "unscored", "daily": [{"date","hit_rate","checked"}], "threshold"}`;
  - `"live"` only when the oldest scored warning is ≥ 7 days old. Otherwise it returns the backtest numbers from `forecast_meta` with `daily: []`;
  - the label is the exact copy from Global Constraints.
- `purge_forecast(conn, cutoff: datetime) -> int` deletes warnings/events older than 30 days, called from `run_maintenance`.
- `check-staleness` calls `score_due` in its own try/except after the heartbeat logic, so a scoring error never blocks the heartbeat.

- [ ] **Step 1: Failing tests:**
  - `test_hit_and_false_alarm`;
  - `test_zero_carried_into_window_is_hit`;
  - `test_gap_in_window_is_unscored`;
  - `test_event_warned_vs_missed`;
  - `test_track_record_backtest_until_7_days`;
  - `test_track_record_live_rates` (hand-computed hit 2/3, miss 1/2, unscored shown);
  - `test_purge_forecast`;
  - `test_staleness_check_scores_and_survives_error`.
- [ ] **Steps 2–4.**
- [ ] **Step 5: Commit** `feat: score warnings and compute the track record`.

---

### Task 6: Forecast API

**Files:** Modify `src/opsconsole/api/app.py`; Test `tests/test_api.py`

**Interfaces (produces):**
- **`GET /api/forecast`** returns `{"status": "ok"|"no_profile", "made_at": iso|null, "threshold": number|null, "items": [...]}`:
  - each item: `{"station_id", "name", "lat", "lon", "kind", "probability", "eta_minutes", "reason", "bikes", "docks"}`, built from the warnings of the latest `made_at`;
  - ordered by kind (`bikes` first), then `probability` descending, then station name.
- **`GET /api/forecast/track-record`** returns `track_record(conn, now)`.
- Both are read-only, covered by the existing rate limiter and CORS, and need no auth.

- [ ] **Step 1: Failing tests:**
  - `test_forecast_no_profile`;
  - `test_forecast_items_from_latest_run` (an older run's rows are excluded; checks ordering);
  - `test_track_record_endpoint_shapes`.
- [ ] **Steps 2–4.**
- [ ] **Step 5: Commit** `feat: forecast and track-record endpoints`.

---

### Task 7: Planner tab (layout A)

**Files:** Modify `web/src/api.ts`, `web/src/planner/PlannerView.tsx`, `web/src/operator/StationMap.tsx`, `web/src/index.css`; Create `web/src/planner/ForecastList.tsx`, `web/src/planner/TrackRecord.tsx`, `web/src/planner/plannerModel.ts` (+ tests)

**Interfaces:**
- Consumes the Task 6 shapes, `useLive()` (web/src/live.ts) for map stations and poll ticks, and `useTheme()`.
- `api.ts`: types `ForecastItem`, `ForecastResponse`, `TrackRecord`; functions `getForecast(): Promise<ForecastResponse>` and `getTrackRecord(): Promise<TrackRecord>`, using the existing `BASE_URL`/`HttpError`.
- `StationMap`: a new optional prop `rings?: { stationId: string; kind: "bikes" | "docks" }[]`.
  - Draw a second circle layer, `"forecast-rings"`, above the stations: transparent fill, 2.5 px stroke in `--color-empty` (bikes) / `--color-full` (docks), radius = the station radius + 5.
  - The ring is **dashed if feasible** with MapLibre (e.g. a generated ring icon in a symbol layer), otherwise solid. Note the choice in the report.
  - Operator and Rider pass no rings and are unchanged.
- `PlannerView` uses the Operator layout classes (`.stage`, `.float-left`, `.float-right`):
  - **left:** `TrackRecord` card. It shows the big hit-rate %, the line "of warnings came true", the miss rate line "Missed: N% ran out with no warning", the checked/unscored counts, a 7-bar daily chart when `daily` is non-empty, and the source label.
  - **right:** `ForecastList`, with the exact copy from Global Constraints. Rows show the dot, the name and "N% chance", plus a small "~N min" only when `eta_minutes` < 30. Selecting a row flies the map to the station (`flyPadding` like Operator) and shows the reason, the current count and the probability as "N% chance".
  - **status note:** the already-empty note sits under the list.
  - **refetch:** both endpoints are fetched again on each poll tick from `useLive`.
  - **`no_profile`:** shows "Forecast data hasn't been loaded yet."
  - **fetch error:** shows a short retry message, never a blank page.
- `plannerModel.ts`: `groupForecast(items) -> { bikes: ForecastItem[]; docks: ForecastItem[] }` and `formatPercent(x: number) -> string` (`0.812` → `"81%"`).
- Mobile (< 900 px): panels stack under the map, like the Operator tab.

- [ ] **Step 1: Failing tests:**
  - `groups by kind in API order`;
  - `formats percent`;
  - `shows no-profile message`;
  - `renders list copy and ETA`;
  - `selecting a row flies the map and shows the reason`;
  - `track record shows backtest label and miss rate`;
  - `track record shows live label and daily bars`;
  - `refetches on poll tick`;
  - `rings prop adds the forecast layer; no rings prop adds nothing`.
- [ ] **Steps 2–4:** RED, implement, GREEN (vitest + build). Check in a browser against the local API with a hand-loaded small profile (light/dark, phone width).
- [ ] **Step 5: Commit** `feat: Planner tab with run-out forecast and track record`.

---

### Task 8: Build the real profile, backtest, and document (controller-run, Mac)

- [ ] **Step 1:** `uv run --group forecast python scripts/forecast/build_profile.py …` with the Global Constraints windows. Record the runtime, row count, file size and unmapped stations.
- [ ] **Step 2:** `uv run --group forecast python scripts/forecast/backtest.py …`. Record the chosen threshold and the test hit rate, miss rate and warning volume.
- [ ] **Step 3: Decision gate.** If test `hit_rate < 0.5` or `miss_rate > 0.6`, try one free gradient-boosting model in a throwaway branch on the same windows. Keep it only if it beats the profile by ≥ 10 points on `hit_rate − miss_rate`; a model change gets its own follow-up plan. Otherwise ship the profile and record the numbers as they are.
- [ ] **Step 4:** Write `docs/forecast-backtest.md`: the method in plain words, the windows, the per-threshold table, the chosen threshold, the test results, the limitations (seasonality, history ends 2026-09-27, holidays ignored), and how to rebuild. Add a short README "How the Planner forecast works" section that links to it. Commit `docs: forecast backtest results and method`.
- [ ] **Step 5:** Run the local API with the real profile loaded via `forecast-load`, then check the Planner in a browser.

---

### Task 9: Rollout (controller-run)

- [ ] **Step 1:** The final whole-branch review is clean.
- [ ] **Step 2 ⏸:** Get the owner's OK, then push `planner-forecast` to `main` (CI + Pages).
- [ ] **Step 3:** On the server, follow deploy.md Step 13 (pull, `uv sync --frozen`, migrate, restart the poller and API).
  - `scp` `profile.csv` and `backtest.json` to `/tmp`.
  - Run `sudo /usr/local/sbin/opsconsole-admin forecast-load /tmp/profile.csv /tmp/backtest.json`, then remove the files from `/tmp`.
  - Add a deploy.md section "15. Forecast profile" that documents this.
- [ ] **Step 4: Verify:**
  - the next poll logs `forecast_warnings=`;
  - `/api/forecast` returns `status: ok`;
  - `#/planner` on the live site shows the list, rings and the backtest-labelled track record;
  - the Operator and Rider tabs are unchanged.
- [ ] **Step 5:** After 24 h, measure: `forecast_*` table sizes (must be under 300 MB in total), poll `duration_ms` before vs after, RSS of the poller/API, and the count of scored warnings. Note the numbers in `docs/forecast-backtest.md` ("First day live"), then commit and push ⏸.
