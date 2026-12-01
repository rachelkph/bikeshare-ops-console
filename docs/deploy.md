# Deploying the poller

This runs the Phase 0 poller (and its maintenance, staleness-check and
backup jobs) unattended on a small Ubuntu 24.04 VM, under systemd. Follow
the steps in order; each one assumes the ones before it are done. Every
command block is meant to be pasted as-is.

Everything runs as a dedicated, unprivileged `opsconsole` user, from
`/opt/opsconsole`, reading secrets from `/etc/opsconsole.env` (mode `600`,
owned by `root`). The repo's unit files live in `deploy/`.

Some of this has not been run end to end on a real VM yet (marked
**UNVERIFIED** where it matters). If a command doesn't behave as described,
stop and fix the doc before carrying on.

## 0. On your Mac: publish the repo to GitHub

The server clones the code from GitHub, so it has to be there first. The
code currently lives only on your Mac, on the `phase-0-poller` branch, and
the existing commits carry your Mac's hostname-based email address
(something like `you@Your-Mac.lan`). Since the repo will be public, switch to GitHub's
private "noreply" address and rewrite the existing commits to use it
**before** the first push (once pushed, history is public for good).

**0a. Get your noreply address.** On github.com: your avatar → Settings →
Emails. Tick **Keep my email address private** (and, recommended, **Block
command line pushes that expose my email**). That page then shows your
noreply address, of the form `12345678+rachelkph@users.noreply.github.com`.
Copy it.

**0b. Set your git identity.** In Terminal:

```bash
cd ~/bikeshare-ops-console
git status
git config --global user.name "your-github-username"
```

`git status` should say `nothing to commit, working tree clean`; if it
doesn't, commit or stash first.

Paste this next line on its own, then paste your noreply address at the
prompt and press Enter:

```bash
printf 'Paste your GitHub noreply address, then press Enter: '; read -r gh_email
```

Then:

```bash
case "$gh_email" in *@users.noreply.github.com) git config --global user.email "$gh_email" && echo "user.email set" ;; *) echo "Not a noreply address - nothing changed. Re-run the previous block." ;; esac
git config --global user.email
```

The last line must print your noreply address.

**0c. Merge the branch into `main` and rewrite every commit's author.**
`main` currently holds only the first commit, which is also where
`phase-0-poller` starts, so the merge is a plain fast-forward. The rewrite
then re-creates every commit on `main` with your new identity (contents
and messages unchanged; author dates become "now"). A backup branch keeps
the old history until you're happy:

```bash
cd ~/bikeshare-ops-console
git switch main
git merge --ff-only phase-0-poller
git branch pre-rewrite-backup
git rebase --root --exec 'git commit --amend --no-edit --reset-author'
```

Check it worked:

```bash
git log --format='%an <%ae> | %cn <%ce>' | sort | uniq -c
git diff pre-rewrite-backup main --stat
```

The first command must print exactly **one** line, with your noreply
address in both places. The second must print **nothing** (the files are
identical; only authorship changed). Then point the old branch name at the
rewritten history so it doesn't hold the old addresses:

```bash
git branch -f phase-0-poller main
```

(Once the push below has succeeded you can delete the backup with
`git branch -D pre-rewrite-backup`. It is never pushed.)

**0d. Create the GitHub repo.** On github.com → **New repository**: owner
`rachelkph`, name `bikeshare-ops-console`, **Public**. Leave "Add a
README", ".gitignore" and "license" all **off** — the repo must be empty so
the first push is clean.

**0e. Push.**

```bash
cd ~/bikeshare-ops-console
git remote add origin https://github.com/rachelkph/bikeshare-ops-console.git
git push -u origin main
```

If git asks for a password, GitHub does not accept your account password
here: use a personal access token (GitHub → Settings → Developer settings
→ Personal access tokens), or install the GitHub CLI and run
`gh auth login` first. If the push is rejected with "push declined due to
email privacy restrictions", step 0c didn't take — rerun its checks.

## 1. Create the VM

Pick a free-tier Ubuntu 24.04 instance (e.g. Oracle Cloud's Always Free
tier). The spec calls out several things as **UNVERIFIED — check at
signup**, because they change and vary by account/region:

- which shapes are actually free right now, and their CPU/RAM/disk limits.
- whether ARM (Ampere) capacity is available in your chosen region (it is
  often the only free shape with enough RAM, and regions can be out of
  capacity for new signups).
