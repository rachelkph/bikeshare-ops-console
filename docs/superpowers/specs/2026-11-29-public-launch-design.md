# Public Launch (Phase 1L) + New Look + Rider Tab — Design

Date: 2026-11-29. Supersedes the "Phase 1L" bullets in `docs/PLAN.md` (local) where they conflict.

## Intent

Give the owner (a job seeker applying to fleet/robotics companies, Atoms first) a **free, live public link** that a recruiter opens and, within seconds, **sees the live operator console and its alerts**. It must look **premium, not "AI-generated"**: the approved direction is an Uber-*inspired* (not copied) map-first, monochrome design with dark mode. The resume link points straight at the Operator view; the site's home page is the Rider view.

## Goals

1. The new look across the app (approved in the throwaway spike on branch `spike/uber-style`, screenshots in the conversation): full-bleed muted basemap, slim black top bar with pill tabs, floating white rounded panels with soft shadows, Figtree typeface, big tabular numbers, color used only for station states that need attention (healthy stations are small grey dots), pulsing "Live" indicator, light **and dark** themes with a toggle.
2. Operator view refinements from the spike: alerts **grouped by kind** with sticky headers and counts; human-readable durations ("15 h 21 min", never "876 min") — fixed **in the server's `reason_text`**, not by client regex; the map **glides to** a selected station (padding for the floating panels); compact station detail (three stat boxes, smaller 6 h chart, inline note field + Acknowledge).
3. **Rider tab** (home page `#/`), as spiked: tap a station on the map → save with an optional label; saved stations stored only in the visitor's browser (localStorage, safe when unavailable); each card shows big bikes / e-bikes / docks numbers, a plain-English status (Looks good / Low on bikes / No bikes right now / Few open docks / Emptying fast / Not in service), data age, and — when low — the 3 nearest stations that have bikes or docks with walking-scale distances; first visit shows 3 real stations near Union Square, Grand Central and Brooklyn Bridge Park, labeled "Example".
4. **Planner tab**: a styled placeholder — "Availability forecasts are coming soon" with one line on what it will show. No fake data.
5. **Public launch**: frontend on GitHub Pages; API + poller + Postgres on the existing Oracle server (`bikeshare-ops`, VM.Standard.E2.1.Micro, Ubuntu 24.04, public IP 129.80.221.210, already running poller/timers/backups per `docs/deploy.md`) behind HTTPS.
6. **Visitor safety**: visitors are read-only for real data. **Demo mode** (owner's choice delegated to Claude): on the public site, Acknowledge works *locally* — the alert shows as acknowledged in that browser with a visible "Demo: your acknowledgments aren't saved" note, and resets on reload; it never calls the server. The owner logs in as **admin** to make real acknowledgments.

## Non-goals

- Forecasting / the real Planner (next plan, after the backfill already downloaded to `data/backfill/`).
- Multiple users, sign-up, password reset, OAuth.
- Routing, directions, address search (spec rule).
- A custom paid domain.

## Anti-goals (would make this a failure even if it "works")

- Anything that copies Uber's brand: no Uber logo, wordmark, Uber Move font, exact Uber colors, or ride imagery. No Citi Bike/Lyft names, logos or colors in UI branding; the not-affiliated line stays visible on every tab.
- Looking templated/AI-generated (generic gradient heroes, emoji, everything centered, identical shadowed cards everywhere).
- Visitors able to change real data, see the owner's real watchlist, or download bulk history.
- Any recurring cost or anything that could bill the Oracle account (Free Tier only — never upgrade to Pay As You Go, never create non-Always-Free resources; reserved public IPs are out).
- Claiming numbers or features the site doesn't actually have.

## Constraints

- Existing stack and rules from `docs/PLAN.md` and the Phase 1A plan: Python/FastAPI/psycopg, React/TS/Vite/MapLibre 6.20+, tests for new behavior, small commits, `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` trailer, no new dependency without asking (owner approval of this design covers only what's listed below).
- Server has **1 GB RAM + 2 GB swap**; whatever runs there must stay small (no Node build on the server — the frontend is built in GitHub Actions).
- Oracle's Ubuntu image ships an iptables INPUT chain that **REJECTs everything except SSH** (verified 2026-11-29). Ports 80/443 must be opened both in iptables (persisted) and in the subnet's Oracle security list.
- Public repo: no secrets, no `.env`, no real watchlist, no raw data.

## Decisions (made by the owner, or by Claude where delegated — marked)

- **Look**: approved spike direction (owner). Fonts: Figtree via Google Fonts (Claude's call). Dark basemap: OpenFreeMap `dark`; light: OpenFreeMap `positron` (Claude's call — free public tiles, no key, attribution shown; replaces the earlier "self-host PMTiles" idea, which is deferred).
- **Theme**: follows the OS until toggled; choice remembered in localStorage; React owns `<html data-theme>` so CSS and map can't drift (spike bug).
- **Demo mode** for visitors (Claude's call, delegated).
- **Admin auth** (Claude's call): one admin password. Server stores only a **scrypt hash** (stdlib `hashlib.scrypt`) in `/etc/opsconsole.env` (`ADMIN_PASSWORD_HASH`), plus `ADMIN_TOKEN_SECRET`. `POST /api/admin/login` returns a short-lived **HMAC-signed bearer token** (stdlib `hmac`, 12 h expiry); the frontend keeps it in memory/sessionStorage and sends `Authorization: Bearer …`. No cookies (cross-site cookies between github.io and the API host are unreliable). Ack requires a valid token; without one the API returns 401 and the UI is in demo mode. A small "Admin" link in the footer opens the login. Login attempts are rate-limited per IP.
- **HTTPS** (Claude's call, needs verification at build time): **Caddy** on the server with an automatic Let's Encrypt certificate for the free hostname **`129-80-221-210.sslip.io`** (resolves to the server IP, no account needed). **Fallback if sslip.io certificates fail** (e.g. rate limits): a free DuckDNS subdomain (owner signs in once). Caddy reverse-proxies `/api/*` and WebSocket `/api/ws` to uvicorn on 127.0.0.1:8000, adds gzip, and serves nothing else.
- **Frontend hosting**: GitHub Pages from a GitHub Actions workflow (build in CI with `VITE_API_BASE=https://<api host>`; Vite `base: "/bikeshare-ops-console/"`). URL: `https://rachelkph.github.io/bikeshare-ops-console/`. Hash routes already used, so no 404 tricks needed. Resume link: `…/#/operator`.
- **CORS / WS origin**: `CORS_ORIGINS=https://rachelkph.github.io` in production (plus localhost for dev); the WS Origin check already enforces it.
- **API on the server**: new `opsconsole-api.service` (systemd, same hardening as the poller) running `python -m opsconsole api` bound to 127.0.0.1.
- **Abuse limits**: existing WS cap (200) and 4 KB WS frames stay; add a simple in-process per-IP rate limit on REST (e.g. 120 req/min, login 10/min) — exact numbers are the builder's call within that spirit. History endpoint stays one station / ≤ 6 h.
- **Data on the server**: the server's own database (fresh since 2026-11-28) is the public source. The owner's Mac poller is stopped after launch (one poller hitting the feed).
- **Uptime alert**: out of scope here (owner deferred); the README notes it.

## Current infrastructure state (verified 2026-11-28/29)

- The Oracle server base deploy (`docs/deploy.md` steps 2–9, plus 2 GB swap) **is complete**: Postgres 16, `/opt/opsconsole` on `main`, `/etc/opsconsole.env` (root 600), poller service + maintain/staleness/backup timers enabled, reboot test passed. The README's "server deploy in progress" line is stale and gets updated by this work.
- SSH: `ssh -i ~/.ssh/opsconsole_vm ubuntu@129.80.221.210`. The `ubuntu` user has **passwordless sudo** (used non-interactively during the base deploy). The `opsconsole` system user has no shell and no sudo.
- GitHub Pages is **not yet enabled** on `rachelkph/bikeshare-ops-console`; the local `gh` CLI is authenticated as `rachelkph` with `repo` and `workflow` scope.

## Execution authority (owner, 2026-11-29)

Claude performs **all** live steps itself: SSH changes on the Oracle server (Caddy, API service, iptables), the Oracle security-list rule via the owner's Chrome session, and enabling GitHub Pages via the authenticated `gh` CLI. Claude **stops for the owner's explicit OK** before saving the Oracle security-list rule and before any other hard-to-undo or outward-facing step (e.g. pushing to `main`, which publishes). If the owner is unavailable at the Oracle step, all other work proceeds and that step waits; the site is unreachable until it's done.

## What's left to the builder

- Exact component structure, CSS organization, test cases (must cover: grouped list, duration formatting, fly-to trigger, theme sync, Rider save/remove/examples/nearby/status logic, demo-mode ack never calling the server, admin login/token verification/expiry, 401 without token, rate limit).
- Exact Caddyfile, iptables persistence method (`iptables-persistent` package vs a systemd unit — keep it simple), and the Oracle security-list change (console steps or OCI CLI; the owner's Chrome session can be used with their OK).
- Whether to port spike code or rewrite it cleanly — the spike is reference only and is not merged.
- Mobile layout details (must remain usable at phone width; panels stack below the map).

## Done when

- `https://rachelkph.github.io/bikeshare-ops-console/#/operator` loads in a fresh browser with live data updating, light and dark, grouped alerts, fly-to, readable durations; a visitor's Acknowledge works in demo mode only.
- `#/` Rider works for a first-time visitor (examples) and after saving a station.
- Admin login enables real acknowledgments; without it the API rejects ack with 401.
- API is HTTPS-only; ports 80/443 reachable; no other new ports open.
- README updated: live link, architecture (Pages + Caddy + API + poller), how admin/demo works, honest status table.
- All tests and CI green; the spike branch and worktree are deleted after the real build lands.
