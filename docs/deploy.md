# Deploying the poller

This runs the Phase 0 poller (and its maintenance, staleness-check and
backup jobs) unattended on a small Ubuntu 24.04 VM, under systemd. Follow
the steps in order; each one assumes the ones before it are done.

Everything runs as a dedicated, unprivileged `opsconsole` user, from
`/opt/opsconsole`, reading secrets from `/etc/opsconsole.env` (mode `600`,
owned by `root`). The repo's unit files live in `deploy/`.

## 1. Create the VM

Pick a free-tier Ubuntu 24.04 instance (e.g. Oracle Cloud's Always Free
tier). The spec calls out several things as **UNVERIFIED — check at
signup**, because they change and vary by account/region:

- which shapes are actually free right now, and their CPU/RAM/disk limits.
- whether ARM (Ampere) capacity is available in your chosen region (it is
  often the only free shape with enough RAM, and regions can be out of
  capacity for new signups).
- the provider's idle-instance reclamation policy. A low-CPU poller sitting
  mostly idle may look "idle" to that policy. Before relying on the
  instance staying up, find out specifically what counts as activity for
  reclamation purposes (e.g. minimum CPU utilization, network traffic) and
  make sure the poller's normal behavior clears that bar — this is why
  Step 9's nightly backup exists: an instance you lose to reclamation
  should not cost you the history.

Once the VM exists, SSH in and keep the rest of this doc as your checklist.

## 2. Install PostgreSQL and uv

```bash
sudo apt update
sudo apt install -y postgresql-16 git curl
```

Ubuntu 24.04's own repos ship PostgreSQL 16, so no extra apt repository is
needed. `postgresql-16` pulls in `pg_dump`/`pg_restore` too (used in Steps 9
and 11).

