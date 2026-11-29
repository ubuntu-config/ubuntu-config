#!/usr/bin/python3 -I
"""Let applications quit at a shutdown or a reboot before logind starts it, as they do at a logout.

Installed as /usr/local/libexec/stop-application-scopes-before-shutdown by configure-gnome-desktop.sh, and run by
stop-application-scopes-before-shutdown.service in the user's service manager.

Holds a delay inhibitor for shutdown with logind. When logind announces a shutdown or a reboot, it ends the GNOME
session with a logout which neither asks for confirmation nor waits for inhibitors, and waits until gnome-session
exited, at most SESSION_END_TIMEOUT_S seconds. It then stops stop-application-scopes.service, which sends SIGTERM to
the browser process of each Chromium-based application and waits for it to exit, and releases the inhibitor. logind
starts the shutdown once every delay inhibitor is released, or after its InhibitDelayMaxSec= at the latest. When logind
announces that the shutdown does not happen after all, because starting it failed, it starts the service again, if
it was running, and holds a new inhibitor. The ended session stays ended.

A shutdown or a reboot which GNOME's menu started ends the session first, and gnome-session asks logind for it only
then, so the logout fails as the session is already ending, and the helper waits for gnome-session to exit. One
started outside of GNOME, such as systemctl reboot in a terminal, did not end the session: systemd stopped the
applications with SIGTERM together with everything else, so GTK applications, which save their state and quit when
the session ends, saved nothing, and Ptyxis and Text Editor restored state up to their last periodic save.

Ordering every application scope before stop-application-scopes.service lets these applications quit by themselves
at a logout. At a shutdown, logind starts the shutdown as soon as gnome-session released its own inhibitor, which it
does right before it exits, and the helpers of these applications can then die before the user's service manager
starts to stop the graphical session.

It exits with status 1 when logind refuses an inhibitor.
"""

import os
import subprocess
import sys

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

LOGIND = "org.freedesktop.login1"
LOGIND_PATH = "/org/freedesktop/login1"
LOGIND_MANAGER = "org.freedesktop.login1.Manager"
UNIT = "stop-application-scopes.service"
SESSION_MANAGER = "org.gnome.SessionManager"
SESSION_MANAGER_PATH = "/org/gnome/SessionManager"
# gnome-session's logout mode which neither asks for confirmation nor waits for inhibitors, which the shutdown does
# not wait for either. The applications still receive the end of the session, as at any logout.
LOGOUT_MODE_FORCE = 2
# Below the 30 seconds of InhibitDelayMaxSec= which unattended-upgrades sets, and above the 10 seconds gnome-session
# waits for its clients to end, so that the session ends within it, and the browser processes are stopped after it.
SESSION_END_TIMEOUT_S = 15
INHIBITOR_WHO = "Stop application scopes before shutdown"
INHIBITOR_WHY = "Chromium-based applications quit before their helpers are stopped"


def systemctl(*arguments):
    """Runs systemctl for the user's service manager and returns whether it succeeded."""
    return subprocess.run(["systemctl", "--user", *arguments], check=False).returncode == 0


