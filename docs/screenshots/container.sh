#!/usr/bin/env bash
#
# Capture the screenshots of shots.py in a session of tests/session. Runs as root in the container which
# make-screenshots.sh starts, with the repository in /repo and the output in /out.
#
# Usage: container.sh SHOT...
#
# WIFI_TEMP, in millidegrees Celsius, stands in for the temperature of the wireless card, whose hwmon device the
# container's network namespace hides.

set -euo pipefail

HERE=$(dirname "$(readlink -f "$0")")

# python-dbusmock mocks NetworkManager and UPower. ubuntu-settings sets the defaults of the Ubuntu desktop, its fonts,
# icons, accent colour and wallpaper, which the container of tests/session does not have. configure-ptyxis.sh needs
# uuidgen.
apt-get install -y -q --no-upgrade python3-dbusmock ubuntu-settings fonts-ubuntu yaru-theme-gtk yaru-theme-icon \
  uuid-runtime > /out/apt.log 2>&1

# The mocks own the names of NetworkManager and UPower on the system bus, which run-session-tests.sh starts.
cat > /etc/dbus-1/system.d/screenshot-mocks.conf <<'END'
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <policy user="root">
    <allow own="org.freedesktop.NetworkManager"/>
    <allow own="org.freedesktop.UPower"/>
  </policy>
  <policy context="default">
    <allow send_destination="org.freedesktop.NetworkManager"/>
    <allow send_destination="org.freedesktop.UPower"/>
  </policy>
</busconfig>
END
(while [ ! -S /run/dbus/system_bus_socket ]; do sleep 0.1; done; exec python3 -I "$HERE/mocks.py") > /out/mocks.log 2>&1 &

# /sys/class/hwmon is replaced by a directory with links to the real devices and a device which reads like the
# wireless card, which the processor throttling indicator finds by its name and its subsystem.
mkdir -p /tmp/hwmon /tmp/wifi/device
for h in /sys/class/hwmon/hwmon*; do
  [ -r "$h/name" ] && ln -s "$(readlink -f "$h")" "/tmp/hwmon/$(basename "$h")"
done
echo mt7925_phy0 > /tmp/wifi/name
echo "${WIFI_TEMP:-45000}" > /tmp/wifi/temp1_input
ln -s ../../../../../class/ieee80211 /tmp/wifi/device/subsystem
ln -s /tmp/wifi /tmp/hwmon/hwmon99
mount --bind /tmp/hwmon /sys/class/hwmon

status=0
SESSION_TESTS=$HERE/shots.py /repo/tests/session/run-session-tests.sh /out/run "$@" || status=$?
chmod -R a+rwX /out
exit $status
