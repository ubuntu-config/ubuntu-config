#!/usr/bin/env bash
#
# Run every script of this repository in the order they have to be applied, as described under "Applying
# everything" in README.md. The BIOS setting and the EC firmware described there cannot be applied from here.
#
#
# Usage
# -----
#   ./all.sh           show what each script would change, change nothing (default)
#   ./all.sh --apply   apply everything, stopping at the first step which fails
#
# Run this as your own user, without sudo. The steps which need root run through sudo themselves, which will ask
# for a password. Running the whole of it as root is refused.

set -euo pipefail

MODE=dry-run
case "${1:-}" in
  ""|--dry-run) MODE=dry-run ;;
  --apply)      MODE=apply ;;
  -h|--help)    awk 'NR>1 && !/^#/{exit} NR>1{sub(/^# ?/, ""); print}' "$0"; exit 0 ;;
  *)            echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
esac

# Under sudo every step would run as root, which has no session bus, so the dconf and gsettings writes fail
# instead of reaching your own settings.
[ "$(id -u)" -ne 0 ] || { echo "run as your own user, not under sudo: root steps call sudo themselves" >&2; exit 1; }

cd "$(dirname "$(readlink -f "$0")")"

step() {
  echo
  echo "########## $* ##########"
  echo
}

echo "Done by hand, see README.md: Battery Extender disabled in the BIOS, and the patched EC firmware flashed."

if [ "$MODE" = apply ]; then
  step "APT lockdown"
  sudo ./lockdown-apt-sources.sh --apply

  step "Patched packages"
  ./install-unattended-upgrades-holds.sh --apply
  sudo apt upgrade

  step "Desktop"
  ./configure-gnome-desktop.sh --apply

  step "Keyboard"
  ./configure-gnome-keys.sh --apply

  step "Terminal"
  ./configure-ptyxis.sh --apply

  step "Health benchmark"
  ./install-health-benchmark.sh --apply

  step "EC log"
  ./install-ec-log.sh --apply

  step "Journal digest"
  ./install-journal-digest.sh --apply

  echo
  echo "Done. Log out and back in, or reboot, so that newly installed packages and extensions are loaded."
else
  step "APT lockdown"
  ./lockdown-apt-sources.sh

  step "Patched packages"
  ./install-unattended-upgrades-holds.sh

  step "Desktop"
  ./configure-gnome-desktop.sh

  step "Keyboard"
  ./configure-gnome-keys.sh

  step "Terminal"
  ./configure-ptyxis.sh

  step "Health benchmark"
  ./install-health-benchmark.sh

  step "EC log"
  ./install-ec-log.sh

  step "Journal digest"
  ./install-journal-digest.sh
fi
