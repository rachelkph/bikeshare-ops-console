# Public Launch, New Look & Rider Tab Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the approved map-first look (light + dark), the Rider tab and a Planner placeholder, then publish the site on GitHub Pages with the API on the Oracle server behind HTTPS, with visitor demo mode and an admin login.

**Architecture:** Backend gains readable durations, an admin login (stdlib scrypt + HMAC bearer tokens) guarding acknowledge, and a per-IP rate limiter. The frontend gets a token-based design system with a theme store, a restyled Operator view, a Rider view and demo/admin ack modes, built in CI with a base path for Pages. On the server, Caddy terminates TLS for `129-80-221-210.sslip.io` and proxies to a new `opsconsole-api` systemd service.

**Tech Stack:** Python 3.12, FastAPI, psycopg; React 18, TypeScript, Vite, MapLibre 6.20; Caddy 2 (Ubuntu package); GitHub Actions + Pages.

**Spec:** `docs/superpowers/specs/2026-11-29-public-launch-design.md`. Visual reference only (not merged): branch `spike/uber-style`, worktree `~/bikeshare-ops-console-spike` (`web/src/index.css`, `web/src/theme.ts`, `web/src/rider/*`, `web/src/operator/*`).

## Global Constraints

- No new runtime/dev dependencies (Python or npm). Auth uses stdlib `hashlib.scrypt`, `hmac`, `secrets`. Caddy comes from Ubuntu's apt repo on the server only.
- Look: Uber-*inspired*, never copied — no Uber logo/wordmark/Uber Move font/exact Uber colors/ride imagery. No Citi Bike/Lyft names, logos or colors in UI branding. Footer on every tab: "Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or Lyft."
- Font: Figtree (Google Fonts). Basemaps: light `https://tiles.openfreemap.org/styles/positron`, dark `https://tiles.openfreemap.org/styles/dark` (overridable by `VITE_MAP_STYLE_URL` / `VITE_MAP_STYLE_URL_DARK`).
- Status colors only for attention states; healthy (`ok`) stations are small neutral grey dots.
- Visitors can never change real data; demo acknowledgments never call the server and show "Demo: your acknowledgments aren't saved".
- Admin token: HMAC-SHA256, 12 h default lifetime, sent as `Authorization: Bearer <token>`; no cookies.
- History endpoint stays one station, ≤ 6 h. Rider saved stations live only in the visitor's localStorage.
- Oracle: Free Tier only; never create non-Always-Free resources; no reserved public IPs.
- Stop for the owner's explicit OK before: saving the Oracle security-list rule, pushing to `main`, and any other hard-to-undo or outward-facing step.
- Every commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Small commits, one concern each.
- Tests: `TEST_DATABASE_URL=postgresql:///opsconsole_test uv run pytest`, `uv run ruff check .`, `cd web && npx vitest run && npm run build`.

## Review Focus

1. **Admin not configured** (no `ADMIN_PASSWORD_HASH`/`ADMIN_TOKEN_SECRET`): API starts, login returns 503 with a clear message, ack returns 401 — never 500. Test: Task 2 `test_login_503_when_admin_not_configured`.
2. **localStorage unavailable** (private browsing, blocked storage): theme toggle and Rider saving still work for the page view and nothing throws. Tests: Task 4 `theme works when storage throws`, Task 7 `saving works when storage throws`.
3. **Admin token expires while the page is open**: an ack gets 401 → the UI clears the token, says "Session expired — sign in again", and falls back to demo mode; no silent failure. Test: Task 6 `expired token falls back to demo with a message`.
4. **Spoofed `X-Forwarded-For`** from a non-proxy client must not dodge rate limits; the header is trusted only from 127.0.0.1 (Caddy). Test: Task 3 `test_forwarded_header_ignored_from_untrusted_peer`.
5. **Pages build pointing at the wrong API** (missing/HTTP `VITE_API_BASE` in production) would load an empty site: the Pages workflow fails the build if `VITE_API_BASE` isn't `https://…`. Test: Task 8 Step 3 guard.

---

## File Structure

