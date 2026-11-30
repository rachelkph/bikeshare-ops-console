#!/usr/bin/env bash
# Set (or change) the opsconsole admin password on the server.
#
# Run as root (it edits /etc/opsconsole.env and restarts
# opsconsole-api.service):
#   sudo /usr/local/sbin/set-admin-password
# (installed there by docs/deploy.md Step 14, the same way opsconsole-admin
# is installed in Step 5 -- read-only to the `opsconsole` system user, so it
# can't tamper with what root runs here.)
#
# What it does:
#   1. Prompts twice for the new password (read -rs: never echoed).
#   2. Hashes it with opsconsole.auth.hash_password, fed the password on
#      STDIN -- never as a command-line argument, so it never appears in
#      `ps` output or shell history.
#   3. Generates ADMIN_TOKEN_SECRET with `openssl rand -hex 32` the first
#      time this script runs (i.e. if the line is currently empty);
#      otherwise leaves the existing secret alone, since rotating it would
#      silently sign every visitor who's currently logged in out (that's
#      useful on purpose -- see "revoking tokens" below -- but not a side
#      effect of just changing the password).
#   4. Rewrites ADMIN_PASSWORD_HASH and ADMIN_TOKEN_SECRET in
#      /etc/opsconsole.env, keeping it mode 600, owned root:root. This never
#      shells out to `sed` with the hash or secret in the pattern/replacement
#      (either one can contain characters -- the hash always contains `$` --
#      that would make a bad regex or get corrupted); instead it filters the
#      two old lines out with `grep -v` and appends the new ones to a temp
#      file created with `umask 077` (so it's never briefly world- or
#      group-readable), then installs that over the real file with
#      `install -m 600 -o root -g root`.
#   5. ADMIN_PASSWORD_HASH is written wrapped in single quotes, because the
#      hash's format (scrypt$n=...,r=...,p=...$<salt>$<hash>) contains `$`
#      characters. systemd's EnvironmentFile= parser honors single quotes
#      literally (no expansion), so this is safe for the services that read
#      this file -- but NEVER `source` /etc/opsconsole.env in a shell: a
#      shell would try to expand those `$...` as variables/command
#      substitutions instead of treating them as literal text.
#   6. Restarts opsconsole-api.service so the new password/secret take
#      effect immediately.
#
# Revoking tokens already issued: changing the password alone does NOT log
# out anyone who already has a valid bearer token -- tokens are signed with
# ADMIN_TOKEN_SECRET, not derived from the password, and stay valid until
# they expire (ADMIN_TOKEN_HOURS, default 12h). To force every outstanding
# token to stop working immediately, delete the ADMIN_TOKEN_SECRET line
# from /etc/opsconsole.env yourself first (so this script generates a fresh
# one), or edit it by hand and run `sudo systemctl restart opsconsole-api`.

set -euo pipefail

ENV_FILE=/etc/opsconsole.env
VENV_PYTHON=/opt/opsconsole/.venv/bin/python

if [[ "$(id -u)" -ne 0 ]]; then
	echo "must be run as root (sudo set-admin-password)" >&2
	exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
	echo "$ENV_FILE does not exist -- run docs/deploy.md Step 5 first" >&2
	exit 1
fi

if [[ ! -x "$VENV_PYTHON" ]]; then
	echo "$VENV_PYTHON not found -- run docs/deploy.md Step 4 first" >&2
	exit 1
fi

read -rs -p "New admin password: " password
echo
read -rs -p "Confirm new admin password: " password_confirm
echo

if [[ -z "$password" || "$password" != "$password_confirm" ]]; then
	echo "passwords did not match or were empty -- nothing changed" >&2
	exit 1
fi
unset password_confirm

# Hash on stdin only -- never on argv (which `ps` could show to any other
# local user while this runs).
password_hash=$(printf '%s\n' "$password" | "$VENV_PYTHON" -c '
import sys
from opsconsole.auth import hash_password
print(hash_password(sys.stdin.readline().rstrip("\n")))
')
unset password

if [[ -z "$password_hash" ]]; then
	echo "hashing failed -- nothing changed" >&2
	exit 1
fi

# Keep the existing ADMIN_TOKEN_SECRET if one is already set; only
# generate a new one the first time (see the comment block above).
current_secret=$(grep -E '^ADMIN_TOKEN_SECRET=' "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)
current_secret="${current_secret%\'}"
current_secret="${current_secret#\'}"
if [[ -n "$current_secret" ]]; then
	admin_token_secret="$current_secret"
	echo "keeping existing ADMIN_TOKEN_SECRET"
else
	admin_token_secret=$(openssl rand -hex 32)
	echo "generated a new ADMIN_TOKEN_SECRET"
fi

# Build the replacement file: everything except the two lines we're
# rewriting, with umask 077 so the temp file is never briefly readable by
# anyone but root, then the new lines appended. ADMIN_PASSWORD_HASH is
# single-quoted (see comment block above); ADMIN_TOKEN_SECRET is a plain
# hex string so it needs no quoting.
tmp_file=$(umask 077 && mktemp "${ENV_FILE}.XXXXXX")
trap 'rm -f "$tmp_file"' EXIT

# grep -v exits 1 (not an error here) if every line in the file matches
# and gets filtered out -- e.g. a file containing only these two
# settings -- which would otherwise abort the script under `set -e`.
{ grep -v -E '^(ADMIN_PASSWORD_HASH|ADMIN_TOKEN_SECRET)=' "$ENV_FILE" || true; } > "$tmp_file"
{
	printf 'ADMIN_PASSWORD_HASH='\''%s'\''\n' "$password_hash"
	printf 'ADMIN_TOKEN_SECRET=%s\n' "$admin_token_secret"
} >> "$tmp_file"

install -m 600 -o root -g root "$tmp_file" "$ENV_FILE"
trap - EXIT
rm -f "$tmp_file"

echo "updated $ENV_FILE"

systemctl restart opsconsole-api.service
echo "restarted opsconsole-api.service"