- the provider's idle-instance reclamation policy. Find out specifically
  what counts as "idle" (e.g. CPU, network and memory utilization over
  some number of days). Don't count on the poller keeping the VM busy
  enough: it sleeps almost all the time, so it is unlikely to clear a
  utilization bar on its own. The real protections are (a) the off-server
  backup (Step 7's nightly backup plus the upload tool from Step 11), so
  losing the VM doesn't cost you the history, and (b) an account or plan
  type that is exempt from reclamation, if your provider offers one (e.g.
  upgrading to a paid account that still uses only free resources) —
  check at signup.

Once the VM exists, SSH in and keep the rest of this doc as your checklist.
The commands below assume the default `ubuntu` login user.

## 2. Install PostgreSQL and uv

```bash
sudo apt update
sudo apt install -y postgresql-16 git curl
```

Ubuntu 24.04's own repos ship PostgreSQL 16, so no extra apt repository is
needed. `postgresql-16` pulls in `pg_dump`/`pg_restore` too (used in Steps
7 and 12).

Install [uv](https://docs.astral.sh/uv/) system-wide (not per-user), into
`/usr/local/bin`, so any user — including the unprivileged `opsconsole`
account created next — can run it. The installer runs under `sudo`
because `/usr/local/bin` is owned by root:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
uv --version
```

`uv --version` should print a version number.

## 3. Create the database and the `opsconsole` role

First generate a password and keep it somewhere safe (a password manager);
you'll need it twice — once in this step and once in Step 5:

```bash
openssl rand -hex 24
```

(Hex is deliberate: it contains no characters that need escaping inside a
`postgresql://` URL.)

Create the role. This prompts twice for the password — paste the one you
just generated. Paste this command **on its own** (anything pasted after it
would be read as the password):

```bash
sudo -u postgres createuser --pwprompt opsconsole
```

Then create the database, owned by that role:

```bash
sudo -u postgres createdb -O opsconsole opsconsole
```

The password never appears on a command line (so it isn't in your shell
history or the process list). A stock Ubuntu install already allows
password (`scram-sha-256`) auth over TCP to `127.0.0.1`/`::1` (see
`pg_hba.conf`), which is what a `DATABASE_URL` using `localhost` uses, so
no `pg_hba.conf` edits are needed.

## 4. Create the `opsconsole` system user and clone the repo

```bash
sudo mkdir -p /opt/opsconsole
sudo useradd --system --no-create-home --home-dir /opt/opsconsole \
    --shell /usr/sbin/nologin opsconsole
sudo chown opsconsole:opsconsole /opt/opsconsole
```

Clone `main` into that (empty) directory and build the virtualenv. The
`cd` matters: `sudo -u opsconsole` keeps your current directory, and the
`opsconsole` user can't read your home directory, which can make git and
uv fail.

```bash
cd /opt/opsconsole
sudo -u opsconsole git clone --branch main https://github.com/rachelkph/bikeshare-ops-console.git /opt/opsconsole
sudo -u opsconsole uv sync --frozen
```

`uv sync --frozen` creates `/opt/opsconsole/.venv` (using Ubuntu's own
Python 3.12), matching the `ExecStart` path in the unit files — don't move
or rename this directory without updating `deploy/*.service` to match.

## 5. Write `/etc/opsconsole.env` and install the admin helper

```bash
sudo install -m 600 -o root -g root \
    /opt/opsconsole/deploy/opsconsole.env.example /etc/opsconsole.env
sudo nano /etc/opsconsole.env
```

On the `DATABASE_URL` line, replace `CHANGE_ME` with the password from
Step 3, and review the other values — `deploy/opsconsole.env.example`
documents each one inline, including the two you still need to decide
(`HEARTBEAT_URL`, `BACKUP_UPLOAD_CMD`; see Step 11). Save with Ctrl-O,
Enter, then exit with Ctrl-X. Check the placeholder is gone and the
permissions are right:

```bash
sudo grep -q CHANGE_ME /etc/opsconsole.env && echo "STILL CONTAINS CHANGE_ME - edit it again" || echo "ok: placeholder replaced"
sudo stat -c '%a %U:%G' /etc/opsconsole.env
```

Expect `ok: placeholder replaced` and `600 root:root`.

systemd's `EnvironmentFile=` reads this file as root before starting each
service as the unprivileged `opsconsole` user, so `opsconsole` itself never
needs (and does not have) read access to it.

To run the CLI by hand (`migrate`, `poll --once`, `report`,
`check-staleness`, `maintain`) the same way the services do, the repo ships
a small helper, `deploy/opsconsole-admin`. It uses `systemd-run` to run one
command as `opsconsole`, with `/etc/opsconsole.env` loaded by systemd and
your terminal attached. Install a root-owned copy (root runs it via
`sudo`, so it must not be a file the `opsconsole` user could edit):

```bash
sudo install -m 755 -o root -g root /opt/opsconsole/deploy/opsconsole-admin /usr/local/sbin/opsconsole-admin
sudo /usr/local/sbin/opsconsole-admin --help
```

`--help` should print the CLI's usage text. From here on, every by-hand
command looks like `sudo /usr/local/sbin/opsconsole-admin <command>`.

**Exit codes.** Each command's exit code is the helper's exit code. To see
it, run `echo $?` straight after the command:

| exit code | meaning |
|---|---|
| `0` | success (for `check-staleness`: the collection is fresh) |
| `1` | `check-staleness` found the collection stale, or `poll --once` failed |
| `2` | configuration error: a missing or invalid setting in `/etc/opsconsole.env` (the message names it) |
| `3` | database error: can't connect (bad `DATABASE_URL`/password, Postgres down) or a query failed |

## 6. Run migrations and one test poll

```bash
sudo /usr/local/sbin/opsconsole-admin migrate
echo $?
```

Expect one or more migration filenames printed (or `up to date` on a
rerun), then `0`. Exit code `3` means a database problem (wrong password
in `DATABASE_URL`, Postgres not reachable) — recheck Steps 3 and 5 before
going further.

Then do a single poll end to end (feed → database), before turning on the
always-on poller:

```bash
sudo /usr/local/sbin/opsconsole-admin poll --once
echo $?
```

It logs one `poll ok: stations_seen=… rows_inserted=…` line and exits `0`.
Exit `1` means the poll failed; the log line above it says why (network,
feed, or database).

## 7. Install and enable the systemd units (including nightly backups)

```bash
sudo cp /opt/opsconsole/deploy/opsconsole-*.service \
        /opt/opsconsole/deploy/opsconsole-*.timer \
        /etc/systemd/system/
sudo systemctl daemon-reload
```

Create the backup directory before enabling the backup timer (the backup
unit's `ReadWritePaths` only grants write access to this one path):

```bash
sudo mkdir -p /var/backups/opsconsole
sudo chown opsconsole:opsconsole /var/backups/opsconsole
sudo chmod 750 /var/backups/opsconsole
```

Enable the poller service (it runs continuously) and the three timers
(their `*.service` units are `Type=oneshot` and run only when triggered —
don't enable those directly):

```bash
sudo systemctl enable --now opsconsole-poller.service
sudo systemctl enable --now opsconsole-maintain.timer
sudo systemctl enable --now opsconsole-staleness.timer
sudo systemctl enable --now opsconsole-backup.timer
```

Verify:

```bash
systemctl status opsconsole-poller.service
systemctl list-timers 'opsconsole-*'
```

Take one backup now rather than waiting for the night, and check it
landed:

```bash
sudo systemctl start opsconsole-backup.service
sudo ls -l /var/backups/opsconsole
```

Expect one `opsconsole-YYYYMMDD-HHMMSS.dump` file. (`backup.sh` writes to a
`.dump.partial` file and renames it only once `pg_dump` succeeds, so a
`*.dump` file is always a complete dump.)

The dump leaves out the rows of `forecast_profile` (the Planner's forecast
profile; the table itself is included). Those rows are a build artifact:
they're rebuilt on the Mac and loaded with `forecast-load` (see
`docs/forecast-backtest.md`, "Rebuilding"), so there's no need to back them
up every night.

## 8. Read logs

```bash
journalctl -u opsconsole-poller -f
```

follows the poller live (Ctrl-C to stop). The others:

```bash
journalctl -u opsconsole-maintain --since today
journalctl -u opsconsole-staleness --since "1 hour ago"
journalctl -u opsconsole-backup --since yesterday
systemctl --failed
```

A `check-staleness` failure (exit code 1) is expected to show up here as a
failed `opsconsole-staleness.service` run whenever the feed or poller has
actually gone stale — that's the mechanism working, not a bug. On its own
it is a local alert only (you have to look); the heartbeat in Step 11 is
what turns it into something that pages you. Heartbeat ping failures show
up as `heartbeat request failed` warnings in the staleness unit's journal.

## 9. First-day checks

Give it a full day before trusting it:

- Watch the journal for a while after first starting it
  (`journalctl -u opsconsole-poller -f`) and confirm there's no crash loop.
  You should see one line per poll, roughly `POLL_INTERVAL_SECONDS` apart,
  like `poll ok: stations_seen=2519 rows_inserted=… duplicates=0 skipped=0
  feed_last_updated=… duration_ms=…`, and no repeated tracebacks. A failed
  poll logs `poll failed` with a traceback, then `poll failed:
  stations_seen=None …`.
- Run the two read-only CLI checks and read their output:
  ```bash
  sudo /usr/local/sbin/opsconsole-admin report
  ```
  ```bash
  sudo /usr/local/sbin/opsconsole-admin check-staleness
  echo $?
  ```
  `report` should show a growing `snapshots` count and a `change_ratio`
  that looks plausible; `check-staleness` should print nothing and `echo
  $?` should print `0`.
- Once `opsconsole-maintain.timer` has fired at least once against real
  data (it runs daily at 09:15 UTC; `systemctl list-timers
  opsconsole-maintain.timer` shows the next run), or after running it once
  by hand:
  ```bash
  sudo /usr/local/sbin/opsconsole-admin maintain
  ```
  check how long the rollup is taking. Each run logs `maintenance:
  rolled_up=<n> purged=<n> window=<start>..<end> purge_cutoff=<time>` (in
  `journalctl -u opsconsole-maintain` for timer runs, or straight to your
  terminal for the by-hand run), and the gap between the unit's start/stop
  timestamps in the journal is its wall-clock time. A run normally re-rolls
  the 48 hours before the current hour; the very first run, and the first
  run after maintenance has been down for more than two days, reach
  further back to catch up (never further than `RETENTION_DAYS`), so they
  take longer. `purge_cutoff=None` means nothing has been rolled up yet,
  so nothing was purged. If the normal run starts creeping up as
  `station_snapshots` grows, get the actual query plan: the rollup SQL
  lives in `_ROLLUP_SQL` in `src/opsconsole/maintenance.py` — open a
  `psql` session (`sudo -u postgres psql -d opsconsole`), paste that SQL
  with `%(iv)s`, `%(start)s`, `%(end)s` substituted for real values (e.g.
  `300`, a recent hour boundary, and now), and prefix it with `EXPLAIN
  (ANALYZE, BUFFERS)` to see where the time and I/O actually go.

## 10. 24-hour soak checks

After the poller has run for 24 hours, collect these numbers (write them
into `docs/data-notes.md` under "Day-one measurements"). Each `psql`
command below runs as the `postgres` superuser, so it needs no password.

You'll likely see `could not change directory to "/home/ubuntu":
Permission denied` before each result. That's harmless: `psql` starts in
your current directory, which the `postgres` user can't read.

Snapshot rows collected, and the time span they cover:

```bash
sudo -u postgres psql -d opsconsole -c "select count(*), min(polled_at), max(polled_at) from station_snapshots;"
```

Disk used by the snapshot table (including its indexes):

```bash
sudo -u postgres psql -d opsconsole -c "select pg_size_pretty(pg_total_relation_size('station_snapshots'));"
```

Successful vs. failed polls (`t` = ok, `f` = failed):

```bash
sudo -u postgres psql -d opsconsole -c "select ok, count(*) from polls group by ok order by ok desc;"
```

And the app's own summary:

```bash
sudo /usr/local/sbin/opsconsole-admin report
```

`report`'s `first_polled_at`/`last_polled_at` come from the `polls` table
and include failed polls, so they won't exactly match the snapshot
`min`/`max` above (snapshots exist only for successful polls, and only for
stations whose values changed).

**90-day size estimate at a 60-second interval.** Per day at 60 s the
poller makes 1,440 polls, each inserting about `change_ratio ×
stations_seen` rows, so 90 days ≈ `bytes per snapshot row × change_ratio
× stations per poll × 1440 × 90`. This query does that arithmetic from
your measured numbers (bytes per row = current table size ÷ current row
count):

```bash
sudo -u postgres psql -d opsconsole -c "
select
  (select count(*) from station_snapshots) as snapshot_rows,
  pg_size_pretty(pg_total_relation_size('station_snapshots')) as size_now,
  round(sum(rows_inserted)::numeric / nullif(sum(stations_seen), 0), 4) as change_ratio,
  round(avg(stations_seen)) as stations_per_poll,
  pg_size_pretty((
    pg_total_relation_size('station_snapshots')::numeric
      / nullif((select count(*) from station_snapshots), 0)
    * sum(rows_inserted)::numeric / nullif(sum(stations_seen), 0)
    * avg(stations_seen) * 1440 * 90
  )::bigint) as est_90_days_at_60s
from polls where ok;"
```

The `change_ratio` measured at 300 s overstates the ratio you'll see at
60 s (fewer stations change within one minute than within five), so treat
`est_90_days_at_60s` as an upper bound. Compare it with the VM's free disk
(`df -h /`) before lowering `POLL_INTERVAL_SECONDS`.

**If you do switch 300 → 60 s**, write down the exact UTC time you
restarted the poller with the new value in `docs/data-notes.md` ("Poll
interval changes"). Maintenance re-rolls the last 48 hours with the *new*
interval, which caps each poll's weight at 2 × 60 s, so the 300-second
polls inside that window around the switch get counted as covering less
time than they really did: those hours' `minutes_observed` (and
`minutes_empty`/`minutes_full`) come out slightly low. The recorded switch
time tells you which hours to discount.

**Reboot check.** Confirm everything comes back on its own:

```bash
sudo reboot
```

Your SSH session drops. Wait a minute, SSH back in, then:

```bash
systemctl status opsconsole-poller
journalctl -u opsconsole-poller -b
systemctl list-timers 'opsconsole-*'
```

Expect the poller `active (running)`, `poll ok` lines in the journal since
boot (`-b`), and all three timers listed with a next run time.

## 11. Decisions you still need to make

Two things in this setup are deliberately left as placeholders — picking
them is a decision, not an engineering task, so don't let "it's not
configured yet" block you from shipping the rest:

1. **A dead-man's-switch heartbeat for `HEARTBEAT_URL`.** When it's set,
   the 5-minute staleness check (`opsconsole-staleness.timer`, running
   `check-staleness`) pings this URL — but only when it finds the
   collection fresh. So the pings stop, and the provider alerts you, if the
   poller dies, the database is down, the feed freezes (polls succeed but
   the data stops changing), or the whole VM is gone. A failed ping is
   logged as a warning in the staleness unit's journal and doesn't fail
   the check. Pick a
   dead-man's-switch provider (e.g. Healthchecks.io, Cronitor, Better
   Uptime, UptimeRobot's heartbeat monitors — there are several small free
   tiers) that emails/texts you specifically when pings *stop* arriving,
   create a check there expecting a ping every 5 minutes (with some grace
   period), and put its ping URL in `/etc/opsconsole.env`. Without this,
   staleness is only visible if you go looking (Step 8).
2. **An off-server backup upload tool for `BACKUP_UPLOAD_CMD`.** `deploy/
   backup.sh` dumps nightly to local disk on the VM and prunes anything
   older than 7 days, but a local-only backup doesn't survive losing the
   VM (including to the reclamation risk flagged in Step 1). Pick a way to
   copy the dump off-server — e.g. `rclone` to the free tier of some object
   storage, `restic`, or a simple `scp`/`rsync` to another machine you
   control — and set `BACKUP_UPLOAD_CMD` to a command that takes the dump
   file path as its last argument.

## 12. Restoring a backup

Restoring is destructive: it discards every row written after the dump was
taken, including anything the poller writes while it keeps running. It is
**not** a safe, non-destructive operation to run against a live database
— treat any data newer than the dump as lost once you do this.

To restore the most recent local backup onto the running database, first
stop everything that writes to the database, so nothing races the restore:

```bash
sudo systemctl stop opsconsole-poller.service
sudo systemctl stop opsconsole-maintain.timer
sudo systemctl stop opsconsole-staleness.timer
sudo systemctl stop opsconsole-backup.timer
```

Find the newest dump (the backup directory is readable only by root and
`opsconsole`, hence the `sudo sh -c`), and check the name it printed:

```bash
latest=$(sudo sh -c 'ls -t /var/backups/opsconsole/*.dump | head -1')
echo "$latest"
```

Then restore it:

```bash
sudo cat "$latest" | sudo -u postgres pg_restore --clean --if-exists --single-transaction --no-owner --role=opsconsole --dbname=opsconsole
echo $?
```

Expect `0`. How this works, and why it's done this way:

- It connects as the `postgres` superuser over the local socket, so it
  needs no password and doesn't read `/etc/opsconsole.env` at all. (That
  file is in systemd's `EnvironmentFile=` format, not shell syntax: a
  value with spaces, such as a `BACKUP_UPLOAD_CMD` with arguments, would
  be executed as a command if you `source`d it as root. Don't.)
- `--role=opsconsole --no-owner` makes every restored table owned by the
  `opsconsole` role, exactly as if the app had created it, whichever role
  owned the objects when the dump was taken.
- `sudo cat … |` feeds the dump in on stdin, because the `postgres` user
  can't read `/var/backups/opsconsole` itself.
- `--clean --if-exists` drops existing objects before recreating them.
  `--single-transaction` wraps the entire restore in one transaction, so if
  anything fails partway through, Postgres rolls back the whole restore
  instead of leaving the database half-restored (without it, `pg_restore`
  carries on past most errors and can leave a partial result).

Verify the restore before resuming normal service:

```bash
sudo /usr/local/sbin/opsconsole-admin report
```

Check that `last_polled_at` in the output matches what you expect from the
dump you just restored (not some older or, if something raced the restore,
unexpectedly newer time).

The restored `forecast_profile` is empty (backups leave its rows out, see
Step 7), so the Planner shows no forecast until you load the profile
again: copy `profile.csv` and `backtest.json` from the
Mac and run `forecast-load` exactly as for the first load. Then restart
everything:

```bash
sudo systemctl start opsconsole-poller.service
sudo systemctl start opsconsole-maintain.timer
sudo systemctl start opsconsole-staleness.timer
sudo systemctl start opsconsole-backup.timer
```

To restore onto a **fresh** VM (e.g. after losing the old one), there is
nothing running yet, so the stop/start steps above don't apply:

1. Repeat Steps 1-5 on the new VM (new instance, Postgres, `opsconsole` role
   and database, `opsconsole` system user, repo clone, `/etc/opsconsole.env`
   and the admin helper — a new password is fine, as long as Step 3 and
   `DATABASE_URL` in Step 5 match).
2. Create the backup directory (the same commands as in Step 7; running
   them again later is harmless):
   ```bash
   sudo mkdir -p /var/backups/opsconsole
   sudo chown opsconsole:opsconsole /var/backups/opsconsole
   sudo chmod 750 /var/backups/opsconsole
   ```
3. Copy the most recent `.dump` file from wherever `BACKUP_UPLOAD_CMD` sent
   it into your home directory on the new VM (how depends on the tool you
   picked in Step 11), keeping its `opsconsole-YYYYMMDD-HHMMSS.dump` name.
   Then move it into the backup directory:
   ```bash
   sudo mv ~/opsconsole-*.dump /var/backups/opsconsole/
   sudo chown opsconsole:opsconsole /var/backups/opsconsole/*.dump
   ```
4. Run the `latest=…`, `pg_restore` and `report` commands from above.
5. Run Step 6's `migrate` once more — it should print `up to date` if the
   dump already included every applied migration, or apply the handful it
   doesn't. (Skip Step 6's test poll.)
6. Continue with Step 7 onward (this is what enables and starts the units
   for the first time on this VM).

## 13. Updating

To deploy a new commit:

```bash
cd /opt/opsconsole
sudo -u opsconsole git pull
sudo -u opsconsole uv sync --frozen
sudo install -m 755 -o root -g root /opt/opsconsole/deploy/opsconsole-admin /usr/local/sbin/opsconsole-admin
sudo /usr/local/sbin/opsconsole-admin migrate
sudo systemctl restart opsconsole-poller.service
```

(The `install` line refreshes the admin helper in case it changed; it's
harmless if it didn't.) The timers don't need restarting —
`opsconsole-maintain.timer`, `opsconsole-staleness.timer` and
`opsconsole-backup.timer` always invoke whatever's currently on disk the
next time they fire. If the unit files themselves changed (rare), re-run
Step 7's `cp` + `daemon-reload` first.

## 14. Public API over HTTPS

This exposes the REST + WebSocket API (Steps 1-13 only ran it on
`127.0.0.1`, unreachable from outside the VM) to the internet, over HTTPS,
behind [Caddy](https://caddyserver.com/) — which gets and renews the TLS
certificate automatically — so the public frontend (GitHub Pages) can talk
to it. The API itself keeps listening on `127.0.0.1:8000` the whole time;
only Caddy is ever reachable from outside this host.

If you're adding this step to a server that was already set up under
Steps 1-13 before this section existed, first run Step 13's update
procedure (`git pull` + `uv sync --frozen` in `/opt/opsconsole`) so the
code and `deploy/opsconsole.env.example` template you're working from
below are current; the steps here (in particular 14d) assume that's done.

This step was run end to end on the real VM on 2026-11-30 (Oracle
Ubuntu 24.04 image, Caddy 2.6.2 from `universe`, a Let's Encrypt
certificate issued for `129-80-221-210.sslip.io` on the first try). Two
things observed there: the stock image already ships `iptables-persistent`
(14a's install line is then a no-op), and the catch-all `REJECT` was line
5 of `INPUT`. If a command here doesn't behave as described on your
image, stop and fix the doc before carrying on, same as the rest of this
file.

**Before you start:** pick the hostname the API will answer on
(`API_HOST`, e.g. `129-80-221-210.sslip.io` — an [sslip.io](https://sslip.io)
hostname that resolves to your VM's public IP with no DNS setup of your
own). If Let's Encrypt refuses to issue a certificate for an sslip.io name
(it sometimes rate-limits or blocklists these shared wildcard domains),
fall back to a free subdomain from a provider like
[DuckDNS](https://www.duckdns.org/) pointed at the same IP, and use that
as `API_HOST` instead — nothing else in this step changes.

**14a. Open ports 80 and 443.**

Caddy needs 80 (for the ACME HTTP-01 challenge, and to redirect to HTTPS)
and 443 open — both at the OS firewall level and, since this is Oracle
Cloud, in the cloud provider's own security list (an OS-level rule alone
isn't enough: Oracle filters traffic before it reaches the VM's `iptables`
at all).

A stock Oracle Ubuntu 24.04 image ships an `iptables` ruleset that already
has SSH open and ends in a catch-all `REJECT`, so the new `ACCEPT` rules
must be inserted *before* that `REJECT` line (`iptables` reads top to
bottom; a trailing rule is never reached if an earlier one already
rejected the packet). Find that line's number and insert both new rules at
it — inserting twice at the same number pushes the `REJECT` rule down by
two, landing both `ACCEPT` rules above it, in either order:

```bash
sudo iptables -L INPUT --line-numbers -n
```

```bash
reject_line=$(sudo iptables -L INPUT --line-numbers -n | awk '/REJECT/ {print $1; exit}')
echo "$reject_line"   # the line number computed above; sanity-check it against the listing
sudo iptables -I INPUT "$reject_line" -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT "$reject_line" -p tcp --dport 443 -j ACCEPT
sudo iptables -L INPUT --line-numbers -n
```

The last listing should show the two new `ACCEPT tcp dpt:80` /
`dpt:443` rules sitting above the `REJECT` line, below the existing SSH
rule. If `reject_line` came out empty, there's no catch-all `REJECT` in
`INPUT` on your image — append the two rules instead
(`sudo iptables -A INPUT -p tcp --dport 80 -j ACCEPT`, same for 443) and
skip the renumbering.

Install `iptables-persistent` so these rules survive a reboot (the
installer will ask whether to save your current IPv4/IPv6 rules — say
yes, now that the new rules are already in place), then save explicitly to
be sure:

```bash
sudo apt install -y iptables-persistent
sudo netfilter-persistent save
```

Now open the same two ports in Oracle's security list (the cloud-level
firewall, separate from the VM's own `iptables`): Oracle Cloud console →
**Networking → Virtual Cloud Networks** → your VCN → **Security Lists** →
the list attached to your subnet → **Add Ingress Rules**. Add two rules,
both with source CIDR `0.0.0.0/0`, IP protocol TCP: destination port range
`80`, and a second with `443`. This stays within the Always Free tier (no
cost) — it does not create or reserve any new resource, just opens ports
on the VCN you already have.

**14b. Install Caddy.**

Ubuntu 24.04 ships Caddy in its own `universe` repository component (no
third-party repo to add), as long as `universe` is enabled — it is by
default on a stock Ubuntu cloud image, including Oracle's:

```bash
sudo apt update
sudo apt install -y caddy
```

If that fails with "Unable to locate package caddy", `universe` isn't
enabled — run `sudo add-apt-repository universe` (also stock on Ubuntu),
then retry the two lines above.

This also installs and enables a `caddy.service` systemd unit (owned by
Caddy's package, not this repo) and creates a `caddy` system user that
Caddy itself runs as.

**14c. Deploy the Caddyfile.**

`deploy/Caddyfile` reads its hostname from `{$API_HOST}` — Caddy's own
process environment, not `/etc/opsconsole.env` (Caddy and the API are
separate services with separate environments) — so set it via a systemd
override instead of editing the file:

```bash
sudo install -m 644 -o root -g root /opt/opsconsole/deploy/Caddyfile /etc/caddy/Caddyfile
sudo mkdir -p /etc/systemd/system/caddy.service.d
printf '[Service]\nEnvironment=API_HOST=129-80-221-210.sslip.io\n' | sudo tee /etc/systemd/system/caddy.service.d/override.conf
```

(Replace `129-80-221-210.sslip.io` with your actual `API_HOST` from the
"before you start" note above — including the DuckDNS fallback if you
need it.)

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now caddy
sudo systemctl restart caddy
systemctl status caddy
```

Expect `active (running)`. Caddy requests its certificate on first use
(not at startup), so the real proof it worked is the `curl` check in Step
14g below.

Caddy ≥ 2.5 (Ubuntu 24.04 ships 2.6.x) already protects against a forged
`X-Forwarded-For`: its `reverse_proxy` replaces any client-sent value for
that header with the real downstream address rather than appending to it,
so a spoofed header from a visitor never reaches the API at all. From
there, uvicorn (run with its default `proxy_headers=True`,
`forwarded_allow_ips="127.0.0.1"`) is what actually trusts it, rewriting
the request's client address from `X-Forwarded-For` whenever the direct
connection is from 127.0.0.1 — which Caddy, on this same host, always is.
By the time the app's own rate limiter (`src/opsconsole/ratelimit.py`)
looks at the request, the client address is already correct; see that
file's header comment for the rest of the chain.

**14d. Update `/etc/opsconsole.env` for the public API.**

Step 5 installed `/etc/opsconsole.env` from whatever
`deploy/opsconsole.env.example` looked like at the time. If this server
was set up before the "Public API" section existed in that template, its
`/etc/opsconsole.env` is missing the keys this step needs
(`CORS_ORIGINS`, `API_HOST`, `API_PORT`) — without them, `CORS_ORIGINS`
falls back to `Settings`' default (`http://localhost:5173`), and the
public frontend's REST + WebSocket calls would be refused by CORS. Add
them only if they're not already there, so running this against a file
that already has them (a fresh install from the current template) is a
no-op, and the file's ownership/permissions are untouched:

```bash
for line in 'CORS_ORIGINS=https://rachelkph.github.io' 'API_HOST=127.0.0.1' 'API_PORT=8000'; do
  key="${line%%=*}"
  sudo grep -q "^${key}=" /etc/opsconsole.env || echo "$line" | sudo tee -a /etc/opsconsole.env > /dev/null
done
sudo stat -c '%a %U:%G' /etc/opsconsole.env
```

Expect `600 root:root`, unchanged from Step 5. Check the three keys are
now present:

```bash
sudo grep -E '^(CORS_ORIGINS|API_HOST|API_PORT)=' /etc/opsconsole.env
```

**14e. Install and enable the API service.**

```bash
sudo cp /opt/opsconsole/deploy/opsconsole-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now opsconsole-api.service
systemctl status opsconsole-api.service
```

Expect `active (running)`. At this point the API is up but admin login is
not configured yet (`ADMIN_PASSWORD_HASH`/`ADMIN_TOKEN_SECRET` are still
blank from Step 5's template) — `POST /api/admin/login` returns `503`
until Step 14f.

**14f. Set the admin password.**

```bash
sudo install -m 700 -o root -g root /opt/opsconsole/deploy/set-admin-password.sh /usr/local/sbin/set-admin-password
sudo /usr/local/sbin/set-admin-password
```

It prompts for the new password twice (nothing echoes), then prints
`generated a new ADMIN_TOKEN_SECRET` (first run) or `keeping existing
ADMIN_TOKEN_SECRET` (a later password change), `updated
/etc/opsconsole.env`, and `restarted opsconsole-api.service`. The password
and its hash are never passed as a command-line argument (only ever piped
on stdin to the Python hashing step), so neither ever shows up in `ps` or
shell history.

Two things worth knowing before you run this again later:

- **Changing the password does not revoke tokens already issued.** A
  bearer token is signed with `ADMIN_TOKEN_SECRET`, not derived from the
  password, and stays valid until it expires (`ADMIN_TOKEN_HOURS`, default
  12h) regardless of a later password change. To force every outstanding
  admin session to stop working immediately, delete the
  `ADMIN_TOKEN_SECRET` line from `/etc/opsconsole.env` yourself (so the
  script generates a fresh one on its next run), or edit the value by hand
  and run `sudo systemctl restart opsconsole-api`.
- **Never `source` `/etc/opsconsole.env` in a shell.** `ADMIN_PASSWORD_HASH`
  is written wrapped in single quotes because the hash itself contains `$`
  characters (`scrypt$n=...,r=...,p=...$<salt>$<hash>`); systemd's
  `EnvironmentFile=` parser (used by every `opsconsole-*.service` unit)
  honors those quotes literally, but a shell would try to expand the `$…`
  parts as variables or command substitutions. This is the same rule as
  Step 12's restore section, for the same reason — the file is
  `EnvironmentFile=` syntax, not shell syntax.

**14g. Check it.**

```bash
curl -i https://129-80-221-210.sslip.io/api/stations/live
```

(Use your real `API_HOST`.) Expect `HTTP/2 200`, a `strict-transport-security`
header, and a JSON body. Then confirm a path outside `/api/*` gets the
catch-all 404, and that admin login works end to end:

```bash
curl -i https://129-80-221-210.sslip.io/nonexistent
curl -i -X POST https://129-80-221-210.sslip.io/api/admin/login \
    -H 'content-type: application/json' -d '{"password": "the password you just set"}'
```

Expect `404` for the first, and a `200` with a JSON `{"token": ..., "expires_at": ...}`
body for the second (`401` means the password doesn't match what Step 14f
set). Finally, point the live frontend at it: the frontend reads its API
URL from `VITE_API_BASE`, which the `pages.yml` GitHub Actions workflow
sets from this repo's **`API_BASE` repository variable** (Settings →
Secrets and variables → Actions → Variables on github.com) — set that
variable to `https://<your API_HOST>` (it must be `https://`; the workflow
fails the build otherwise) and push to `main` (or re-run the workflow) to
rebuild and redeploy Pages with it. Then open
`https://rachelkph.github.io/bikeshare-ops-console/#/operator` and confirm
the console loads live station data.

On the real VM (2026-11-30), `caddy validate --config /etc/caddy/Caddyfile`
reported `Valid configuration`, and every check above passed: 200 with a
valid certificate and HSTS, 404 outside `/api/*`, the CORS header for the
Pages origin, gzip, 401 on an unauthenticated ack, admin login, and a live
`poll` message over `wss://…/api/ws`. Note that `set-admin-password` must be
run from a real terminal (`ssh -t …`): it reads the password from a TTY.

## 15. Forecast profile (Planner tab)

The Planner's forecast reads a per-station "change profile" built on the Mac
from the history files (see [forecast-backtest.md](forecast-backtest.md),
"Rebuilding"). The server never reads the raw history; it only loads the two
small output files.

1. Deploy the code (Step 13). This includes `migrate`, which creates the
   forecast tables (`migrations/004_forecast.sql`; new tables only, safe to
   run while the poller is up), and restart the API too:
   `sudo systemctl restart opsconsole-api.service`.
2. Copy the two files from the Mac:

   ```bash
   scp -i ~/.ssh/opsconsole_vm data/forecast/profile.csv data/forecast/backtest.json ubuntu@<server>:/tmp/
   ```

3. Load them as the `opsconsole` user (absolute paths, since the command runs
   from `/opt/opsconsole`; the files must be readable by `opsconsole`):

   ```bash
   sudo chmod 644 /tmp/profile.csv /tmp/backtest.json
   sudo /usr/local/sbin/opsconsole-admin forecast-load /tmp/profile.csv /tmp/backtest.json
   sudo -u postgres psql -d opsconsole -c 'VACUUM ANALYZE forecast_profile'
   rm /tmp/profile.csv /tmp/backtest.json
   ```

   Expect `loaded N profile rows (M unknown stations skipped)`. The load is one
   transaction: polls keep using the previous profile until it commits. The
   `VACUUM` reclaims the old profile's space after a reload.
4. Check: the next poll's log line (`journalctl -u opsconsole-poller -n 3`)
   shows `forecast_warnings=` with a number. `/api/forecast` returns
   `"status": "unavailable"` until that first poll after a load, then `"ok"`.
   `/api/forecast/track-record` shows the backtest numbers until 7 days of
   live warnings have been checked.

Backups skip the profile's rows (`--exclude-table-data=forecast_profile` in
`deploy/backup.sh`); after a restore, re-run step 3 to reload it.
