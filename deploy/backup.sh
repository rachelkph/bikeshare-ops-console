#!/usr/bin/env bash
# Nightly backup of the opsconsole database to a local directory, with an
# optional off-server upload. Run by opsconsole-backup.service, which
# supplies DATABASE_URL (and, optionally, BACKUP_UPLOAD_CMD) via
# EnvironmentFile=/etc/opsconsole.env. Can also be run manually, with those
# variables exported first.
#
# Usage: deploy/backup.sh
# Requires: pg_dump on PATH (from the postgresql-16 / postgresql-client
# package), DATABASE_URL set.
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/var/backups/opsconsole}"
RETENTION_DAYS=7

if [[ -z "${DATABASE_URL:-}" ]]; then
  echo "backup.sh: DATABASE_URL is not set" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"

timestamp="$(date -u +%Y%m%d-%H%M%S)"
dump_file="${BACKUP_DIR}/opsconsole-${timestamp}.dump"

partial_file="${dump_file}.partial"

# Dump to a .partial file and rename only on success, so a failed or
# interrupted pg_dump never leaves a truncated file named *.dump (which a
# restore would pick as "the newest backup"). A leftover .partial from a
# killed run is cleaned up by the prune step below. set -e aborts before
# the mv if pg_dump fails.
echo "backup.sh: dumping to ${partial_file}"
# forecast_profile's rows are left out (the table itself is kept): they are
# a build artifact, rebuilt on the Mac and reloaded with `forecast-load`
# (see docs/deploy.md, "Restoring a backup"), so backing them up nightly
# would only add size.
pg_dump -Fc --exclude-table-data=forecast_profile --dbname="$DATABASE_URL" --file="$partial_file"
mv -- "$partial_file" "$dump_file"
echo "backup.sh: wrote ${dump_file}"

echo "backup.sh: deleting dumps older than ${RETENTION_DAYS} days from ${BACKUP_DIR}"
find "$BACKUP_DIR" -maxdepth 1 -name 'opsconsole-*.dump' -mtime "+${RETENTION_DAYS}" -delete
# Leftover partial dumps from interrupted runs (never the one just renamed).
find "$BACKUP_DIR" -maxdepth 1 -name 'opsconsole-*.dump.partial' -mmin +60 -delete

if [[ -n "${BACKUP_UPLOAD_CMD:-}" ]]; then
  echo "backup.sh: running BACKUP_UPLOAD_CMD on ${dump_file}"
  # BACKUP_UPLOAD_CMD may itself contain arguments (e.g. "rclone copy --config
  # /etc/rclone.conf"), so it is intentionally left unquoted/unexpanded here
  # to split on whitespace; the dump file is appended as the final argument.
  # shellcheck disable=SC2086
  $BACKUP_UPLOAD_CMD "$dump_file"
else
  echo "backup.sh: BACKUP_UPLOAD_CMD not set, skipping off-server upload"
fi

echo "backup.sh: done"
