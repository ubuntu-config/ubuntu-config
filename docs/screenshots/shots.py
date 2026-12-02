#!/usr/bin/env python3
"""Captures the screenshots of the README in a session of tests/session, run by run-session-tests.sh in place of
session_tests.py. See make-screenshots.sh.

Usage: shots.py SHOT OUT_DIR

Each shot saves the whole screen, at scale 2, as screen.png in OUT_DIR, and the part the README shows into OUT_DIR/docs.
"""

import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time

REPO_DIR = pathlib.Path(__file__).resolve().parents[2]
# Python runs with -I, which leaves the directories of the scripts out of the search path.
sys.path.insert(0, str(REPO_DIR / "tests/session"))

import session_tests  # noqa: E402
from session_tests import (PTYXIS, WEB_PORT, find, install_global_menu, menu_state, saved_screens, serve,  # noqa: E402
                           shown_window, test, wait_for)
from session import SESSION_ENV  # noqa: E402

import gi  # noqa: E402

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib  # noqa: E402

SCALE = 2
THROTTLE = "cpu-throttle-indicator@mitar.tnode.com"
PAGE_TITLE = "Ubuntu desktop configuration"
PAGE = f"""<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<title>{PAGE_TITLE}</title>
<style>
body {{ font-family: "Ubuntu Sans", sans-serif; max-width: 44em; margin: 2.5em auto; line-height: 1.5; color: #222; }}
</style>
<h1>{PAGE_TITLE}</h1>
<p>Scripts which turn an Ubuntu desktop installation into a malleable computer: a system whose behavior is changed to
fit its user, not only through its settings.</p>
"""

# A prompt as Ubuntu's .bashrc sets it, with a user and a host name in place of the test user's and the container's.
PROMPT = r"""PS1='\[\e]0;user@ubuntu: \w\a\]\[\e[01;32m\]user@ubuntu\[\e[00m\]:\[\e[01;34m\]\w\[\e[00m\]\$ '"""
PLAN = """Spring
- sow tomatoes and peppers indoors
- prune the apple tree
Summer
- water the beds in the evening
- pick the beans every other day
"""

GEOMETRY = """(() => {
  const box = actor => { const [x, y] = actor.get_transformed_position(); const [w, h] = actor.get_transformed_size(); return [x, y, w, h]; };
  return {screen: [global.stage.width, global.stage.height], panel: box(Main.panel),
          scale: global.display.get_monitor_scale(0)};
})()"""


def virtual_monitor(width, height):
    """Has GNOME Shell start at the next login with one virtual monitor of the given size in logical pixels, whose scale
    set_scale() then sets."""
    dropin = pathlib.Path.home() / ".config/systemd/user/org.gnome.Shell@ubuntu.service.d"
    dropin.mkdir(parents=True, exist_ok=True)
    (dropin / "95-screenshot-monitor.conf").write_text(
        "[Service]\nExecStart=\n"
        f"ExecStart=/usr/bin/gnome-shell --headless --virtual-monitor {SCALE * width}x{SCALE * height} --mode=%i\n")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)


def display_config(session, method, args=None):
    return session.bus.call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                                 "org.gnome.Mutter.DisplayConfig", method, args, None, Gio.DBusCallFlags.NONE, 10000, None)


def set_scale(session):
    """Sets the scale of the only monitor to SCALE until the next login, as Displays in Settings would."""
    serial, monitors, _, _ = display_config(session, "GetCurrentState").unpack()
    (connector, *_), modes, _ = monitors[0]
    mode = next(m for m in modes if m[6].get("is-current"))
    # 1 applies the configuration without storing it in monitors.xml.
    display_config(session, "ApplyMonitorsConfig", GLib.Variant(
        "(uua(iiduba(ssa{sv}))a{sv})", (serial, 1, [(0, 0, float(SCALE), 0, True, [(connector, mode[0], {})])], {})))
    time.sleep(3)


def mocked_battery():
    """Returns the properties of UPower's display device which GNOME Shell's battery icon follows, or None while the
    mock of UPower has not set them."""
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    try:
        reply = bus.call_sync("org.freedesktop.UPower", "/org/freedesktop/UPower/devices/DisplayDevice",
                              "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", ("org.freedesktop.UPower.Device",)),
                              None, Gio.DBusCallFlags.NO_AUTO_START, 1000, None)
    except GLib.Error:
        return None
    properties = reply.unpack()[0]
    return {key: properties.get(key) for key in ("IsPresent", "State", "Percentage", "ChargeThresholdEnabled")}


def system_bus_has(name):
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                          GLib.Variant("(s)", (name,)), None, Gio.DBusCallFlags.NONE, 1000, None)
    return reply.unpack()[0]


