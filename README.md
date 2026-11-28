# Bikeshare Ops Console

A fleet-management-style console for a public docked bikeshare network: a poller
ingests live station status into PostgreSQL, and (in later phases) an API and
a three-tab web console expose live state, an operator exception queue, and
historical/forecast views on top of it.

Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or Lyft.

## Status

| Phase | Description | Status |
| --- | --- | --- |
| Phase 0 | Poller | in progress |
| Phase 0.5 | Historical backfill | not started |
| Phase 1 | MVP console (API + frontend) | not started |
| Phase 1L | Public launch | not started |
| Phase 2 | Availability forecast | not started |
| Phase 2.5 | Rider forecasts and commute check | not started |
| Phase 3 | Rebalancing suggestions | not started |
| Stretch | gRPC streaming, LLM operator assistant | not started |

## Development setup

Requires [uv](https://docs.astral.sh/uv/) and PostgreSQL 16.

```bash
uv sync
cp .env.example .env   # fill in DATABASE_URL, etc.
uv run pytest
uv run ruff check .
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