Install [uv](https://docs.astral.sh/uv/) system-wide (not per-user), so any
user — including the unprivileged `opsconsole` account created next — can
run it:

```bash
curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
uv --version   # sanity check; should now be on PATH for every user
```

## 3. Create the database and the `opsconsole` role

```bash
sudo -u postgres psql -c "CREATE ROLE opsconsole WITH LOGIN PASSWORD 'CHANGE_ME';"
sudo -u postgres psql -c "CREATE DATABASE opsconsole OWNER opsconsole;"
```

Replace `CHANGE_ME` with a real generated password (e.g. `openssl rand -hex
24`) — you'll put it in `/etc/opsconsole.env` in Step 5. A stock Ubuntu
install already allows password (`scram-sha-256`) auth over TCP to
`127.0.0.1`/`::1` (see `pg_hba.conf`), which is what `DATABASE_URL`s using
`localhost` use, so no `pg_hba.conf` edits are needed.

## 4. Create the `opsconsole` system user and clone the repo

```bash
sudo mkdir -p /opt/opsconsole
sudo useradd --system --no-create-home --home-dir /opt/opsconsole \
    --shell /usr/sbin/nologin opsconsole
sudo chown opsconsole:opsconsole /opt/opsconsole

sudo -u opsconsole git clone https://github.com/rachelkph/bikeshare-ops-console.git /opt/opsconsole
cd /opt/opsconsole
sudo -u opsconsole uv sync --frozen
```

`uv sync --frozen` creates `/opt/opsconsole/.venv`, matching the `ExecStart`
path in the unit files — don't move or rename this directory without
updating `deploy/*.service` to match.

## 5. Write `/etc/opsconsole.env`

```bash
sudo install -m 600 -o root -g root \
    /opt/opsconsole/deploy/opsconsole.env.example /etc/opsconsole.env
sudo nano /etc/opsconsole.env
```

Fill in the real `DATABASE_URL` (with the password from Step 3) and review
the other values — `deploy/opsconsole.env.example` documents each one
inline, including the two you still need to decide (`HEARTBEAT_URL`,
`BACKUP_UPLOAD_CMD`; see "Decisions you still need to make" below).

Double-check the permissions:

```bash
stat -c '%a %U:%G' /etc/opsconsole.env   # expect: 600 root:root
```

systemd's `EnvironmentFile=` reads this file as root before starting each
service as the unprivileged `opsconsole` user, so `opsconsole` itself never
needs (and does not have) read access to it. For the one-off admin commands
below (`migrate`, `maintain`, `report`, `check-staleness` run by hand), run
them as root while sourcing the file, e.g.:

```bash
sudo bash -c 'set -a; source /etc/opsconsole.env; set +a; \
    /opt/opsconsole/.venv/bin/python -m opsconsole report'
```

The rest of this doc calls that pattern `run-as-admin <command>` for
brevity.

## 6. Run migrations

```bash
sudo bash -c 'set -a; source /etc/opsconsole.env; set +a; \
    cd /opt/opsconsole; /opt/opsconsole/.venv/bin/python -m opsconsole migrate'
```

Expect one or more migration filenames printed (or `up to date` on a rerun).
Exit code `3` here means a database problem (bad `DATABASE_URL`, Postgres
not reachable) — recheck Steps 3 and 5 before going further.

## 7. Install and enable the systemd units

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

## 8. Read logs

```bash
journalctl -u opsconsole-poller -f          # follow the poller live
journalctl -u opsconsole-maintain --since today
journalctl -u opsconsole-staleness --since "1 hour ago"
journalctl -u opsconsole-backup --since yesterday
systemctl --failed                          # any failed unit, at a glance
```

A `check-staleness` failure (exit code 1) is expected to show up here as a
failed `opsconsole-staleness.service` run whenever the feed or poller has
actually gone stale — that's the mechanism working, not a bug. It is a
local alert only (you have to look); see "Decisions you still need to make"
for turning it into something that pages you.

## 9. First-day checks

Give it a full day before trusting it:

- Watch the journal for a while after first starting it
  (`journalctl -u opsconsole-poller -f`) and confirm there's no crash loop —
  you should see steady "fetched/inserted" log lines at roughly
  `POLL_INTERVAL_SECONDS` apart, no repeated tracebacks.
- Run the two read-only CLI checks and read their output:
  ```bash
  run-as-admin python -m opsconsole report            # see Step 5 for run-as-admin
  run-as-admin python -m opsconsole check-staleness
  ```
  (i.e. the `sudo bash -c 'set -a; source /etc/opsconsole.env; ...'` pattern
  from Step 5, substituting the command). `report` should show a growing
  `snapshots` count and a `change_ratio` that looks plausible; `check-
  staleness` should exit 0 and print nothing.
- Once `opsconsole-maintain.timer` has fired at least once against real
  data (it runs daily at 09:15 UTC; `systemctl list-timers opsconsole-
  maintain.timer` shows the next run, or trigger it once by hand with
  `sudo systemctl start opsconsole-maintain.service`), check how long the
  rollup is taking: `journalctl -u opsconsole-maintain` logs
  `maintenance: rolled_up=<n> purged=<n>` for each run, and the gap between
  that unit's start/stop timestamps in the journal is its wall-clock time.
  For a small station count and 48 hours of rollup window, that number
  alone is enough to tell whether it's fine. If it starts creeping up
  as `station_snapshots` grows, get the actual query plan: the rollup SQL
  lives in `_ROLLUP_SQL` in `src/opsconsole/maintenance.py` — open a `psql`
  session against the database, paste that SQL with `%(iv)s`, `%(start)s`,
  `%(end)s` substituted for real values (e.g. `300`, a recent hour
  boundary, and now), and prefix it with `EXPLAIN (ANALYZE, BUFFERS)` to see
  where the time and I/O actually go.

## 10. Decisions you still need to make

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
   create a check there, and put its ping URL in `/etc/opsconsole.env`.
   Without this, staleness is only visible if you go looking (Step 8).
2. **An off-server backup upload tool for `BACKUP_UPLOAD_CMD`.** `deploy/
   backup.sh` dumps nightly to local disk on the VM and prunes anything
   older than 7 days, but a local-only backup doesn't survive losing the
   VM (including to the reclamation risk flagged in Step 1). Pick a way to
   copy the dump off-server — e.g. `rclone` to the free tier of some object
   storage, `restic`, or a simple `scp`/`rsync` to another machine you
   control — and set `BACKUP_UPLOAD_CMD` to a command that takes the dump
   file path as its last argument.

## 11. Restoring a backup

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

Find the newest dump, and restore it:

```bash
ls -t /var/backups/opsconsole/*.dump | head -1
sudo bash -c 'set -a; source /etc/opsconsole.env; set +a; \
    pg_restore --clean --if-exists --single-transaction --no-owner \
    --dbname="$DATABASE_URL" \
    /var/backups/opsconsole/opsconsole-YYYYMMDD-HHMMSS.dump'
```

`--clean --if-exists` drops existing objects before recreating them.
`--single-transaction` wraps the entire restore in one transaction, so if
anything fails partway through, Postgres rolls back the whole restore
instead of leaving the database half-restored (without it, `pg_restore`
carries on past most errors and can leave a partial result). `--no-owner`
avoids failures if the restoring role differs from whatever owned the
objects when the dump was taken.

Verify the restore before resuming normal service:

```bash
sudo bash -c 'set -a; source /etc/opsconsole.env; set +a; \
    /opt/opsconsole/.venv/bin/python -m opsconsole report'
```

Check that `last_polled_at` in the output matches what you expect from the
dump you just restored (not some older or, if something raced the restore,
unexpectedly newer time). Then restart everything:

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
   — reuse the same `DATABASE_URL` password if you still have it, or set a
   new one).
2. Copy the most recent `.dump` file back onto the new VM, from wherever
   `BACKUP_UPLOAD_CMD` sent it.
3. Run the `pg_restore` command from above against that file, then the
   `report` command above to verify it.
4. Run Step 6 (`migrate`) once more — it should print `up to date` if the
   dump already included every applied migration, or apply the handful it
   doesn't.
5. Continue with Step 7 onward (this is what enables and starts the units
   for the first time on this VM).

## 12. Updating

To deploy a new commit:

```bash
cd /opt/opsconsole
sudo -u opsconsole git pull
sudo -u opsconsole uv sync --frozen
sudo bash -c 'set -a; source /etc/opsconsole.env; set +a; \
    /opt/opsconsole/.venv/bin/python -m opsconsole migrate'
sudo systemctl restart opsconsole-poller.service
```

The timers don't need restarting — `opsconsole-maintain.timer`,
`opsconsole-staleness.timer` and `opsconsole-backup.timer` always invoke
whatever's currently on disk the next time they fire. If the unit files
themselves changed (rare), re-run Step 7's `cp` + `daemon-reload` first.
