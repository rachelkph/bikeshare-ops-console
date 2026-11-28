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

(Fill in from the 24-hour soak checks in docs/deploy.md, Step 10.)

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