def log_in(session, checks, width, height):
    """Logs in with Ubuntu's wallpaper, the top bar of configure-gnome-desktop.sh with the global menu, and a monitor of
    the given size in logical pixels at scale SCALE."""
    virtual_monitor(width, height)
    # Ubuntu's own wallpaper, in place of the one configure-gnome-desktop.sh sets.
    for key in ("picture-uri", "picture-uri-dark"):
        session.gsettings("org.gnome.desktop.background", key, "'file:///usr/share/backgrounds/warty-final-ubuntu.png'")
    session.gsettings("org.gnome.shell.extensions.ding", "show-trash", "false")
    install_global_menu(session)
    battery = {"IsPresent": True, "State": 5, "Percentage": 75.0, "ChargeThresholdEnabled": True}
    checks.check("the mocks of NetworkManager and UPower run, the battery held at 75% on AC power", bool(wait_for(
        lambda: system_bus_has("org.freedesktop.NetworkManager") and mocked_battery() == battery, 30)), str(mocked_battery()))
    session.login()
    set_scale(session)
    # The test extension turns on GNOME Shell's unsafe mode, whose icon the top bar shows otherwise.
    session.eval("(() => { const u = Main.panel.statusArea.quickSettings._unsafeMode; u._indicator.visible = false; "
                 "u.visible = false; return true; })()")
    # ubuntu-settings sets the font only for a session whose XDG_CURRENT_DESKTOP names ubuntu, as GNOME Shell's does.
    look = {key: subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", key], capture_output=True, text=True,
                                env=os.environ | SESSION_ENV, check=True).stdout.strip()
            for key in ("font-name", "icon-theme", "accent-color")}
    checks.check("the session has Ubuntu's font, icons and accent colour",
                 look == {"font-name": "'Ubuntu Sans 11'", "icon-theme": "'Yaru'", "accent-color": "'orange'"}, str(look))
    geometry = session.eval(GEOMETRY)
    checks.check(f"the screen is {width}x{height} at scale {SCALE}",
                 geometry["screen"] == [width, height] and geometry["scale"] == SCALE, str(geometry))


def open_firefox(session, checks, x, y, width, height):
    """Starts Firefox with a local page and places its window, in logical pixels, and waits for its menus in the top
    bar."""
    pages = pathlib.Path.home() / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    (pages / "index.html").write_text(PAGE)
    serve(pages)
    session.call("spawnCommandLine", f"firefox http://localhost:{WEB_PORT}/index.html")
    window = shown_window(session, None, lambda w: PAGE_TITLE in (w["title"] or ""), 60)
    checks.check("Firefox shows the page", bool(window), str(session.windows()))
    if not window:
        return None
    # Firefox maximizes its first window on a small screen.
    session.eval(f"(() => {{ global.display.list_all_windows().find(w => w.get_id() === {window['id']}).unmaximize(); "
                 "return true; })()")
    time.sleep(1)
    session.call("moveResizeWindow", window["id"], x, y, width, height)
    state = wait_for(lambda: (lambda s: s if s["titles"] and s["titles"][0] == "Firefox" and len(s["titles"]) >= 8 else None)(
        menu_state(session)), 30)
    checks.check("the top bar shows Firefox's menus", bool(state), str(menu_state(session)))
    time.sleep(3)
    return window


def shoot(session, checks, out_dir, name, x, y, width, height):
    """Saves the whole screen as screen.png, and the area given in logical pixels as docs/NAME."""
    screen_width, screen_height = session.eval("[global.stage.width, global.stage.height]")
    path = out_dir / "screen.png"
    session.call("screenshotArea", 0, 0, screen_width, screen_height, str(path))
    checks.check("the screenshot was saved", bool(wait_for(path.exists, 20)))
    if not path.exists():
        return
    (out_dir / "docs").mkdir(exist_ok=True)
    GdkPixbuf.Pixbuf.new_from_file(str(path)).new_subpixbuf(
        round(SCALE * x), round(SCALE * y), round(SCALE * width), round(SCALE * height)).savev(
        str(out_dir / "docs" / name), "png", ["compression"], ["9"])


@test
def top_bar(session, checks, out_dir):
    """The top of a 1280x800 screen, with Firefox focused and its menus in the top bar."""
    log_in(session, checks, 1280, 800)
    window = open_firefox(session, checks, 140, 72, 1040, 680)
    if window:
        shoot(session, checks, out_dir, "top-bar-menus.png", 0, 0, 1280, 240)
    result = {"menu": menu_state(session)}
    session.logout()
    return result


