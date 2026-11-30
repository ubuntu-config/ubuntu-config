#!/usr/bin/env python3
"""A stand-in for Sushi, the previewer of files, for the tests of Desktop Icons NG.

Usage: fake_previewer.py LOG

It owns org.gnome.NautilusPreviewer on the session bus with the interface org.gnome.NautilusPreviewer2 of Sushi, and
appends the URI of each file which ShowFile asks it to preview to LOG, one per line. It shows no window.
"""

import sys

from gi.repository import Gio, GLib

INTERFACE = """<node>
  <interface name='org.gnome.NautilusPreviewer2'>
    <method name='ShowFile'>
      <arg name='FileUri' type='s' direction='in'/>
      <arg name='WindowHandle' type='s' direction='in'/>
      <arg name='CloseIfAlreadyShown' type='b' direction='in'/>
      <arg name='ActivationToken' type='s' direction='in'/>
    </method>
    <method name='Close'/>
  </interface>
</node>"""

log = sys.argv[1]


def method_call(connection, sender, path, interface, method, parameters, invocation):
    if method == "ShowFile":
        with open(log, "a") as file:
            file.write(parameters.unpack()[0] + "\n")
    invocation.return_value(None)


def bus_acquired(connection, name):
    connection.register_object("/org/gnome/NautilusPreviewer", Gio.DBusNodeInfo.new_for_xml(INTERFACE).interfaces[0],
                               method_call, None, None)


Gio.bus_own_name(Gio.BusType.SESSION, "org.gnome.NautilusPreviewer", Gio.BusNameOwnerFlags.NONE, bus_acquired, None, None)
GLib.MainLoop().run()
