#!/usr/bin/env python3
"""A GTK 4 window which runs a command when Return is pressed in it, as a terminal does, with an activation token.

Usage: commandwindow.py TITLE COMMAND...

The command receives the token which the window requests for the key press in XDG_ACTIVATION_TOKEN, with which a
compositor focuses the window the command opens, or which it passes on to a running application.
"""

import os
import subprocess
import sys

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gtk  # noqa: E402

title, command = sys.argv[1], sys.argv[2:]


def on_key_pressed(_controller, keyval, _keycode, _state):
    if keyval != Gdk.KEY_Return:
        return False
    token = Gdk.Display.get_default().get_app_launch_context().get_startup_notify_id(None, None)
    subprocess.Popen(command, env=os.environ | {"XDG_ACTIVATION_TOKEN": token}, start_new_session=True)
    return True


def on_activate(app):
    window = Gtk.ApplicationWindow(application=app, title=title, default_width=500, default_height=300)
    controller = Gtk.EventControllerKey()
    controller.connect("key-pressed", on_key_pressed)
    window.add_controller(controller)
    window.present()


app = Gtk.Application()
app.connect("activate", on_activate)
app.run()