```
src/opsconsole/
  alerts.py            # modify: format_minutes + use in reason_text
  auth.py              # new: hash_password, verify_password, issue_token, verify_token
  ratelimit.py         # new: RateLimiter + client_ip
  config.py            # modify: admin_* and rate-limit settings
  api/app.py           # modify: /api/admin/login, /api/admin/check, ack requires token, rate limit
  __main__.py          # modify: `hash-password` subcommand
tests/ test_alerts.py, test_auth.py (new), test_ratelimit.py (new), test_api.py, test_config.py, test_cli.py
web/
  index.html           # Figtree font links
  vite.config.ts       # base from VITE_BASE
  src/theme.ts         # new: theme store
  src/auth.ts          # new: admin token store + login/logout
  src/api.ts           # modify: postAck(id, note, token), login(), checkToken()
  src/App.tsx          # top bar, theme toggle, footer Admin link, routes (Rider/Operator/Planner)
  src/index.css        # rewritten design system (light + dark)
  src/planner/PlannerView.tsx
  src/operator/*       # restyle, grouped list, fly-to, compact detail, demo/admin ack
  src/rider/riderModel.ts, src/rider/RiderView.tsx
  src/admin/AdminLogin.tsx
.github/workflows/pages.yml   # new
deploy/Caddyfile, deploy/opsconsole-api.service, deploy/set-admin-password.sh   # new
deploy/opsconsole.env.example, docs/deploy.md, README.md                       # modify
```

---

### Task 1: Readable durations in alert reasons

**Files:** Modify `src/opsconsole/alerts.py`; Test `tests/test_alerts.py`

**Interfaces:** Produces `format_minutes(m: int) -> str`: `"<1 min"` for 0, `"N min"` for 1–59, `"H h"` when minutes divide evenly, else `"H h M min"`. `reason_text` uses it for every `{minutes}` (empty, full, stale, feed_stale, and the empty/full clearing variant). Draining's `"in {window} min"` uses it too.

- [ ] **Step 1: Failing tests**
```python
@pytest.mark.parametrize("m,expected", [(0, "<1 min"), (1, "1 min"), (59, "59 min"), (60, "1 h"), (876, "14 h 36 min"), (1440, "24 h")])
def test_format_minutes(m, expected): assert format_minutes(m) == expected
def test_reason_text_uses_readable_durations():
    assert reason_text("empty", minutes=876, drop=None, window=30) == "0 bikes for 14 h 36 min while renting"
    assert reason_text("full", minutes=90, drop=None, window=30, clearing=True) == "0 open docks for 1 h 30 min while returning · clearing"
    assert reason_text("feed_stale", minutes=120, drop=None, window=30) == "feed not updated for 2 h"
```
Update existing reason-text tests whose expected strings change (only values ≥ 60 change).
- [ ] **Step 2:** `uv run pytest tests/test_alerts.py -v` → FAIL (`format_minutes` missing).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full suite + ruff green.
- [ ] **Step 5: Commit** `feat: readable durations in alert reasons`.

---

### Task 2: Admin login and protected acknowledge

**Files:** Create `src/opsconsole/auth.py`; Modify `config.py`, `api/app.py`, `__main__.py`; Test `tests/test_auth.py`, `tests/test_api.py`, `tests/test_config.py`, `tests/test_cli.py`

**Interfaces:**
- `auth.hash_password(password: str) -> str` → `"scrypt$n=16384,r=8,p=1$<salt_b64>$<hash_b64>"` (16-byte random salt, 32-byte key). `auth.verify_password(password: str, stored: str) -> bool` (constant-time compare; malformed `stored` → False).
- `auth.issue_token(secret: str, *, now: datetime, ttl_hours: int) -> tuple[str, datetime]` → token `"<expiry_unix>.<hex_hmac_sha256(secret, expiry_unix)>"`, and the expiry. `auth.verify_token(secret: str, token: str, *, now: datetime) -> bool` (False when expired, malformed, or bad signature; constant-time compare).
- Settings: `admin_password_hash: str | None = None`, `admin_token_secret: str | None = None` (min 32 chars when set, else ConfigError), `admin_token_hours: int = 12` (1–168).
- API: `POST /api/admin/login` body `{"password": str ≤ 200}` → 200 `{"token", "expires_at"}`; 401 `{"detail": "Wrong password"}`; 503 `{"detail": "Admin login is not configured"}` when either setting is missing. `GET /api/admin/check` with Bearer → 200 `{"ok": true}` or 401. `POST /api/exceptions/{id}/ack` requires a valid Bearer token → 401 `{"detail": "Admin sign-in required"}` before any DB work.
- CLI: `python -m opsconsole hash-password` prompts twice with `getpass` (no echo), refuses mismatches/empty, prints the hash only.

