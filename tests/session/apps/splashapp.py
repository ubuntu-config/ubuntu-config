#!/usr/bin/env python3
"""A program which shows a splash screen before its window, as LibreOffice does, for the tests of the focus.

Usage: splashapp.py

The window "splash-screen" opens without the activation token of the launch, so that it does not receive the focus with
focus-new-windows set to strict, and closes after a moment. The window "splash-document" opens a moment later, with the
token.
"""

import os

# GTK gives the token in the environment to the first window.
token = os.environ.pop("XDG_ACTIVATION_TOKEN", "") or os.environ.get("DESKTOP_STARTUP_ID", "")
os.environ.pop("DESKTOP_STARTUP_ID", None)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk  # noqa: E402

# How long the splash screen is shown, and how long no window is, in milliseconds.
SPLASH_MS = 3000
PAUSE_MS = 500


def close_splash():
    splash.destroy()
    GLib.timeout_add(PAUSE_MS, open_document)


def open_document():
    window = Gtk.Window(title="splash-document", default_width=500, default_height=300)
    window.set_startup_id(token)
    window.present()


Gtk.init()
splash = Gtk.Window(title="splash-screen", default_width=300, default_height=200, decorated=False)
splash.present()
GLib.timeout_add(SPLASH_MS, close_splash)
GLib.MainLoop().run()
