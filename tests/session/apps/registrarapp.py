#!/usr/bin/env python3
"""Windows whose menus are registered with com.canonical.AppMenu.Registrar when a test asks for it, for the tests of the
global menu.

Usage: registrarapp.py

It registers its windows as Electron does on Wayland, with numbers of its own, counting from 1, and exports the menu of
window N over com.canonical.dbusmenu under /com/canonical/menu/N. The menu of window N has one title, Menu N, with one
item, Item N. An application can register a window before or after the compositor shows the window, so the test chooses
the order.

The windows are GTK 4 windows titled "registrar-window-N". Window 1 opens at the start, without a menu. The test calls
the methods of the interface local.RegistrarApp on the object /local/RegistrarApp of the session bus name
local.RegistrarApp: OpenWindow(N) opens window N, and RegisterMenu(N) exports and registers the menu of window N, also
when window N is not open yet.
"""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

NAME = "local.RegistrarApp"
INTERFACES = Gio.DBusNodeInfo.new_for_xml("""<node>
  <interface name='local.RegistrarApp'>
    <method name='OpenWindow'>
      <arg name='number' type='u' direction='in'/>
    </method>
    <method name='RegisterMenu'>
      <arg name='number' type='u' direction='in'/>
    </method>
  </interface>
  <interface name='com.canonical.dbusmenu'>
    <method name='GetLayout'>
      <arg name='parentId' type='i' direction='in'/>
      <arg name='recursionDepth' type='i' direction='in'/>
      <arg name='propertyNames' type='as' direction='in'/>
      <arg name='revision' type='u' direction='out'/>
      <arg name='layout' type='(ia{sv}av)' direction='out'/>
    </method>
  </interface>
</node>""")

bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
windows = []


def open_window(number):
    window = Gtk.Window(title=f"registrar-window-{number}", default_width=400, default_height=300)
    window.present()
    windows.append(window)


def layout(number):
    """Returns the whole menu of a window, as GetLayout does for its root."""
    submenu = {"children-display": GLib.Variant("s", "submenu")}
    item = GLib.Variant("(ia{sv}av)", (2, {"label": GLib.Variant("s", f"Item {number}")}, []))
    title = GLib.Variant("(ia{sv}av)", (1, submenu | {"label": GLib.Variant("s", f"Menu {number}")}, [item]))
    return GLib.Variant("(u(ia{sv}av))", (1, (0, submenu, [title])))


def register_menu(number):
    path = f"/com/canonical/menu/{number}"
    bus.register_object(path, INTERFACES.lookup_interface("com.canonical.dbusmenu"),
                        lambda *arguments: arguments[-1].return_value(layout(number)), None, None)
    bus.call_sync("com.canonical.AppMenu.Registrar", "/com/canonical/AppMenu/Registrar",
                  "com.canonical.AppMenu.Registrar", "RegisterWindow", GLib.Variant("(uo)", (number, path)), None,
                  Gio.DBusCallFlags.NONE, -1, None)


def method_call(_connection, _sender, _path, _interface, method, parameters, invocation):
    {"OpenWindow": open_window, "RegisterMenu": register_menu}[method](*parameters.unpack())
    invocation.return_value(None)


bus.register_object("/local/RegistrarApp", INTERFACES.lookup_interface(NAME), method_call, None, None)
# The name is owned before window 1 opens, so that a test which found the window can call the methods.
bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
              GLib.Variant("(su)", (NAME, 0)), None, Gio.DBusCallFlags.NONE, -1, None)
open_window(1)
GLib.MainLoop().run()
