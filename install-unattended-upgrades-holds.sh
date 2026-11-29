#!/usr/bin/env bash
#
# Install unattended-upgrades-holds.py and the drop-in which runs it before apt-daily-upgrade.service runs
# unattended-upgrades, from this repository as the root-owned copies that root runs, and write the holds once. Only a
# file which differs from its installed copy is replaced.
#
#   unattended-upgrades-holds.py    ->  /usr/local/sbin/unattended-upgrades-holds
#   systemd/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf
#                                   ->  /etc/systemd/system/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf
#
# The holds are decided from the package lists apt has, so the drop-in writes them again before every run of
# unattended-upgrades, after lockdown-apt-sources.sh added the APT repository the CI of this repository publishes too.
#
#
# Usage
# -----
#   ./install-unattended-upgrades-holds.sh           show what would change, change nothing (default)
#   ./install-unattended-upgrades-holds.sh --apply   install
#
# Runs as your own user and calls sudo for the writes, which will ask for a password.

set -euo pipefail

MODE=dry-run
case "${1:-}" in
  ""|--dry-run) MODE=dry-run ;;
  --apply)      MODE=apply ;;
  -h|--help)    awk 'NR>1 && !/^#/{exit} NR>1{sub(/^# ?/, ""); print}' "$0"; exit 0 ;;
  *)            echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
esac

REPO_DIR=$(dirname "$(readlink -f "$0")")
DROPIN=/etc/systemd/system/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf
CHANGED=0

install_file() {
  local src=$1 dst=$2 mode=$3
  cmp -s "$src" "$dst" && return 0
  echo "  install $dst"
  CHANGED=$((CHANGED+1))
  [ "$MODE" = apply ] || return 0
  sudo install -D -o root -g root -m "$mode" "$src" "$dst"
  return 0
}

echo "=== unattended-upgrades holds ==="
install_file "$REPO_DIR/unattended-upgrades-holds.py" /usr/local/sbin/unattended-upgrades-holds 755
if ! cmp -s "$REPO_DIR/systemd/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf" "$DROPIN"; then
  install_file "$REPO_DIR/systemd/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf" "$DROPIN" 644
  if [ "$MODE" = apply ]; then
    sudo systemctl daemon-reload
  fi
fi
if [ "$MODE" = apply ]; then
  sudo /usr/local/sbin/unattended-upgrades-holds --write
  echo "  wrote the holds of unattended-upgrades"
fi

echo
if [ "$CHANGED" -eq 0 ]; then
  echo "already installed, nothing to change"
elif [ "$MODE" = apply ]; then
  echo "installed $CHANGED item(s)"
else
  echo "$CHANGED item(s) would be installed. Nothing was written, re-run with --apply."
fi
