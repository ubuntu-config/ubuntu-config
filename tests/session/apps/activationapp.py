#!/usr/bin/env python3
"""A GTK 4 application with the windows activation-first and activation-second, which activates itself.

Usage: activationapp.py

Its first activation opens both windows, and each later one presents activation-second. Return pressed in a window, and
the action activate-itself, activate the application with g_application_activate(). The action nothing opens no window.
"""

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gio, Gtk  # noqa: E402

windows = []


def on_key_pressed(_controller, keyval, _keycode, _state):
    if keyval != Gdk.KEY_Return:
        return False
    app.activate()
    return True


def on_activate(app):
    if not windows:
        for title in ("activation-first", "activation-second"):
            window = Gtk.ApplicationWindow(application=app, title=title, default_width=500, default_height=300)
            controller = Gtk.EventControllerKey()
            controller.connect("key-pressed", on_key_pressed)
            window.add_controller(controller)
            windows.append(window)
            window.present()
        return
    windows[1].present()


app = Gtk.Application(application_id="com.example.Activation")
for name, handler in (("activate-itself", lambda *_args: app.activate()), ("nothing", lambda *_args: None)):
    action = Gio.SimpleAction.new(name, None)
    action.connect("activate", handler)
    app.add_action(action)
app.connect("activate", on_activate)
app.run()
