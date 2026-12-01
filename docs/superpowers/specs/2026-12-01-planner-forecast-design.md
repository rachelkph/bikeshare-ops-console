# Planner: 15–30 Minute Run-Out Forecast — Design

Date: 2026-12-01. Covers what `docs/PLAN.md` (local) calls Phase 0.5 (historical backfill) and Phase 2 (availability forecast), scoped to what the Planner tab needs.

## Intent

The Operator tab answers "which stations need help **now**". The Planner answers "which stations will need help **soon**", early enough to send a truck before riders are stuck. The person using it is the same operator. "Soon" means **the next 15–30 minutes** (owner).

It goes on the owner's resume for fleet/robotics roles (Atoms first), so it has to be **believable**: a recruiter must be able to see that the predictions are actually good. The owner's answer to that: **show how often past predictions were right** (owner).

## Goals

1. **Forecast.** Every poll (5 min), for each in-service station, estimate whether it will **run out of bikes** (0 bikes available) or **run out of docks** (0 docks available) within the next 30 minutes, with a rough time ("~12 min") and a one-line plain-English reason ("3 bikes now, usually loses ~6 between 5:30–6 pm on weekdays").
2. **Planner tab = layout A** (owner picked it from mockups, `.superpowers/brainstorm/…/planner-layouts.html`). It reuses the Operator layout:
   - full map, where stations predicted to run out get a dashed ring around their dot;
   - right panel "Likely to run out · next 30 min", grouped "Out of bikes" / "Out of docks", ranked soonest first, each row with an ETA;
   - selecting a row flies the map to the station and shows the reason;
   - left card is the **track record**.
3. **Track record (honest by construction).**
   - Every warning the live site shows is saved.
   - After its 30-minute window, the server checks what actually happened.
   - The card shows, for the last 7 days:
     - **hit rate**: the share of warnings where the station did run out in the window;
     - **miss rate**: the share of real run-outs that got no warning in the 30 minutes before;
     - a daily bar chart;
     - how many predictions were checked.
   - The miss rate must be shown next to the hit rate, so the forecast can't look good just by warning rarely.
4. **Before there's enough live history**, the card shows the same two numbers from a **backtest** on past data, clearly labelled "Tested on past data (Jan–Sep 2026)". It switches to live numbers automatically once 7 days of checked predictions exist. Exact switch rule: builder's call, stated in the UI.
5. **Backfill** the downloaded history (Kaggle parquet, `data/backfill/citi_bike_stations_{2023..2026}.parquet`, ~14.4 GB, about 2-minute cadence, ending 2026-09-27) into a compact form the forecast can use.

## Non-goals

