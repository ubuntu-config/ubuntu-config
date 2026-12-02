#!/usr/bin/env bash
#
# Recreate the screenshots of the README in docs/, each in a GNOME session in a container of tests/session.
#
# Usage: docs/screenshots/make-screenshots.sh IMAGE [SHOT...]
#
# IMAGE is a container image saved after tests/session/prepare-container.sh, see tests/session/README, and no other
# container of tests/session may run meanwhile. The shots are top-bar, throttle and terminal, all by default, each saved
# into docs/ only when all its checks passed. The session has Ubuntu's wallpaper, the top bar of
# configure-gnome-desktop.sh, a wired network and AC power with the battery at 75% from mocks of NetworkManager and
# UPower (mocks.py), and the clock shows the time of the run in UTC. The processor throttling indicator shows the
# sensors of the machine which runs the container, so the throttle shot needs a Framework Laptop 13 with the AMD Ryzen
# AI 300 mainboard, and keeps all but two of its logical CPUs busy for two minutes. The whole screens and the logs of
# the sessions stay in a directory in /var/tmp.

set -euo pipefail

REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
IMAGE=$1
shift
[ $# -gt 0 ] || set -- top-bar throttle terminal

OUT=$(mktemp -d /var/tmp/screenshots.XXXXXX)
# The users of the sessions write into it.
chmod 755 "$OUT"

wifi=45000
for h in /sys/class/hwmon/hwmon*; do
  if [ "$(cat "$h/name" 2>/dev/null)" = mt7925_phy0 ]; then
    wifi=$(cat "$h/temp1_input")
  fi
done

status=0
docker run --rm --privileged -e WIFI_TEMP="$wifi" -v "$REPO:/repo:ro" -v "$OUT:/out" --entrypoint /bin/bash "$IMAGE" \
  /repo/docs/screenshots/container.sh "$@" || status=$?
for shot in "$@"; do
  if grep -q '"passed": false' "$OUT/run/$shot/result.json" 2>/dev/null || [ ! -d "$OUT/run/$shot/docs" ]; then
    echo "$shot failed, see $OUT/run/$shot" >&2
    status=1
  else
    cp "$OUT/run/$shot/docs/"*.png "$REPO/docs/"
  fi
done
echo "The whole screens and the logs are in $OUT"
exit $status
