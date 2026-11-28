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
