#!/usr/bin/env bash
set -euo pipefail

export HOME="/data/home"
export PATH="/data/home/.local/bin:/opt/venv/bin:${PATH}"
export AGY_BIN="${AGY_BIN:-/data/home/.local/bin/agy}"
export INGRESS_PORT="${INGRESS_PORT:-18099}"

if [ "$(id -u)" -eq 0 ]; then
  mkdir -p /data/home /data/config /data/slots
  chmod 0700 /data/home /data/config /data/slots
  chown -R agy:agy /data
  exec setpriv --reuid=agy --regid=agy --init-groups "$0" "$@"
fi

mkdir -p /data/home /data/config /data/slots
chmod 0700 /data/home /data/config /data/slots

# Startup crash recovery when a previous self-update left a backup and broke agy.
AGY_BAK="${AGY_BIN}.bak"
if [ -f "${AGY_BAK}" ] && ! "${AGY_BIN}" --version >/dev/null 2>&1; then
  echo "Recovering agy binary from backup..." >&2
  mv -f "${AGY_BAK}" "${AGY_BIN}"
fi

if [ ! -x "${AGY_BIN}" ] && ! command -v agy >/dev/null 2>&1; then
  echo "Installing agy CLI into ${HOME}/.local/bin..." >&2
  curl -fsSL https://antigravity.google/cli/install.sh | bash
fi

exec /opt/venv/bin/python -m ha_agy_bridge.main