- Routing trucks, assigning jobs, or rebalancing suggestions (that's a later phase).
- Rider-facing forecasts (Phase 2.5).
- Forecasts beyond 30 minutes, or a time slider (layout B was not chosen).
- Weather or events as inputs.
- The Replay and Dock-pressure views sketched for the Planner in `docs/PLAN.md`. The owner defined the Planner as the availability forecast. If those views come back later, they get their own design.
- Automatic retraining. Rebuilding the forecast's lookup data is a documented manual step for now.
- Loading the raw history into the server's database.

## Anti-goals (a failure even if it "works")

- Accuracy numbers that are made up, cherry-picked, or computed in a way that hides misses.
- Mixing backtest numbers with live numbers without labelling which is which.
- Calling a statistical average "AI". Describe the method plainly in the UI and README.
- Anything that costs money, or that overloads the 1 GB server (RAM, CPU, or a database that grows without bound).
- Breaking or slowing the live Operator/Rider tabs.

## Constraints

- **Budget is $0** (owner). Tools: the owner delegated tool choice to Claude, "as long as it's free" (2026-12-01). Any new free library is allowed; list each one in the plan.
- **Server:** Oracle E2.1.Micro, 1 GB RAM + 2 GB swap, already running Postgres + poller + API + Caddy.
  - Disk: 39 GB free.
  - The opsconsole DB is 77 MB, with live history since 2026-11-28.
  - Heavy processing of the 14 GB history runs **on the owner's Mac**. Only small derived output goes to the server.
- **Existing stack and rules** (README, previous plans) still apply:
  - Python/FastAPI/psycopg, React/TS/Vite/MapLibre;
  - tests for new behaviour, small commits;
  - no secrets or raw data in the public repo; `data/` stays gitignored;
  - the not-affiliated line stays on every tab.
- **Station ID mapping:** history rows carry `current_station_id`, the present-day feed UUID. Join on it to `stations.station_id`, which is the feed UUID (`migrations/001_initial.sql`). Stations that don't map are dropped and counted.
- **Visual language matches the live site:**
  - healthy stations are green dots at full size (changed 2026-11-30 at the owner's request);
  - red = out of bikes, amber = out of docks;
  - Figtree; light and dark themes.

## Decisions

All of these are Claude's calls under the owner's delegation unless marked (owner).

- **What "run out" means:** an **event inside the window**: the station *touches* `bikes == 0` (out of bikes) or `docks == 0` (out of docks) at any poll during the next 30 minutes, not just at the +30 mark. That's how an operator reads "ran out", and the forecast, backtest and live scoring all use this definition. Eligibility matches the Operator tab's rules (`src/opsconsole/rules.py`): out-of-bikes needs the station installed and **renting**; out-of-docks needs it installed and **returning**. That way the two tabs can't disagree about the same station. Stations that are *already* empty or full are not forecast. They're on the Operator tab, and the Planner says so in one line.
- **Unobservable windows:** sometimes what happened can't be checked, because the station went stale or offline, or the poller missed polls in the window. Those predictions are recorded as **unscored** and their count is shown on the track record card. They are never silently dropped.
- **Method, as a starting point:**
  - Build a historical **change profile**: per station, per day type (weekday / weekend), per 15-minute time of day, the distribution of the change in bikes over the next 15 and 30 minutes.
  - Combine it with the current count to estimate the chance of reaching 0 bikes or 0 docks within 30 minutes, plus a rough ETA.
  - Warn when that chance passes a threshold. The threshold is chosen on the backtest to balance hit rate and miss rate, and it is reported.
  - If the backtest shows this simple method is weak, the builder may try one free ML model (for example gradient boosting). Keep it only if the backtest beats the profile method by a clear margin, and keep the plain-English reason either way.
- **Backtest:**
  - train on data before a cutoff and test on later data (e.g. train Jan 2023–May 2026, test Jun–Sep 2026);
  - never test on data the profile was built from;
  - report hit rate, miss rate and warning volume;
  - check results at the 2-minute history cadence resampled to the live 5-minute cadence, so they match how the live site behaves.
- **Where things run:**
  - DuckDB on the Mac reads the parquet and writes the profile (thousands to low millions of rows) plus a backtest summary.
  - These load into the server's Postgres through new migration-managed tables.
  - The poller (or a step right after each poll) computes predictions from `station_latest` + the profile, which is a cheap lookup.
  - Predictions are stored, then scored after their window.
  - Prediction history is pruned on a schedule (builder picks the retention, at least 30 days).
- **Freshness:** the history ends 2026-09-27, and patterns shift with the seasons. Accepted for now. The plan documents how to rebuild the profile later from the server's own growing history. The track record shows honestly whether accuracy drifts.
- **API:** new read-only endpoints for the current forecast list and the track record, following the existing REST style and rate limits. The Planner refreshes when a poll arrives over the existing WebSocket. Exact shapes: builder's call.

## Current state (verified 2026-12-01)

- Live site: `https://rachelkph.github.io/bikeshare-ops-console/`. Planner currently shows "Availability forecasts are coming soon".
- Server: poller every 5 min. Tables: `stations`, `polls`, `station_latest`, `station_snapshots` (change-only), `station_hourly`.
- Backfill files present locally: 2023/2024/2025/2026, at a 2-minute cadence. The 2026 file runs 2025-12-31 → 2026-09-27 (194,401 fetches × ~2,520 stations).
- DuckDB is not installed yet. It's allowed under the owner's "free tools" delegation.

## What's left to the builder

- Exact profile schema, smoothing for sparse stations/slots, threshold choice, and ETA method.
- Whether to also try an ML model (see Decisions).
- Table names, retention, API shapes, component structure, and how the dashed ring renders in MapLibre.
- How the "tested on past data" → "live" switch is phrased.
- Mobile layout. It must stay usable at phone width, like the other tabs.

## Done when

- `#/planner` on the live site shows the ranked "Likely to run out · next 30 min" list, rings on the map, fly-to with a reason, and a track record card.
- The track record numbers come from stored predictions checked against what actually happened, or from the labelled backtest until 7 days of live checks exist.
- The backtest report (hit rate, miss rate, threshold, warning volume, method) is committed as a short doc, and the README explains the method in plain words without overclaiming.
- The server's memory and database growth stay within limits after 24 h of live predictions. Measure and note the numbers.
- All tests and CI pass.
