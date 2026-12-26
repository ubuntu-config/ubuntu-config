#!/usr/bin/env python3
"""A window whose menus change when they open, for the tests of the global menu.

Usage: dynamicmenuapp.py

It exports its menu bar over com.canonical.dbusmenu and registers it with com.canonical.AppMenu.Registrar, as Electron
does on Wayland. As Firefox does, it updates a menu only when it is told that the menu opened, with the event "opened".
N counts the updates of a menu, from 0:

    Rows    has the items "Row N" and "Keep", and replaces "Row N" with a new item, announced with LayoutUpdated
    Marks   has the item "Mark N", whose label changes, announced with ItemsPropertiesUpdated
    Nested  has the submenu "Sub" with the items "Sub row N" and "Sub keep", which changes as Rows does
    Later   has the item "Later N", and changes only when the test asks for it
    Silent  has the item "Silent item", and the application does not answer to AboutToShow for it

The window is a GTK 4 window titled "dynamic-menu-window", with a focused text field. The test calls the methods of the
interface local.DynamicMenuApp on the object /local/DynamicMenuApp of the session bus name local.DynamicMenuApp:
ChangeLater() changes the menu Later, Text() returns the text of the text field, and Events() returns the events of the
menus so far, each as the event and the label, such as "opened Rows" or "clicked Keep".
"""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

NAME = "local.DynamicMenuApp"
MENU_PATH = "/com/canonical/menu/1"
DBUSMENU = "com.canonical.dbusmenu"
INTERFACES = Gio.DBusNodeInfo.new_for_xml("""<node>
  <interface name='local.DynamicMenuApp'>
    <method name='ChangeLater'/>
    <method name='Text'>
      <arg name='text' type='s' direction='out'/>
    </method>
    <method name='Events'>
      <arg name='events' type='as' direction='out'/>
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
    <method name='AboutToShow'>
      <arg name='id' type='i' direction='in'/>
      <arg name='needUpdate' type='b' direction='out'/>
    </method>
    <method name='Event'>
      <arg name='id' type='i' direction='in'/>
      <arg name='eventId' type='s' direction='in'/>
      <arg name='data' type='v' direction='in'/>
      <arg name='timestamp' type='u' direction='in'/>
    </method>
    <signal name='LayoutUpdated'>
      <arg name='revision' type='u'/>
      <arg name='parent' type='i'/>
    </signal>
    <signal name='ItemsPropertiesUpdated'>
      <arg name='updatedProps' type='a(ia{sv})'/>
      <arg name='removedProps' type='a(ias)'/>
    </signal>
  </interface>
</node>""")

ROWS, MARKS, NESTED, SUB, LATER, SILENT = 10, 20, 30, 31, 40, 50

bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
updates = dict.fromkeys((ROWS, MARKS, SUB, LATER), 0)
events = []
unanswered = []
Gtk.init()
entry = Gtk.Entry()


def tree():
    """Returns the menus as (ID, label, children), with None as the children of an item without a submenu. An item which
    replaces another one has a new ID."""
    rows, sub = updates[ROWS], updates[SUB]
    return (0, "", [
        (ROWS, "_Rows", [(1000 + rows, f"Row {rows}", None), (11, "_Keep", None)]),
        (MARKS, "_Marks", [(21, f"Mark {updates[MARKS]}", None)]),
        (NESTED, "_Nested", [(SUB, "Sub", [(2000 + sub, f"Sub row {sub}", None), (32, "Sub keep", None)])]),
        (LATER, "_Later", [(41, f"Later {updates[LATER]}", None)]),
        (SILENT, "_Silent", [(51, "Silent item", None)]),
    ])


def find(number, node):
    if node[0] == number:
        return node
    return next((found for child in node[2] or [] if (found := find(number, child))), None)


def layout(node):
    number, label, children = node
    properties = {"label": GLib.Variant("s", label)}
    if children is not None:
        properties["children-display"] = GLib.Variant("s", "submenu")
    return GLib.Variant("(ia{sv}av)", (number, properties, [layout(child) for child in children or []]))


def emit(signal, parameters):
    bus.emit_signal(None, MENU_PATH, DBUSMENU, signal, parameters)


def change(number):
    updates[number] += 1
    if number == MARKS:
        label = GLib.Variant("s", f"Mark {updates[MARKS]}")
        emit("ItemsPropertiesUpdated", GLib.Variant("(a(ia{sv})a(ias))", ([(21, {"label": label})], [])))
    else:
        emit("LayoutUpdated", GLib.Variant("(ui)", (sum(updates.values()), number)))


def menu_call(_connection, _sender, _path, _interface, method, parameters, invocation):
    if method == "GetLayout":
        node = find(parameters.unpack()[0], tree())
        if node:
            invocation.return_value(GLib.Variant.new_tuple(GLib.Variant("u", sum(updates.values())), layout(node)))
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.InvalidArgs", "No such item")
    elif method == "AboutToShow":
        if parameters.unpack()[0] == SILENT:
            unanswered.append(invocation)
        else:
            invocation.return_value(GLib.Variant("(b)", (False,)))
    elif method == "Event":
        number, event = parameters.unpack()[:2]
        node = find(number, tree())
        events.append(f"{event} {node[1].replace('_', '') if node else number}")
        invocation.return_value(None)
        if event == "opened" and number in (ROWS, MARKS, SUB):
            change(number)


def test_call(_connection, _sender, _path, _interface, method, _parameters, invocation):
    if method == "ChangeLater":
        change(LATER)
        invocation.return_value(None)
    elif method == "Text":
        invocation.return_value(GLib.Variant("(s)", (entry.get_text(),)))
    else:
        invocation.return_value(GLib.Variant("(as)", (events,)))


bus.register_object(MENU_PATH, INTERFACES.lookup_interface(DBUSMENU), menu_call, None, None)
bus.register_object("/local/DynamicMenuApp", INTERFACES.lookup_interface(NAME), test_call, None, None)
bus.call_sync("com.canonical.AppMenu.Registrar", "/com/canonical/AppMenu/Registrar", "com.canonical.AppMenu.Registrar",
              "RegisterWindow", GLib.Variant("(uo)", (1, MENU_PATH)), None, Gio.DBusCallFlags.NONE, -1, None)
# The name is owned before the window opens, so that a test which found the window can call the methods.
bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
              GLib.Variant("(su)", (NAME, 0)), None, Gio.DBusCallFlags.NONE, -1, None)
window = Gtk.Window(title="dynamic-menu-window", default_width=400, default_height=300, child=entry)
window.present()
entry.grab_focus()
GLib.MainLoop().run()