@test
def throttle(session, checks, out_dir):
    """The processor throttling indicator with its menu open, while all but two logical CPUs are busy, which brings the
    processor to one of its limits. On a screen of 1920x1080 the emblem in the middle of Ubuntu's wallpaper is clear of
    the menu."""
    extensions = pathlib.Path.home() / ".local/share/gnome-shell/extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_DIR / "gnome-extensions" / THROTTLE, extensions / THROTTLE)
    session.enable_extensions(THROTTLE)
    log_in(session, checks, 1920, 1080)
    load = subprocess.Popen(["sh", "-c", 'for i in $(seq $(($(nproc) - 2))); do nice -n 19 timeout 120 sh -c "while :; do :; done" & done; wait'],
                            start_new_session=True)
    try:
        # The processor runs at its fast and slow power limits for the first seconds of a load.
        time.sleep(45)
        indicator = f"Main.panel.statusArea['{THROTTLE}']"
        session.eval(f"(() => {{ const i = {indicator}; i.show(); i.menu.open(false); return true; }})()")
        # The indicator samples every few seconds, and its menu shows the last interval.
        time.sleep(8)
        menu = session.eval(f"""(() => {{
          const i = {indicator}; const [x, y] = i.menu.actor.get_transformed_position(); const [w, h] = i.menu.actor.get_transformed_size();
          return {{menu: [x, y, w, h], visible: i.visible, open: i.menu.isOpen}};
        }})()""")
        checks.check("the indicator shows its menu", menu["visible"] and menu["open"], str(menu))
        x, y, width, height = menu["menu"]
        left = x - 24
        shoot(session, checks, out_dir, "processor-throttling.png", left, 0, 1920 - left, min(1080, y + height + 16))
    finally:
        os.killpg(load.pid, signal.SIGTERM)
    session.logout()
    return {"throttle": menu}


@test
def terminal(session, checks, out_dir):
    """A Ptyxis window, configured by configure-ptyxis.sh, returned after logging out and in again, with the commands
    and the output of its last screen dimmed above the prompt of a new shell in the same directory."""
    home = pathlib.Path.home()
    garden = home / "Projects/garden"
    (garden / "photos").mkdir(parents=True)
    (garden / "plan.txt").write_text(PLAN)
    (garden / "seeds.csv").write_text("name,sown\ntomato,2026-03-01\npepper,2026-03-01\n")
    (garden / "README.md").write_text("# Garden\n")
    with open(home / ".bashrc", "a") as bashrc:
        bashrc.write(f"\n{PROMPT}\n")
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")
    session.gsettings("org.gnome.desktop.interface", "cursor-blink", "false")
    # configure-ptyxis.sh configures the default profile, which Ptyxis otherwise creates only when it first starts.
    profile = "b1dcc9dd5262f4c4ddac8a8f1b3b2c5a"
    session.gsettings("org.gnome.Ptyxis", "profile-uuids", f"['{profile}']")
    session.gsettings("org.gnome.Ptyxis", "default-profile-uuid", f"'{profile}'")
    configured = subprocess.run([str(REPO_DIR / "configure-ptyxis.sh"), "--apply"], capture_output=True, text=True)
    (out_dir / "configure-ptyxis.log").write_text(configured.stdout + configured.stderr)
    checks.check("configure-ptyxis.sh configured Ptyxis", configured.returncode == 0, configured.stderr[-500:])

    log_in(session, checks, 1280, 800)
    session.call("clickDockIcon", PTYXIS)
    window = shown_window(session, PTYXIS, lambda w: True)
    checks.check("Ptyxis opened a window", bool(window), str(session.windows()))
    if not window:
        session.logout()
        return {}
    time.sleep(2)
    # The terminal echoes keys typed before the shell prints its prompt ahead of the prompt.
    for command in ("cd Projects/garden", "ls", "cat plan.txt"):
        session.type_text(f"{command}\n")
        time.sleep(1.5)
    checks.check("Ptyxis saved the screen with the output",
                 bool(wait_for(lambda: any("pick the beans" in screen for screen in saved_screens(home)), 20)),
                 repr(saved_screens(home)))
    window = find(session.windows(PTYXIS), lambda w: w["id"] == window["id"])
    x = 67 + (1280 - 67 - window["width"]) // 2
    session.call("moveResizeWindow", window["id"], x, 96, window["width"], window["height"])
    # Ptyxis saves its session a few seconds after a change.
    time.sleep(5)
    session.logout()

    log_in(session, checks, 1280, 800)
    # The launch opens a new window on the current workspace, and the restored window returns to the first one.
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", PTYXIS)
    # The new window opens on the workspace which is current when it maps, so the workspace changes back only after.
    windows = wait_for(lambda: (lambda ws: ws if sorted(w["workspace"] for w in ws) == [0, 1] else None)(session.windows(PTYXIS)), 30)
    restored = find(windows or [], lambda w: w["workspace"] == 0)
    checks.check("the window returned to its workspace, and the launch opened a new one on the current workspace",
                 bool(restored), str(session.windows(PTYXIS)))
    if not restored:
        session.logout()
        return {}
    session.call("activateWorkspace", 0)
    session.call("activateWindow", restored["id"])
    time.sleep(3)
    restored = find(session.windows(PTYXIS), lambda w: w["id"] == restored["id"])
    margin = 32
    shoot(session, checks, out_dir, "terminal-restored.png", restored["x"] - margin, restored["y"] - margin,
          restored["width"] + 2 * margin, restored["height"] + 2 * margin)
    session.logout()
    return {"window": restored, "screens": saved_screens(home)}


if __name__ == "__main__":
    sys.exit(session_tests.main())
