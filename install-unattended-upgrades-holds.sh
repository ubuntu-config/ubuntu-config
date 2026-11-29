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
# Also removes what the local builds of the patched packages and the local downloads of the vendor packages left
# installed, which the APT repository published by the CI of this repository replaced: their scripts, cron jobs, state,
# build chroots, logs and apt configuration, the subordinate ids of the sbuild user, and every package of the local
# repository in /usr/local/lib/debs which that APT repository has at the same or a higher version. The packages sbuild,
# mmdebstrap and uidmap, installed by hand for the local builds, are left installed.
#
# lockdown-apt-sources.sh has to be applied first, and apt update run after it, so that the package lists include
# that APT repository: the holds are decided from them, and so is which packages to remove from the local repository.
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
# The URL of the APT repository the CI of this repository publishes, as ubuntu-config.sources names it, and its host.
REPOSITORY_URL=$(sed -n 's/^URIs:[[:space:]]*//p' "$REPO_DIR/sources.list.d/ubuntu-config.sources" | head -1)
REPOSITORY_URL=${REPOSITORY_URL%/}
SITE=$(echo "$REPOSITORY_URL" | sed -E 's|^[a-z]+://([^/]+).*|\1|')
LOCAL_REPO=/usr/local/lib/debs
DROPIN=/etc/systemd/system/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf
CHANGED=0
RELOAD=no

install_file() {
  local src=$1 dst=$2 mode=$3
  cmp -s "$src" "$dst" && return 0
  echo "  install $dst"
  CHANGED=$((CHANGED+1))
  [ "$MODE" = apply ] || return 0
  sudo install -D -o root -g root -m "$mode" "$src" "$dst"
  return 0
}

remove() {
  local path=$1
  [ -e "$path" ] || return 0
  echo "  remove $path"
  CHANGED=$((CHANGED+1))
  [ "$MODE" = apply ] || return 0
  sudo rm -rf "$path"
  case "$path" in /etc/systemd/*) RELOAD=yes ;; esac
  return 0
}

# Whether the package lists include the APT repository published by the CI of this repository.
repository_listed() {
  # The output is read whole before grep, which stops at the first match, so that apt-cache is not killed by SIGPIPE,
  # which pipefail would turn into a failure.
  local policy
  policy=$(apt-cache policy 2>/dev/null)
  grep -qF "$REPOSITORY_URL " <<< "$policy"
}

# The holds of the local builds are removed below, together with what let unattended-upgrades install from the local
# repository, and they may only go once the new holds can be written in their place.
if [ "$MODE" = apply ] && ! repository_listed; then
  echo "install-unattended-upgrades-holds: the package lists do not include $REPOSITORY_URL, apply" \
       "lockdown-apt-sources.sh and run apt update first" >&2
  exit 1
fi

echo "=== unattended-upgrades holds ==="
install_file "$REPO_DIR/unattended-upgrades-holds.py" /usr/local/sbin/unattended-upgrades-holds 755
if ! cmp -s "$REPO_DIR/systemd/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf" "$DROPIN"; then
  install_file "$REPO_DIR/systemd/apt-daily-upgrade.service.d/50-unattended-upgrades-holds.conf" "$DROPIN" 644
  RELOAD=yes
fi
if ! repository_listed; then
  echo "  the package lists do not include $REPOSITORY_URL yet: apply lockdown-apt-sources.sh and run apt update first"
fi

echo "=== left from the local builds and downloads ==="
remove /etc/cron.daily/rebuild-patched-packages
remove /etc/cron.daily/fetch-vendor-debs
remove /usr/local/bin/rebuild-patched-packages
remove /usr/local/bin/fetch-vendor-debs
remove /usr/local/share/patched-packages
remove /usr/local/share/patched-firefox-addons
remove /usr/local/share/vendor-debs
remove /var/lib/patched-packages
remove /var/lib/vendor-debs
remove /var/cache/patched-packages
remove /var/log/patched-packages
remove /etc/apt/apt.conf.d/52unattended-upgrades-local-repository
remove /etc/apt/apt.conf.d/53unattended-upgrades-local-holds
# The subordinate ids building in unshare mode needed, one range for each of user and group ids.
for kind in uid gid; do
  while IFS=: read -r user start count; do
    [ "$user" = sbuild ] || continue
    range="$start-$((start + count - 1))"
    echo "  remove subordinate ${kind}s $range of sbuild"
    CHANGED=$((CHANGED+1))
    [ "$MODE" = apply ] && sudo usermod "--del-sub${kind}s" "$range" sbuild
  done < "/etc/sub$kind"
done

echo "=== local repository $LOCAL_REPO ==="
if [ ! -d "$LOCAL_REPO" ]; then
  echo "  $LOCAL_REPO does not exist, lockdown-apt-sources.sh creates it"
elif ! repository_listed; then
  echo "  skipped until the package lists include $REPOSITORY_URL"
else
  removed=0
  for deb in "$LOCAL_REPO"/*.deb; do
    [ -e "$deb" ] || continue
    name=$(dpkg-deb -f "$deb" Package)
    version=$(dpkg-deb -f "$deb" Version)
    published=$(apt-cache madison "$name" 2>/dev/null | awk -F'|' -v site="$SITE" 'index($3, site) { gsub(/ /, "", $2); print $2 }' | sort -V | tail -1)
    [ -n "$published" ] && dpkg --compare-versions "$published" ge "$version" || continue
    echo "  remove $deb, $SITE has $published"
    CHANGED=$((CHANGED+1))
    removed=$((removed+1))
    [ "$MODE" = apply ] && sudo rm -f "$deb"
  done
  if [ "$removed" -gt 0 ] && [ "$MODE" = apply ]; then
    # Written under a name starting with a dot and renamed into place, so that apt never reads a partial index.
    ( cd "$LOCAL_REPO" && dpkg-scanpackages . /dev/null 2>/dev/null | gzip -9c | sudo tee .Packages.gz.new >/dev/null \
        && sudo chmod 644 .Packages.gz.new && sudo mv .Packages.gz.new Packages.gz )
    echo "  regenerated the index of $LOCAL_REPO"
  fi
fi

if [ "$RELOAD" = yes ] && [ "$MODE" = apply ]; then
  sudo systemctl daemon-reload
fi
if [ "$MODE" = apply ] && repository_listed; then
  # The lists have to include the local repository without the packages removed from it, or they stay held.
  sudo apt-get update -qq
  sudo /usr/local/sbin/unattended-upgrades-holds --write
  echo "  wrote the holds of unattended-upgrades"
fi

echo
if [ "$CHANGED" -eq 0 ]; then
  echo "already installed, nothing to change"
elif [ "$MODE" = apply ]; then
  echo "changed $CHANGED item(s)"
else
  echo "$CHANGED item(s) would change. Nothing was written, re-run with --apply."
fi
