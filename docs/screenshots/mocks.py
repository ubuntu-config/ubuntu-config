#!/usr/bin/python3
"""Starts mocks of NetworkManager and UPower on the system bus, with a wired network and AC power with the battery held
at 75%, as Preserve Battery Health holds it, so that the top bar shows the status icons of a laptop on its dock. Runs
until killed.

The mock has an activated Ethernet device and no active connection. GNOME Shell then shows the icon of a wired network,
which it shows while NetworkManager reports full connectivity and no primary connection, see _updateIcon() in
js/ui/status/network.js."""

import subprocess
import sys
import time

import dbus

MOCK = "org.freedesktop.DBus.Mock"


def spawn(template, name, path, parameters=None):
    """Starts a template of python-dbusmock and returns its process and its mock interface, once it owns name."""
    command = [sys.executable, "-m", "dbusmock", "--system", "--template", template]
    if parameters:
        command += ["--parameters", parameters]
    process = subprocess.Popen(command)
    bus = dbus.SystemBus()
    for _ in range(100):
        if bus.name_has_owner(name):
            break
        time.sleep(0.1)
    return process, dbus.Interface(bus.get_object(name, path), MOCK)


# The template starts with full connectivity and connected globally. 100 is NM_DEVICE_STATE_ACTIVATED.
nm_process, nm = spawn("networkmanager", "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager")
nm.AddEthernetDevice("ethernet0", "eth0", dbus.Int32(100))

upower_process, upower = spawn("upower", "org.freedesktop.UPower", "/org/freedesktop/UPower",
                               '{"DaemonVersion": "1.91.1", "OnBattery": false}')
upower.AddAC("ACAD", "AC adapter")
battery = upower.AddChargingBattery("BAT1", "Battery", dbus.Double(75.0), dbus.Int64(0))
# 5 is pending-charge: on AC power, and not charging at the threshold.
upower.SetDeviceProperties(battery, {"State": dbus.UInt32(5)})
# A battery (2), pending charge (5), at 75%, 45 of 60 Wh at 0 W, without a warning (1).
upower.SetupDisplayDevice(dbus.UInt32(2), dbus.UInt32(5), dbus.Double(75.0), dbus.Double(45.0), dbus.Double(60.0),
                          dbus.Double(0.0), dbus.Int64(0), dbus.Int64(0), True, "battery-level-70-plugged-in-symbolic",
                          dbus.UInt32(1))
# GNOME Shell shows a pending charge as plugged in only with the charge thresholds, which the template does not have.
display = dbus.Interface(dbus.SystemBus().get_object("org.freedesktop.UPower", "/org/freedesktop/UPower/devices/DisplayDevice"),
                         MOCK)
display.AddProperty("org.freedesktop.UPower.Device", "ChargeThresholdEnabled", True)
print("mocks ready", flush=True)
nm_process.wait()