- [ ] **Step 1: Failing tests** — `tests/test_auth.py`:
```python
def test_hash_and_verify(): h = hash_password("correct horse"); assert verify_password("correct horse", h) and not verify_password("wrong", h)
def test_hashes_are_salted(): assert hash_password("x") != hash_password("x")
def test_verify_rejects_malformed(): assert not verify_password("x", "garbage")
def test_token_roundtrip_and_expiry():
    tok, exp = issue_token("s"*32, now=T0, ttl_hours=12)
    assert verify_token("s"*32, tok, now=T0 + timedelta(hours=11)) and not verify_token("s"*32, tok, now=T0 + timedelta(hours=13))
def test_token_rejects_tamper_and_wrong_secret(): ...  # flip a char → False; other secret → False
```
`tests/test_api.py` additions (app built with admin settings via `dataclasses.replace`):
```python
def test_login_ok_and_ack_with_token(...)          # login → token; ack with Bearer → 200
def test_login_wrong_password_401(...)
def test_login_503_when_admin_not_configured(...)   # Review Focus 1; ack → 401
def test_ack_without_or_with_bad_token_401(...)     # no header, "Bearer junk", expired token
def test_admin_check(...)
```
Config tests for the three settings; CLI test: monkeypatch `getpass.getpass` → prints a string that `verify_password` accepts.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement (get "now" from wall clock in the API; inject a clock in tests via `create_app(..., now=...)` or monkeypatch — implementer's choice). **Step 4:** Full suite green. **Step 5: Commit** `feat: admin login guards acknowledge`.

---

### Task 3: Per-IP rate limiting

**Files:** Create `src/opsconsole/ratelimit.py`; Modify `config.py`, `api/app.py`; Test `tests/test_ratelimit.py`, `tests/test_api.py`

**Interfaces:** `class RateLimiter(per_minute: int, *, clock=time.monotonic)` with `allow(key: str) -> bool` (token bucket, capacity = per_minute, refill per_minute/60 per second; bounded memory — evict idle keys after 10 min). `client_ip(request, trusted_proxies=("127.0.0.1", "::1")) -> str` uses the first `X-Forwarded-For` hop only when the direct peer is trusted. Settings `rate_limit_per_minute: int = 120`, `login_rate_limit_per_minute: int = 10`. Middleware applies the general limit to all `/api/*` HTTP requests and the login limit additionally to `/api/admin/login`; over limit → 429 `{"detail": "Too many requests — slow down"}` with `Retry-After`. WebSocket unaffected (has its own cap).

- [ ] **Step 1: Failing tests:** `test_allows_up_to_limit_then_blocks`, `test_refills_over_time` (fake clock), `test_keys_are_independent`, `test_forwarded_header_trusted_from_proxy`, `test_forwarded_header_ignored_from_untrusted_peer` (Review Focus 4), API `test_login_rate_limited_after_10`, `test_general_limit_returns_429_with_retry_after`.
- [ ] **Steps 2–4** RED → implement → GREEN. **Step 5: Commit** `feat: per-IP rate limiting`.

---

### Task 4: Design system, theme and app shell

**Files:** Modify `web/index.html`, `web/src/index.css`, `web/src/App.tsx`; Create `web/src/theme.ts`, `web/src/planner/PlannerView.tsx`; Test `web/src/theme.test.ts`, `web/src/App.test.tsx`

**Interfaces:** `theme.ts`: `type Theme = "light" | "dark"`, `currentTheme(): Theme` (stored choice else OS), `toggleTheme(): void` (persists `ops-theme` in localStorage inside try/catch; flips even when storage throws), `useTheme(): Theme`. `App` sets `document.documentElement.dataset.theme` in an effect from `useTheme()` (React owns it). Top bar: brand mark + "Bikeshare Ops", pill tabs Rider/Operator/Planner (`aria-current`), theme toggle button labelled "Switch to dark mode"/"Switch to light mode". Footer: the not-affiliated line + "Admin" button (opens Task 6's login). `PlannerView`: heading "Planner" and text "Availability forecasts are coming soon." plus one sentence: "This view will predict which stations will run empty or full in the next 15–60 minutes." Design tokens per the spike (`--color-*`, `--radius`, `--shadow`, `--topbar`), light on `:root`, dark on `:root[data-theme="dark"]`; healthy dot token `--color-ok` neutral grey.

- [ ] **Step 1: Failing tests:** `theme defaults to OS preference`, `toggle flips and persists`, `theme works when storage throws` (Review Focus 2), `App sets html data-theme and updates on toggle`, `Planner shows coming-soon copy`, `footer shows not-affiliated line and Admin button`.
- [ ] **Steps 2–4.** **Step 5: Commit** `feat: design system, theme toggle and app shell`.

---

### Task 5: Operator view restyle and refinements

**Files:** Modify `web/src/operator/{OperatorView,AlertList,StationDetail,StationMap,CountStrip}.tsx`, `web/src/operator/{model,mapData}.ts`; Tests alongside.

**Interfaces:**
- Layout: map full-bleed; floating left column (status card with "Live · updated …" pulse + total stations, banners, count grid) and floating right "Needs attention" panel with count badge.
- `model.GROUP_ORDER: AlertKind[] = ["feed_stale", "empty", "full", "draining", "stale"]`; `AlertList` renders one section per non-empty kind with a sticky header `<kind label> <count>`, rows: colored dot, name, duration without the word "open".
- `StationDetail`: reason (server text), stat boxes Bikes / E-bikes / Docks (`docks/capacity`), "Reported … · last 6 h", 40px sparkline, note `<input>` + Acknowledge on one row (ack behavior wired in Task 6).
- `StationMap`: uses `useTheme()`; on theme change after mount calls `setStyle(url, { diff: false })` (station layer re-added on `style.load`); when `selectedStationId` changes to a known station, `flyTo({ center: [lon, lat], zoom: max(current, 14), padding: { top: 40, bottom: 40, left: 360, right: 420 }, duration: 900 })`; `circleRadiusExpression()` interpolates by zoom: z10 → ok/inactive 1.6, others 4.5; z14 → 4 and 9.
- Mobile (< 900 px): panels stack below a 55vh map.

- [ ] **Step 1: Failing tests:** `groups alerts by kind with counts in GROUP_ORDER`, `row shows duration without "open"`, `detail shows three stat boxes`, `selecting a station flies the map to it` (fake map records flyTo args), `theme change swaps the basemap without recreating the map`, `radius expression scales with zoom`.
- [ ] **Steps 2–4.** Update existing operator tests to the new markup. **Step 5: Commit** `feat: map-first operator view with grouped alerts and fly-to`.

---

### Task 6: Demo mode and admin sign-in in the UI

**Files:** Create `web/src/auth.ts`, `web/src/admin/AdminLogin.tsx`; Modify `web/src/api.ts`, `web/src/operator/StationDetail.tsx`, `web/src/operator/OperatorView.tsx`, `web/src/App.tsx`; Tests alongside.

**Interfaces:**
- `api.login(password): Promise<{ token: string; expires_at: string }>` (throws `HttpError` with `status`); `api.checkToken(token): Promise<boolean>`; `api.postAck(id, note, token)` sends `Authorization: Bearer`; non-2xx throws `HttpError { status }` (replace message-string matching; update `ackErrorMessage` to use `status === 409`).
- `auth.ts`: token kept in sessionStorage (try/catch) + memory; `useAdmin(): { token: string | null; signIn(password): Promise<void>; signOut(): void; expire(): void }`; on load, a stored token is validated with `checkToken` and dropped if invalid.
- `AdminLogin`: modal dialog (focus-trapped, Escape closes) with a password field; errors "Wrong password", "Too many attempts — try again in a minute", "Admin login isn't set up on this server"; on success shows "Signed in as admin" chip in the top bar with "Sign out".
- Ack behavior in `StationDetail`: with a token → real `postAck`; on 401 → `expire()` and show "Session expired — sign in again", then behave as demo. Without a token → **demo**: record `{ acknowledgedAt: now, note }` in OperatorView state keyed by alert id (never calls the server), show "Acknowledged just now" + the note + "Demo: your acknowledgments aren't saved". Demo state resets on reload.

- [ ] **Step 1: Failing tests:** `demo ack never calls the server and shows the demo note`, `admin ack calls postAck with the bearer token`, `expired token falls back to demo with a message` (Review Focus 3), `login dialog shows wrong-password error`, `login success shows admin chip and sign out clears it`, `409 shows "This alert already closed."` via `HttpError.status`.
- [ ] **Steps 2–4.** **Step 5: Commit** `feat: visitor demo mode and admin sign-in`.

---

### Task 7: Rider tab

**Files:** Create `web/src/rider/riderModel.ts`, `web/src/rider/RiderView.tsx`; Modify `web/src/App.tsx` (route `#/` → `RiderView`); Tests alongside.

**Interfaces:** `riderModel`: `type Saved = { id: string; label: string; example?: boolean }`; `LOW_THRESHOLD = 2`; `loadSaved(): Saved[] | null` / `storeSaved(saved: Saved[]): void` (key `rider-saved`, examples never stored, try/catch); `distanceM(a, b): number` (haversine, meters); `formatDistance(m): string` (`< 0.1 mi` → feet, else `0.1 mi` precision); `nearby(from, all, need: "bikes" | "docks", n = 3)` (excludes self, uninstalled, not renting; requires > LOW_THRESHOLD of the need; nearest first); `exampleStations(all): Saved[]` (nearest installed station to Union Square 40.7359,-73.9906; Grand Central 40.7527,-73.9772; Brooklyn Bridge Park 40.7003,-73.9961, labels `"Example · Union Square"` etc.); `riderStatus(s): { tone: "ok"|"warn"|"bad"|"off"; text }` with texts exactly: "Not in service", "No bikes right now", "No open docks", "Low on bikes", "Few open docks", "Emptying fast", "Looks good" (that precedence). `RiderView` as spiked: map (shared `StationMap`), floating left panel "My stations" with live status, example hint "These are examples. Tap any station on the map to save your own.", save card (label ≤ 24 chars, default "Saved"; saving replaces examples), station cards (label, name, three big numbers, status, nearby list when low, "Reported …", Remove for non-examples), tapping a card or alternative flies the map.

- [ ] **Step 1: Failing tests:** model — status precedence table, nearby ordering/filters, distance formatting, examples labeled and not persisted, `saving works when storage throws` (Review Focus 2); view — first visit shows 3 examples, saving a station replaces examples and persists, remove works, low station shows nearby list.
- [ ] **Steps 2–4.** **Step 5: Commit** `feat: Rider tab with saved stations and nearby alternatives`.

---

### Task 8: Production build and Pages workflow

**Files:** Modify `web/vite.config.ts`; Create `.github/workflows/pages.yml`

**Interfaces:** Vite `base: process.env.VITE_BASE ?? "/"`. Workflow `pages.yml`: on push to `main` + `workflow_dispatch`; permissions `pages: write`, `id-token: write`, `contents: read`; job builds `web/` with Node 20 (`npm ci`, `npx vitest run`, `npm run build`) using env `VITE_BASE=/bikeshare-ops-console/` and `VITE_API_BASE=${{ vars.API_BASE }}` (repository variable, set in Task 10), uploads `web/dist` with `actions/upload-pages-artifact`, deploys with `actions/deploy-pages`.

- [ ] **Step 1:** Local check: `cd web && VITE_BASE=/bikeshare-ops-console/ VITE_API_BASE=https://example.test npm run build` → `dist/index.html` references `/bikeshare-ops-console/assets/…` and the maplibre worker asset.
- [ ] **Step 2:** Write the workflow.
- [ ] **Step 3:** Guard (Review Focus 5): a workflow step before build fails with a clear message unless `VITE_API_BASE` starts with `https://`.
- [ ] **Step 4:** No workflow linter is added (no new deps); the workflow is proven by its first run in Task 10 Step 8. **Step 5: Commit** `ci: build and deploy the site to GitHub Pages`.

---

### Task 9: Server deploy files and docs

**Files:** Create `deploy/Caddyfile`, `deploy/opsconsole-api.service`, `deploy/set-admin-password.sh`; Modify `deploy/opsconsole.env.example`, `docs/deploy.md`, `README.md`

**Interfaces:**
- `Caddyfile`: site `{$API_HOST}` (env, e.g. `129-80-221-210.sslip.io`), `encode gzip`, `reverse_proxy /api/* 127.0.0.1:8000`, `respond 404` for everything else, security headers (`Strict-Transport-Security`, `X-Content-Type-Options nosniff`, `Referrer-Policy no-referrer`).
- `opsconsole-api.service`: same user/hardening/EnvironmentFile as the poller unit; `ExecStart=/opt/opsconsole/.venv/bin/python -m opsconsole api`; `Restart=always`; binds 127.0.0.1:8000 via `API_HOST`/`API_PORT`.
- `set-admin-password.sh` (run as root, interactive, `set -euo pipefail`): reads the password twice with `read -rs`, computes the hash with `/opt/opsconsole/.venv/bin/python -c 'from opsconsole.auth import hash_password; …'` reading the password from **stdin** (never argv), generates `ADMIN_TOKEN_SECRET` with `openssl rand -hex 32` if absent, and rewrites those two lines in `/etc/opsconsole.env` (keeps 600 root:root), then `systemctl restart opsconsole-api`.
- `opsconsole.env.example`: add `CORS_ORIGINS=https://rachelkph.github.io`, `ADMIN_PASSWORD_HASH=`, `ADMIN_TOKEN_SECRET=`, `ADMIN_TOKEN_HOURS=12`, `API_HOST=127.0.0.1`, `API_PORT=8000`.
- `docs/deploy.md`: new section "14. Public API over HTTPS" (Caddy install from Ubuntu apt, Caddyfile, opening 80/443 in iptables with `iptables-persistent` and in the Oracle security list, API service, admin password, checks).
- `README.md`: live link `https://rachelkph.github.io/bikeshare-ops-console/#/operator`, architecture update (Pages → Caddy → API → Postgres ← poller), demo vs admin explanation, status table (Phase 0 done on server; 1A done; new look + Rider done; public launch done — **only after Task 10 verifies it**, mark "in progress" until then).
- [ ] **Step 1:** Write files. **Step 2:** `bash -n deploy/set-admin-password.sh`. **Step 3:** Caddyfile validated in Task 10 with `caddy validate`. **Step 4: Commit** `ops: Caddy, API service and admin password script`.

---

### Task 10: Rollout (controller-run, live systems)

Run by the controller with SSH (`ssh -i ~/.ssh/opsconsole_vm ubuntu@129.80.221.210`, passwordless sudo) and the owner's Chrome. **STOP points marked ⏸ need the owner's explicit OK.**

- [ ] **Step 1:** Final whole-branch review clean (subagent-driven process).
- [ ] **Step 2:** Enable Pages with Actions as the source: `gh api -X POST repos/rachelkph/bikeshare-ops-console/pages -f build_type=workflow`; set repo variable `gh variable set API_BASE --body https://129-80-221-210.sslip.io`. Done before the push below so the first Pages run (triggered by that push) already has `API_BASE` set and Pages enabled, instead of failing Task 8 Step 3's guard on a red first run.
- [ ] **Step 3 ⏸:** Owner OK to merge `phase-1l-launch` into `main` and push (publishes code; triggers CI and Pages).
- [ ] **Step 4 ⏸:** Oracle security list: add ingress TCP 80 and 443 from 0.0.0.0/0 on the subnet's default security list (via owner's Chrome); show the rule before saving.
- [ ] **Step 5:** Server: `git pull` main in `/opt/opsconsole`, `uv sync --frozen`, `migrate`, restart poller; `apt install -y caddy iptables-persistent`; insert ACCEPT rules for 80/443 before the REJECT and `netfilter-persistent save`; idempotently append `CORS_ORIGINS=https://rachelkph.github.io`, `API_HOST=127.0.0.1`, `API_PORT=8000` to `/etc/opsconsole.env` (only the keys not already present; keep it `root:root 600` — see docs/deploy.md Step 14d, needed because this server's env file predates those settings); install Caddyfile with `API_HOST=129-80-221-210.sslip.io` and `caddy validate`; install and enable `opsconsole-api.service`; restart Caddy.
- [ ] **Step 6 ⏸ (owner types the password):** the root-owned copy that deploy.md 14f installs, not the repo path: `! ssh -t -i ~/.ssh/opsconsole_vm ubuntu@129.80.221.210 sudo /usr/local/sbin/set-admin-password`.
- [ ] **Step 7: Verify:** `curl -sI https://129-80-221-210.sslip.io/api/stations/live` → 200 with valid cert; CORS header for the Pages origin; ack without token → 401; login → token; WS through Caddy (a quick Python websockets client receives a poll); if the sslip.io certificate fails, switch to the DuckDNS fallback (owner signs in once) and re-run.
- [ ] **Step 8:** Re-run the Pages workflow; open `https://rachelkph.github.io/bikeshare-ops-console/#/operator` in a fresh Chrome tab: live data, light/dark, grouped alerts, fly-to, demo ack; `#/` Rider first visit + save; admin sign-in + a real ack; phone-width check; screenshots for the README.
- [ ] **Step 9:** Stop the Mac poller (`launchctl bootout gui/$(id -u)/com.bikeshare-ops-console.poller` and `.maintain`), leaving the server as the only collector; note in `docs/data-notes.md`.
- [ ] **Step 10 ⏸:** README status → "public launch: done" with the live link and screenshot; commit on `main`, show the owner the diff, push after their OK.
- [ ] **Step 11:** Delete the spike: `git worktree remove ~/bikeshare-ops-console-spike && git branch -D spike/uber-style`.