class ShutdownDelay:
    """Holds a delay inhibitor for shutdown on the given connection to the system bus, and when logind announces a
    shutdown, ends the GNOME session and stops UNIT before releasing it.

    When logind refuses a new inhibitor, it prints why to standard error, sets exit_status to 1 and quits the given
    main loop.
    """

    def __init__(self, bus, loop):
        self.bus = bus
        self.loop = loop
        self.fd = None
        self.unit_stopped = False
        self.exit_status = 0
        # While the session ends: the watch of gnome-session's name and the timeout, see end_session().
        self.ending = False
        self.watch_id = 0
        self.timeout_id = 0
        self.session_bus = None

    def inhibit(self):
        """Holds a new inhibitor. Returns whether logind granted it."""
        try:
            result, fds = self.bus.call_with_unix_fd_list_sync(
                LOGIND, LOGIND_PATH, LOGIND_MANAGER, "Inhibit",
                GLib.Variant("(ssss)", ("shutdown", INHIBITOR_WHO, INHIBITOR_WHY, "delay")),
                GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, -1, None, None)
        except GLib.Error as error:
            print(f"cannot hold a shutdown inhibitor: {error.message}", file=sys.stderr, flush=True)
            self.exit_status = 1
            self.loop.quit()
            return False
        # The list keeps a descriptor of its own for each one it returns, which would hold the inhibitor too.
        self.fd = fds.steal_fds()[result.unpack()[0]]
        return True

    def on_prepare_for_shutdown(self, connection, sender, path, interface, signal, parameters):
        """Handles logind's PrepareForShutdown signal, which announces a shutdown, or that it does not happen."""
        (starting,) = parameters.unpack()
        if starting:
            if self.fd is None or self.ending:
                return
            # Only a service which was running is started again when the shutdown does not happen. It is not running
            # anymore also when the end of the graphical session is already stopping it.
            self.unit_stopped = systemctl("--quiet", "is-active", UNIT)
            self.end_session()
        else:
            if self.unit_stopped:
                systemctl("start", UNIT)
                self.unit_stopped = False
            if self.fd is None and self.inhibit():
                print("the shutdown did not happen, holding a shutdown inhibitor again", flush=True)

    def end_session(self):
        """Ends the GNOME session, and calls release() once gnome-session exited, at once without a GNOME session, or
        after SESSION_END_TIMEOUT_S seconds."""
        self.ending = True
        try:
            # A connection of its own, as the shared one would end the process when the session bus stops after the
            # session.
            address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
            bus = Gio.DBusConnection.new_for_address_sync(
                address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None, None)
            (running,) = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                       "NameHasOwner", GLib.Variant("(s)", (SESSION_MANAGER,)), GLib.VariantType("(b)"),
                                       Gio.DBusCallFlags.NONE, -1, None).unpack()
        except GLib.Error as error:
            print(f"cannot end the session: {error.message}", file=sys.stderr, flush=True)
            self.release()
            return
        if not running:
            bus.close_sync(None)
            self.release()
            return
        self.session_bus = bus
        self.timeout_id = GLib.timeout_add_seconds(SESSION_END_TIMEOUT_S, self.on_session_end_timeout)
        # The watch reports a name without owner at once, and also when the bus connection closes, as when the session
        # bus is stopped after the session.
        self.watch_id = Gio.bus_watch_name_on_connection(bus, SESSION_MANAGER, Gio.BusNameWatcherFlags.NONE, None,
                                                         self.on_session_manager_vanished)
        bus.call(SESSION_MANAGER, SESSION_MANAGER_PATH, SESSION_MANAGER, "Logout", GLib.Variant("(u)", (LOGOUT_MODE_FORCE,)),
                 None, Gio.DBusCallFlags.NONE, -1, None, self.on_logout_done)

    def on_logout_done(self, bus, result):
        try:
            bus.call_finish(result)
            print("ending the session", flush=True)
        except GLib.Error as error:
            # As when GNOME's menu started the shutdown, and the session is ending already.
            print(f"the session did not start ending now: {error.message}", flush=True)

    def on_session_manager_vanished(self, connection, name):
        if self.ending:
            print("the session ended", flush=True)
            self.release()

    def on_session_end_timeout(self):
        self.timeout_id = 0
        print(f"the session did not end within {SESSION_END_TIMEOUT_S} seconds", flush=True)
        self.release()
        return GLib.SOURCE_REMOVE

    def release(self):
        """Stops the browser processes left and releases the inhibitor."""
        if self.watch_id:
            Gio.bus_unwatch_name(self.watch_id)
            self.watch_id = 0
        if self.timeout_id:
            GLib.source_remove(self.timeout_id)
            self.timeout_id = 0
        if self.session_bus is not None:
            if not self.session_bus.is_closed():
                self.session_bus.close(None, None, None)
            self.session_bus = None
        if not self.ending:
            return
        self.ending = False
        # Stopping the service, instead of running its command, has every browser process receive SIGTERM once: the
        # end of the graphical session stops the service too, and systemd merges the later stop into the one already
        # running, for which systemctl waits as well. Chromium handles only the first SIGTERM, and a second one kills
        # the browser process at once.
        systemctl("stop", UNIT)
        os.close(self.fd)
        self.fd = None
        print("released the shutdown inhibitor", flush=True)


def main():
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    loop = GLib.MainLoop()
    delay = ShutdownDelay(bus, loop)
    # Subscribing before the inhibitor is held means that no announcement is missed while it is held.
    bus.signal_subscribe(LOGIND, LOGIND_MANAGER, "PrepareForShutdown", LOGIND_PATH, None, Gio.DBusSignalFlags.NONE,
                         delay.on_prepare_for_shutdown)
    if not delay.inhibit():
        return delay.exit_status
    loop.run()
    return delay.exit_status


if __name__ == "__main__":
    sys.exit(main())
