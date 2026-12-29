#!/usr/bin/env python3
"""Runs one test in a GNOME session of the user running it, in the container of run-session-tests.sh. See README.

Usage: session_tests.py TEST OUT_DIR

OUT_DIR receives the files the test writes, and result.json with its checks. The exit status is 0 when every check
passed.
"""

import functools
import itertools
import json
import os
import pathlib
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import zlib

# Python runs with -I, which leaves this directory out of the search path.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from session import REPO_DIR, TEST_EXTENSION, Checks, Session, cgroup_of, processes, unit_of, wait_for  # noqa: E402

import gi  # noqa: E402

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib  # noqa: E402

TESTS = {}


def test(function):
    TESTS[function.__name__.replace("_", "-")] = function
    return function


def write_desktop_file(directory, app_id, name, command, extra=""):
    """Writes a desktop file, whose command line is a shell's, with % escaped as the Exec key needs it, and with extra
    as further lines."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{app_id}.desktop").write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={name}\n"
        f"Exec=sh -c '{command.replace('%', '%%')}'\n"
        f"{extra}"
    )


def forking_command(tag):
    """Returns a command which starts two processes the moment it runs, as Chromium starts its zygotes, and then
    becomes a third, each a sleep whose argument is tag followed by its number, so that the test finds them."""
    return f"sleep {tag}1 & sleep {tag}2 & exec sleep {tag}3"


@test
def spawn_scopes(session, checks, out_dir):
    """Every way the session starts an application puts it into a scope of its own before it runs, so that the
    processes it starts at once are in that scope too, and logging out ends them. The application started at login
    by gnome-session, one started from the overview or the dash, and a command run with Alt+F2."""
    home = pathlib.Path.home()
    ways = {
        # tag: (how it is started, the application ID which names the scope)
        "6001": ("at login", "scope\\x2dautostart"),
        "6002": ("from the dash", "scope\\x2dtest"),
        "6003": ("with Alt+F2", "sh"),
    }
    write_desktop_file(home / ".config/autostart", "scope-autostart", "Scope autostart", forking_command("6001"))
    write_desktop_file(home / ".local/share/applications", "scope-test", "Scope test", forking_command("6002"))

    session.login()
    session.call("activateApp", "scope-test.desktop")
    session.call("spawnCommandLine", f"sh -c '{forking_command('6003')}'")

    shell_unit = "org.gnome.Shell@ubuntu.service"
    found = {}
    for tag, (how, name) in ways.items():
        pids = wait_for(lambda: (lambda p: p if len(p) == 3 else None)(processes(rf"^sleep {tag}[123]$")), 20) or []
        units = {pid: unit_of(cgroup_of(pid)) for pid in pids}
        found[tag] = units
        scope = re.compile(rf"^app-gnome-{re.escape(name)}-[0-9]+\.scope$")
        checks.check(f"started {how}", len(pids) == 3, f"{len(pids)} of 3 processes")
        if pids:
            same = len(set(units.values())) == 1
            checks.check(f"every process started {how} in its scope", same and all(scope.match(u or "") for u in units.values()),
                         str(units))
            checks.check(f"no process started {how} in GNOME Shell's unit", shell_unit not in units.values(), str(units))

    session.logout()
    left = processes(r"^sleep 600[123][123]$")
    checks.check("logging out ended every application", not left, f"left: {left}")
    return {"units": found}


TEXT_EDITOR = "org.gnome.TextEditor.desktop"
DRAFT_TEXT = "unsaved draft text"
LATE_TEXT = "typed right before logging out"


def find(windows, predicate):
    return next((w for w in windows if predicate(w)), None)


def shown_window(session, app, predicate, timeout=20):
    """Waits until the application has a window matching predicate which is shown, has a size and, as a new window
    should, the focus, and returns it, or the matching window as it is after timeout, or None."""
    shown = wait_for(lambda: find(session.windows(app), lambda w: predicate(w) and w["width"] > 0 and w["focused"]), timeout)
    return shown or find(session.windows(app), predicate)


def close_window(session, app, window):
    """Closes a window of the application as its close button does, and returns whether it is gone within 10 seconds."""
    session.eval(f"(() => {{ global.get_window_actors().map(a => a.meta_window).find(w => w.get_id() === {window['id']})"
                 ".delete(global.get_current_time()); return true; })()")
    return bool(wait_for(lambda: not find(session.windows(app), lambda w: w["id"] == window["id"]), 10))


def window_summary(window):
    return {k: window[k] for k in ("title", "workspace", "focused", "x", "y", "width", "height")} if window else None


@test
def text_editor(session, checks, out_dir):
    """Text Editor returns its windows to their workspaces after logging out and in again, with the text typed into a
    document never saved, also right before logging out, and without activating them, while every launch, from the
    dock or of a file opened from a terminal, opens a new window on the current workspace and focuses it. Its unsaved
    documents do not hold the logout."""
    home = pathlib.Path.home()
    document = home / "one.txt"
    document.write_text("first line\n")
    drafts = home / ".local/share/org.gnome.TextEditor/drafts"
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{TEXT_EDITOR}']")

    session.login()
    workspaces = session.call("workspaces")
    checks.check("the session has the 12 workspaces configured", workspaces["count"] == 12, str(workspaces))

    # Started from the dock on workspace 2, it opens a new document, into which text is typed and never saved.
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", TEXT_EDITOR)
    draft = shown_window(session, TEXT_EDITOR, lambda w: True)
    checks.check("started from the dock on the current workspace, focused",
                 draft and draft["workspace"] == 1 and draft["focused"], str(window_summary(draft)))
    if not draft:
        return {}
    # The document accepts text once it shows, a moment after the window gained the focus.
    time.sleep(1)
    session.type_text(DRAFT_TEXT)
    saved = wait_for(lambda: drafts.is_dir() and any(DRAFT_TEXT in p.read_text(errors="replace") for p in drafts.iterdir()), 20)
    checks.check("the typed text autosaved as a draft", saved,
                 str([p.read_text(errors="replace")[:80] for p in drafts.iterdir()]) if drafts.is_dir() else "no drafts")

    # A file opened from a terminal on workspace 5 opens in a new window there.
    session.call("activateWorkspace", 4)
    session.run_in_session("gio", "open", str(document))
    opened = shown_window(session, TEXT_EDITOR, lambda w: "one.txt" in (w["title"] or ""))
    checks.check("a file opened from a terminal opens in a new window on the current workspace, focused",
                 opened and opened["workspace"] == 4 and opened["focused"], str(window_summary(opened)))

    # Clicked in the dock on workspace 8, where it has no window, it opens a new window there.
    session.call("activateWorkspace", 7)
    known = {w["id"] for w in session.windows(TEXT_EDITOR)}
    session.call("clickDockIcon", TEXT_EDITOR)
    third = shown_window(session, TEXT_EDITOR, lambda w: w["id"] not in known)
    checks.check("clicked in the dock on a workspace without its window, it opens a new one there, focused",
                 third and third["workspace"] == 7 and third["focused"], str(window_summary(third)))
    after_launches = session.windows(TEXT_EDITOR)
    checks.check("launches left the earlier windows on their workspaces",
                 find(after_launches, lambda w: w["id"] == draft["id"] and w["workspace"] == 1)
                 and find(after_launches, lambda w: opened and w["id"] == opened["id"] and w["workspace"] == 4),
                 str([window_summary(w) for w in after_launches]))

    # The session is saved a few seconds after the last change, as auto-save-delay says.
    time.sleep(6)
    # Text typed less than auto-save-delay before logging out is saved only when Text Editor quits at the end of the
    # session.
    if third:
        session.type_text(LATE_TEXT)
        time.sleep(0.5)
    first = session.windows(TEXT_EDITOR)
    held = [i for i in session.inhibitors() if i["app"].startswith("org.gnome.TextEditor")]
    checks.check("Text Editor holds no logout for its unsaved documents", not held, str(held))
    dialogs = session.logout()
    listed = [d["applications"] for shown in dialogs for d in shown["dialogs"] if d["type"] == "EndSessionDialog"]
    checks.check("logging out shows no dialog listing Text Editor", not listed, str(dialogs))

    session.login()
    session.call("activateWorkspace", 10)
    session.call("clickDockIcon", TEXT_EDITOR)
    shown_window(session, TEXT_EDITOR, lambda w: w["workspace"] == 10)
    time.sleep(2)
    second = session.windows(TEXT_EDITOR)
    restored_draft = find(second, lambda w: w["workspace"] == 1)
    restored_file = find(second, lambda w: "one.txt" in (w["title"] or ""))
    new = find(second, lambda w: w["workspace"] == 10)
    checks.check("the document with the draft returns to its workspace, not focused",
                 restored_draft and not restored_draft["focused"], str(window_summary(restored_draft)))
    checks.check("the file returns to its workspace, not focused",
                 restored_file and restored_file["workspace"] == 4 and not restored_file["focused"], str(window_summary(restored_file)))
    checks.check("the launch after logging in opens a new window on the current workspace, focused",
                 new and new["focused"], str(window_summary(new)))
    checks.check("restoring switched no workspace", session.call("workspaces")["active"] == 10, str(session.call("workspaces")))
    # Restoring a session can ask mutter to activate a window without an event of the user behind the request,
    # which makes mutter mark the window as demanding attention.
    attention = [window_summary(w) for w in session.windows(TEXT_EDITOR) if w["demandsAttention"]]
    checks.check("no restored window demands attention", not attention, str(attention))

    # The draft has the text typed before logging out.
    if restored_draft:
        session.call("activateWindow", restored_draft["id"])
        wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["id"] == restored_draft["id"] and w["focused"]), 10)
        session.press("a", "Control_L")
        session.press("c", "Control_L")
        text = wait_for(lambda: session.call("clipboardText"), 10)
        checks.check("the draft has the text typed before logging out", text and DRAFT_TEXT in text, repr(text))
    restored_late = find(second, lambda w: w["workspace"] == 7)
    checks.check("the document typed into right before logging out returns to its workspace",
                 restored_late, str([window_summary(w) for w in second]))
    if restored_late:
        session.call("activateWindow", restored_late["id"])
        wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["id"] == restored_late["id"] and w["focused"]), 10)
        session.press("a", "Control_L")
        session.press("c", "Control_L")
        # The clipboard still has the text copied from the other draft until the copy here replaces it.
        copied = wait_for(lambda: LATE_TEXT in (session.call("clipboardText") or ""), 10)
        checks.check("it has the text typed right before logging out", copied, repr(session.call("clipboardText")))
    session.logout()
    return {"before": first, "after": second, "dialogs": dialogs}


@test
def workspace_attention(session, checks, out_dir):
    """A window which demands attention on another workspace does not move the user to it: when a window demands
    attention and after a workspace switch, Desktop Icons NG activates the topmost window of the active workspace,
    and mutter lists the windows of other workspaces which demand attention first."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{TEXT_EDITOR}']")
    session.login()

    # A window on workspace 2, and another one on workspace 5, where it is the topmost window.
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", TEXT_EDITOR)
    first = shown_window(session, TEXT_EDITOR, lambda w: True)
    session.call("activateWorkspace", 4)
    # The dock lists the windows of the active workspace a moment after a switch, and a click before that activates
    # the window of the previous workspace.
    time.sleep(1)
    session.call("clickDockIcon", TEXT_EDITOR)
    second = shown_window(session, TEXT_EDITOR, lambda w: not first or w["id"] != first["id"])
    checks.check("Text Editor has a window on workspace 2 and one on workspace 5",
                 first and second and first["workspace"] == 1 and second["workspace"] == 4,
                 str([window_summary(first), window_summary(second)]))
    if not first or not second:
        return {}

    session.call("activateWorkspace", 2)
    time.sleep(1)
    session.call("setDemandsAttention", first["id"])
    time.sleep(1)
    workspaces = session.call("workspaces")
    marked = find(session.windows(TEXT_EDITOR), lambda w: w["id"] == first["id"])
    checks.check("a window on another workspace demanding attention leaves the workspace as it is",
                 workspaces["active"] == 2 and marked and marked["demandsAttention"],
                 f"{workspaces} {window_summary(marked)} demands attention {marked and marked['demandsAttention']}")

    for target, what in ((3, "a workspace without windows"), (4, "a workspace with a window")):
        session.call("activateWorkspace", target)
        time.sleep(1)
        workspaces = session.call("workspaces")
        checks.check(f"switching to {what} stays there", workspaces["active"] == target, str(workspaces))
    focused = find(session.windows(TEXT_EDITOR), lambda w: w["focused"])
    checks.check("the topmost window of the workspace has the focus", focused and focused["id"] == second["id"],
                 str(window_summary(focused)))
    session.logout()
    return {}


PTYXIS = "org.gnome.Ptyxis.desktop"
CALCULATOR = "org.gnome.Calculator.desktop"
FILES = "org.gnome.Nautilus.desktop"


def saved_screens(home):
    """Returns the text of each screen which Ptyxis saved with its session, or none before it saved any."""
    try:
        data = (home / ".local" / "state" / "org.gnome.Ptyxis" / "screens.gvariant").read_bytes()
    except FileNotFoundError:
        return []
    return list(GLib.Variant.new_from_bytes(GLib.VariantType("a{ss}"), GLib.Bytes.new(data), False).unpack().values())


def continued(earlier, later):
    """Whether each of the earlier screens continues in one of the later ones, followed by the output of a new shell,
    as a restore shows it."""
    return bool(earlier) and all(any(screen.startswith(old + "\n") for screen in later) for old in earlier)


def pwd_and_copy_terminal(session, window):
    """Runs pwd in the shell of a Ptyxis window and returns the text of its terminal, as selecting all and copying gives
    it, or an empty string when the clipboard has no text within 10 seconds."""
    session.call("activateWindow", window["id"])
    wait_for(lambda: find(session.windows(PTYXIS), lambda w: w["id"] == window["id"] and w["focused"]), 10)
    time.sleep(1)
    # Ptyxis can stand still for a second or more on a busy machine, and then handles shortcuts pressed meanwhile before
    # the output of the command. They are pressed only once Ptyxis saved the screen with the output.
    shown = f"shown{window['id']}"
    session.type_text(f"pwd; echo {shown}\n")
    wait_for(lambda: any(f"\n{shown}" in screen for screen in saved_screens(pathlib.Path.home())), 15)
    # The copy can come late too. The clipboard is cleared, so that the text in it is the one copied here.
    session.call("clearClipboard")
    session.press("a", "Control_L", "Shift_L")
    session.press("c", "Control_L", "Shift_L")
    return wait_for(lambda: session.call("clipboardText"), 10) or ""


@test
def ptyxis(session, checks, out_dir):
    """Ptyxis returns its windows to their workspaces, positions and sizes after logging out and in again, each with
    the screen it showed and a new shell in the directory the old one was in, without activating them, while every
    launch from the dock opens a new window on the current workspace and focuses it. The screens survive logging out
    and in once more without using the windows. Logging out while a program runs in it lists Ptyxis in GNOME's
    dialog."""
    # The shells run with Ubuntu's .bashrc, which the user's home received from /etc/skel.
    home = pathlib.Path.home()
    (home / "one").mkdir()
    (home / "two").mkdir()
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")

    session.login()
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", PTYXIS)
    first = shown_window(session, PTYXIS, lambda w: True)
    checks.check("started from the dock on the current workspace, focused",
                 first and first["workspace"] == 1 and first["focused"], str(window_summary(first)))
    if not first:
        return {}
    time.sleep(1)
    session.type_text("cd one\necho first screen\n")
    # GNOME Shell can deliver the typed keys after type_text() returns, and switching the workspace moves the keyboard
    # focus away from the window, so the workspace is switched only once Ptyxis saved the screen with the command's
    # output.
    checks.check("the first window ran the typed command",
                 wait_for(lambda: any("\nfirst screen" in screen for screen in saved_screens(home)), 15))

    session.call("activateWorkspace", 4)
    session.call("clickDockIcon", PTYXIS)
    second = shown_window(session, PTYXIS, lambda w: w["id"] != first["id"])
    checks.check("clicked in the dock on a workspace without its window, it opens a new one there, focused",
                 second and second["workspace"] == 4 and second["focused"], str(window_summary(second)))
    if not second:
        return {}
    time.sleep(1)
    session.type_text("cd two\necho second screen\n")
    geometry = (100, 120, 1000, 600)
    session.call("moveResizeWindow", second["id"], *geometry)

    # Ptyxis saves its session a few seconds after a change, and a program running in a terminal holds the logout.
    time.sleep(5)
    session.type_text("sleep 600\n")
    time.sleep(1)
    before = session.windows(PTYXIS)
    dialogs = session.logout()
    listed = [d["applications"] for shown in dialogs for d in shown["dialogs"] if d["type"] == "EndSessionDialog"]
    checks.check("logging out while a program runs lists Ptyxis by name", listed == [["Terminal"]], str(dialogs))
    ended = {"first": saved_screens(home)}

    session.login()
    session.call("activateWorkspace", 10)
    session.call("clickDockIcon", PTYXIS)
    new = shown_window(session, PTYXIS, lambda w: w["workspace"] == 10, 30)
    time.sleep(2)
    after = session.windows(PTYXIS)
    restored_first = find(after, lambda w: w["workspace"] == 1)
    restored_second = find(after, lambda w: w["workspace"] == 4)
    checks.check("the first window returns to its workspace, not focused",
                 restored_first and not restored_first["focused"], str(window_summary(restored_first)))
    checks.check("the second window returns to its workspace, not focused",
                 restored_second and not restored_second["focused"], str(window_summary(restored_second)))
    if restored_second:
        placed = (restored_second["x"], restored_second["y"], restored_second["width"], restored_second["height"])
        checks.check("the second window returns to its position and size", placed == geometry, f"{placed}, was {geometry}")
    checks.check("the launch after logging in opens a new window on the current workspace, focused",
                 new and new["workspace"] == 10 and new["focused"], str(window_summary(new)))
    checks.check("restoring switched no workspace", session.call("workspaces")["active"] == 10, str(session.call("workspaces")))
    # Restoring a session can ask mutter to activate a window without an event of the user behind the request,
    # which makes mutter mark the window as demanding attention.
    attention = [window_summary(w) for w in session.windows(PTYXIS) if w["demandsAttention"]]
    checks.check("no restored window demands attention", not attention, str(attention))

    # The restored windows are left alone, and the session saves each of them again with its whole screen, followed by
    # the prompt of its new shell.
    checks.check("without using the restored windows, the session saves their whole screens again",
                 wait_for(lambda: continued(ended["first"], saved_screens(home)), 15),
                 repr({"before": ended["first"], "now": saved_screens(home)}))

    # Logging out and in again without using any window brings back each window of the session before, also the one
    # opened by the launch, with its whole screen, so that the screens survive any number of logins.
    session.logout()
    ended["second"] = saved_screens(home)
    session.login()
    session.call("activateWorkspace", 7)
    session.call("clickDockIcon", PTYXIS)
    again = shown_window(session, PTYXIS, lambda w: w["workspace"] == 7, 30)
    checks.check("the launch after logging in once more opens a new window on the current workspace, focused",
                 again and again["focused"], str(window_summary(again)))
    returned = wait_for(lambda: (lambda ws: ws if len(ws) == len(after) + 1 else None)(session.windows(PTYXIS)), 15)
    checks.check("logging out and in once more brings back every window",
                 returned and sorted(w["workspace"] for w in returned) == sorted([7] + [w["workspace"] for w in after]),
                 str([window_summary(w) for w in session.windows(PTYXIS)]))
    checks.check("logging out and in once more without using the windows keeps their whole screens",
                 wait_for(lambda: continued(ended["second"], saved_screens(home)), 15),
                 repr({"before": ended["second"], "now": saved_screens(home)}))
    restored_first = find(session.windows(PTYXIS), lambda w: w["workspace"] == 1)
    restored_second = find(session.windows(PTYXIS), lambda w: w["workspace"] == 4)

    texts = {}
    for name, window, directory in (("first", restored_first, "one"), ("second", restored_second, "two")):
        if not window:
            continue
        text = pwd_and_copy_terminal(session, window)
        texts[name] = text
        checks.check(f"the {name} window shows its screen from before logging out", f"{name} screen" in text, repr(text[-300:]))
        checks.check(f"the {name} window's new shell is in the directory of the old one", f"{home}/{directory}\n" in text,
                     repr(text[-300:]))
    session.logout()
    return {"before": before, "after": after, "dialogs": dialogs, "screens": ended, "texts": texts}


@test
def ptyxis_quick_end(session, checks, out_dir):
    """Ptyxis keeps a window and a directory changed shortly before it ends. Logging out less than 3 seconds after a new
    window opened and a cd in it, before Ptyxis's queued save, brings both back, as Ptyxis writes the session when it
    shuts down (patches/ptyxis/save-session-at-shutdown.patch). After SIGTERM, which Ptyxis does not handle, a window
    opened 5 seconds before returns to its workspace, position and size, as GTK saves the name mutter places a window
    by a second after the window is realized, instead of every 15 seconds only (patches/gtk4/
    application-save-on-window-change.patch)."""
    home = pathlib.Path.home()
    (home / "one").mkdir()
    (home / "two").mkdir()
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")
    second_geometry = (100, 120, 1000, 600)
    third_geometry = (300, 200, 900, 500)

    session.login()
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", PTYXIS)
    first = shown_window(session, PTYXIS, lambda w: True)
    if not first:
        checks.check("Ptyxis opened a window", False)
        return {}
    time.sleep(1)
    session.type_text("cd one\n")
    time.sleep(5)

    session.call("activateWorkspace", 4)
    session.call("clickDockIcon", PTYXIS)
    second = shown_window(session, PTYXIS, lambda w: w["id"] != first["id"])
    checks.check("a launch on another workspace opened a second window", bool(second), str(session.windows(PTYXIS)))
    if not second:
        return {}
    time.sleep(1)
    session.type_text("cd two\n")
    session.call("moveResizeWindow", second["id"], *second_geometry)
    time.sleep(1)
    session.logout()

    session.login()
    session.call("activateWorkspace", 10)
    session.call("clickDockIcon", PTYXIS)
    shown_window(session, PTYXIS, lambda w: w["workspace"] == 10, 30)
    time.sleep(3)
    after_logout = session.windows(PTYXIS)
    restored = find(after_logout, lambda w: w["workspace"] == 4)
    checks.check("the window opened right before logging out returns to its workspace", bool(restored),
                 str([window_summary(w) for w in after_logout]))
    if restored:
        placed = (restored["x"], restored["y"], restored["width"], restored["height"])
        checks.check("the window opened right before logging out returns to its position and size",
                     placed == second_geometry, f"{placed}, was {second_geometry}")
        text = pwd_and_copy_terminal(session, restored)
        checks.check("the shell of that window starts in the directory changed to right before logging out",
                     f"{home}/two\n" in text, repr(text[-200:]))

    session.call("activateWorkspace", 7)
    session.call("clickDockIcon", PTYXIS)
    third = shown_window(session, PTYXIS, lambda w: w["workspace"] == 7, 30)
    checks.check("a launch on a third workspace opened a window", bool(third), str(session.windows(PTYXIS)))
    if not third:
        session.logout()
        return {"after_logout": after_logout}
    time.sleep(1)
    session.call("moveResizeWindow", third["id"], *third_geometry)
    # Past the 3 seconds after which Ptyxis saves its session and mutter its windows, and the second after which GTK
    # saves a new window, but well before GTK's autosave every 15 seconds would have to save it.
    time.sleep(5)
    for pid in processes_of("ptyxis"):
        os.kill(pid, 15)
    checks.check("Ptyxis ended on SIGTERM", wait_for(lambda: not processes_of("ptyxis"), 15))
    # GNOME Shell lists the windows of the ended process for a moment, and a click on the dock icon would activate one.
    wait_for(lambda: not session.windows(PTYXIS), 15)

    session.call("activateWorkspace", 10)
    session.call("clickDockIcon", PTYXIS)
    shown_window(session, PTYXIS, lambda w: w["workspace"] == 10, 30)
    time.sleep(3)
    after_sigterm = session.windows(PTYXIS)
    returned = find(after_sigterm, lambda w: w["workspace"] == 7)
    checks.check("the window opened 5 seconds before SIGTERM returns to its workspace", bool(returned),
                 str([window_summary(w) for w in after_sigterm]))
    if returned:
        placed = (returned["x"], returned["y"], returned["width"], returned["height"])
        checks.check("the window opened 5 seconds before SIGTERM returns to its position and size",
                     placed == third_geometry, f"{placed}, was {third_geometry}")
    session.logout()
    return {"after_logout": after_logout, "after_sigterm": after_sigterm}


@test
def ptyxis_quit(session, checks, out_dir):
    """Ctrl+Q, which configure-ptyxis.sh binds to the quit action of patches/ptyxis/quit-action.patch, asks first while
    a program runs in a tab of another window, and cancelling changes nothing. Confirmed, Ptyxis quits, the program ends
    with it, and its next start restores both windows to their workspaces, also the one with the program. Quitting a
    Ptyxis started for a single command keeps the session saved before."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")
    session.gsettings("org.gnome.Ptyxis.Shortcuts", "quit", "'<ctrl>q'")
    session.login()
    opened = {}
    for workspace in (1, 2):
        session.call("activateWorkspace", workspace)
        session.call("clickDockIcon", PTYXIS)
        opened[workspace] = shown_window(session, PTYXIS, lambda w, ws=workspace: w["workspace"] == ws)
        time.sleep(1)
    checks.check("a window opened on each of two workspaces", all(opened.values()),
                 str([window_summary(w) for w in session.windows(PTYXIS)]))
    if not all(opened.values()):
        return {}
    session.type_text("sleep 600\n")
    running = wait_for(lambda: processes(r"^sleep 600$"), 10)
    checks.check("a program runs in the window of the second workspace", bool(running))
    # Ptyxis saves its session 3 seconds after a change.
    time.sleep(5)
    session.call("activateWorkspace", 1)
    session.call("activateWindow", opened[1]["id"])
    wait_for(lambda: find(session.windows(PTYXIS), lambda w: w["id"] == opened[1]["id"] and w["focused"]), 10)

    session.press("q", "Control_L")
    time.sleep(3)
    checks.check("Ctrl+Q while a program runs asks, and Ptyxis keeps running with both windows",
                 len(session.windows(PTYXIS)) == 2 and bool(processes_of("ptyxis")),
                 str([window_summary(w) for w in session.windows(PTYXIS)]))
    session.press("Escape")
    time.sleep(2)
    checks.check("cancelling keeps both windows and the program",
                 len(session.windows(PTYXIS)) == 2 and processes(r"^sleep 600$") == running,
                 str([window_summary(w) for w in session.windows(PTYXIS)]))

    session.press("q", "Control_L")
    time.sleep(2)
    # The mnemonic of the dialog's Quit button.
    session.press("q", "Alt_L")
    gone = wait_for(lambda: not session.windows(PTYXIS) and not processes_of("ptyxis"), 15)
    checks.check("confirmed, Ptyxis quits", bool(gone), str([window_summary(w) for w in session.windows(PTYXIS)]))
    checks.check("the program ends with Ptyxis", bool(wait_for(lambda: not processes(r"^sleep 600$"), 10)))

    session.call("activateWorkspace", 3)
    session.call("clickDockIcon", PTYXIS)
    shown_window(session, PTYXIS, lambda w: w["workspace"] == 3, 30)
    after = wait_for(lambda: (lambda ws: ws if len(ws) == 3 else None)(session.windows(PTYXIS)), 15) or session.windows(PTYXIS)
    checks.check("the next start restores both windows to their workspaces, also the one with the program",
                 sorted(w["workspace"] for w in after) == [1, 2, 3], str([window_summary(w) for w in after]))

    # Quitting saves these three windows. A Ptyxis started for a single command, as a desktop file with Terminal=true
    # starts it, has not restored the saved session, and quitting it leaves the session as it is.
    time.sleep(5)
    session.press("q", "Control_L")
    checks.check("Ctrl+Q without a running program quits at once",
                 bool(wait_for(lambda: not session.windows(PTYXIS) and not processes_of("ptyxis"), 15)))
    session.call("activateWorkspace", 4)
    session.call("spawnCommandLine", "ptyxis -x 'sleep 300'")
    command = shown_window(session, PTYXIS, lambda w: w["workspace"] == 4, 30)
    checks.check("a window opens for the command, and nothing is restored",
                 bool(command) and len(session.windows(PTYXIS)) == 1, str([window_summary(w) for w in session.windows(PTYXIS)]))
    time.sleep(2)
    session.press("q", "Control_L")
    time.sleep(2)
    session.press("q", "Alt_L")
    checks.check("Ctrl+Q there asks about the command, and confirmed, Ptyxis quits",
                 bool(wait_for(lambda: not session.windows(PTYXIS) and not processes_of("ptyxis"), 15)))
    session.call("activateWorkspace", 5)
    session.call("clickDockIcon", PTYXIS)
    shown_window(session, PTYXIS, lambda w: w["workspace"] == 5, 30)
    kept = wait_for(lambda: (lambda ws: ws if len(ws) == 4 else None)(session.windows(PTYXIS)), 15) or session.windows(PTYXIS)
    checks.check("the next start still restores the three windows saved before the command",
                 sorted(w["workspace"] for w in kept) == [1, 2, 3, 5], str([window_summary(w) for w in kept]))
    session.logout()
    return {"after": after, "kept": kept}


# For each Ptyxis window, its workspace, whether a workspace thumbnail of the overview shows it, and the size of its actor,
# which the thumbnail clones. WorkspaceThumbnail keeps its workspace in metaWorkspace and its clones in _windows.
OVERVIEW_THUMBNAILS = """(() => {
  const thumbnails = [];
  const collect = actor => {
    if (actor.constructor.name === 'WorkspaceThumbnail')
      thumbnails.push(actor);
    actor.get_children().forEach(collect);
  };
  collect(Main.layoutManager.overviewGroup);
  return global.get_window_actors().filter(actor => actor.meta_window.get_wm_class() === 'org.gnome.Ptyxis').map(actor => {
    const window = actor.meta_window;
    const workspace = window.get_workspace()?.index() ?? null;
    return {
      id: window.get_id(),
      workspace,
      inThumbnail: thumbnails.some(t => t.metaWorkspace.index() === workspace && t._windows.some(c => c.metaWindow === window)),
      width: actor.width,
      height: actor.height,
    };
  });
})()"""


@test
def overview_thumbnails(session, checks, out_dir):
    """The overview's workspace thumbnails show the windows restored to workspaces not visited since logging in, which
    needs patches/mutter/hidden-window-updates.patch. Mutter otherwise keeps the actor of such a window at 0x0 until
    its workspace is activated."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")
    session.login()
    created = []
    for workspace in (1, 4):
        session.call("activateWorkspace", workspace)
        # The dock lists the windows of the active workspace a moment after a switch, and a click before that activates
        # the window of the previous workspace.
        time.sleep(1)
        session.call("clickDockIcon", PTYXIS)
        created.append(shown_window(session, PTYXIS, lambda w, workspace=workspace: w["workspace"] == workspace))
    checks.check("Ptyxis has a window on workspace 2 and one on workspace 5",
                 all(created) and [w["workspace"] for w in created] == [1, 4], str([window_summary(w) for w in created]))
    if not all(created):
        return {}
    # Ptyxis saves its session a few seconds after a change.
    time.sleep(5)
    session.logout()

    session.login()
    session.call("activateWorkspace", 0)
    session.call("clickDockIcon", PTYXIS)
    restored = wait_for(lambda: (lambda ws: ws if {w["workspace"] for w in ws} >= {1, 4} else None)(session.windows(PTYXIS)), 30)
    checks.check("Ptyxis restores its windows to workspaces 2 and 5", restored,
                 str([window_summary(w) for w in session.windows(PTYXIS)]))
    # The restored windows draw their first content right after they are restored.
    time.sleep(3)
    session.eval("Main.overview.show(); true")
    wait_for(lambda: session.eval("Main.overview.visible && !Main.overview.animationInProgress"), 10)
    shown = session.eval(OVERVIEW_THUMBNAILS)
    session.eval("Main.overview.hide(); true")
    for workspace in (1, 4):
        window = find(shown, lambda w, workspace=workspace: w["workspace"] == workspace)
        checks.check(f"the window restored to workspace {workspace + 1}, not visited yet, shows in its thumbnail with its size",
                     window and window["inThumbnail"] and window["width"] > 0 and window["height"] > 0, str(window))
    session.logout()
    return {"overview": shown}


MONITORS = """[...Array(global.display.get_n_monitors()).keys()].map(i => {
  const rect = global.display.get_monitor_geometry(i);
  return [rect.x, rect.y, rect.width, rect.height];
})"""

# GNOME Shell of the test session with a second virtual monitor, right of the first one.
TWO_MONITORS = """[Service]
ExecStart=
ExecStart=/usr/bin/gnome-shell --headless --virtual-monitor 1920x1080 --virtual-monitor 1920x1080 --mode=%i
"""


SHOWN_WINDOWS = """global.get_window_actors().filter(actor => actor.meta_window.get_wm_class() === 'org.gnome.Ptyxis').map(actor => {
  const window = actor.meta_window;
  const buffer = window.get_buffer_rect();
  return {
    id: window.get_id(),
    workspace: window.get_workspace()?.index() ?? null,
    hidden: window.is_hidden(),
    mapped: actor.mapped,
    followsBuffer: actor.x === buffer.x && actor.y === buffer.y && actor.width === buffer.width && actor.height === buffer.height,
  };
})"""


def placement(window):
    return {k: window[k] for k in ("workspace", "monitor", "maximized", "x", "y", "width", "height")} if window else None


@test
def restore_monitors(session, checks, out_dir):
    """With two monitors, Ptyxis windows maximized and tiled on either of them return to their monitors, workspaces,
    states and geometries after logging in again, also on workspaces not visited yet, the overview's workspace
    thumbnails show them, and visiting their workspaces shows them unchanged. The maximized window on the second
    monitor needs restore-target-monitor.patch and
    restore-maximized-client-monitor.patch of patches/mutter/, the thumbnails of maximized and tiled windows need
    hidden-window-updates.patch. The windows are tiled with mutter's keybindings, with tiling-assistant disabled as
    configure-gnome-desktop.sh disables it: tiling-assistant leaves a tiled window floating."""
    dropin = pathlib.Path.home() / ".config/systemd/user/org.gnome.Shell@ubuntu.service.d"
    dropin.mkdir(parents=True, exist_ok=True)
    (dropin / "95-two-monitors.conf").write_text(TWO_MONITORS)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")
    session.gsettings("org.gnome.shell", "disabled-extensions", "['tiling-assistant@ubuntu.com']")
    session.gsettings("org.gnome.mutter.keybindings", "toggle-tiled-left", "['<Super>Left']")
    session.gsettings("org.gnome.mutter.keybindings", "toggle-tiled-right", "['<Super>Right']")
    session.login()
    monitors = session.eval(MONITORS)
    checks.check("GNOME Shell has two monitors side by side", monitors and len(monitors) == 2 and monitors[1][0] == monitors[0][2],
                 str(monitors))
    if not monitors or len(monitors) != 2:
        session.logout()
        return {}
    # workspace, monitor, state
    layout = [(1, 1, "maximized"), (4, 1, "tiled left"), (6, 0, "tiled right")]
    arranged = []
    for workspace, monitor, state in layout:
        session.call("activateWorkspace", workspace)
        # The dock lists the windows of the active workspace a moment after a switch, and a click before that activates
        # the window of the previous workspace.
        time.sleep(1)
        session.call("clickDockIcon", PTYXIS)
        window = shown_window(session, PTYXIS, lambda w, workspace=workspace: w["workspace"] == workspace)
        if not window:
            break
        session.call("moveResizeWindow", window["id"], monitors[monitor][0] + 100, monitors[monitor][1] + 100, 800, 600)
        time.sleep(0.5)
        if state == "maximized":
            session.call("maximizeWindow", window["id"])
        else:
            session.press("Left" if state == "tiled left" else "Right", "Super_L")
        time.sleep(1)
        arranged.append(find(session.windows(PTYXIS), lambda w, id=window["id"]: w["id"] == id))
    expected = [(workspace, monitor, state == "maximized") for workspace, monitor, state in layout]
    checks.check("Ptyxis has a window maximized on the second monitor on workspace 2, one tiled left on the second "
                 "monitor on workspace 5 and one tiled right on the first monitor on workspace 7",
                 len(arranged) == 3 and all(arranged) and
                 [(w["workspace"], w["monitor"], w["maximized"]) for w in arranged] == expected and
                 all(w["width"] < monitors[w["monitor"]][2] for w in arranged[1:]),
                 str([placement(w) for w in arranged]))
    if len(arranged) != 3 or not all(arranged):
        session.logout()
        return {}
    # Ptyxis saves its session a few seconds after a change.
    time.sleep(5)
    session.logout()

    session.login()
    session.call("activateWorkspace", 0)
    session.call("clickDockIcon", PTYXIS)
    wait_for(lambda: (lambda ws: ws if {w["workspace"] for w in ws} >= {1, 4, 6} else None)(session.windows(PTYXIS)), 30)
    # The restored windows draw their first content right after they are restored.
    time.sleep(3)
    restored = []
    for before, (workspace, monitor, state) in zip(arranged, layout):
        after = find(session.windows(PTYXIS), lambda w, workspace=workspace: w["workspace"] == workspace)
        restored.append(after)
        checks.check(f"the window {state} on monitor {monitor + 1} returns to workspace {workspace + 1}, not visited yet, "
                     "on its monitor with its state and geometry", placement(after) == placement(before),
                     f"before {placement(before)}, after {placement(after)}")
    session.eval("Main.overview.show(); true")
    wait_for(lambda: session.eval("Main.overview.visible && !Main.overview.animationInProgress"), 10)
    shown = session.eval(OVERVIEW_THUMBNAILS)
    session.eval("Main.overview.hide(); true")
    for workspace, monitor, state in layout:
        window = find(shown, lambda w, workspace=workspace: w["workspace"] == workspace)
        checks.check(f"the window {state} on workspace {workspace + 1}, not visited yet, shows in its thumbnail with its size",
                     window and window["inThumbnail"] and window["width"] > 0 and window["height"] > 0, str(window))
    # The first time a restored window is shown is when its workspace is visited, after it was hidden with its actor
    # following its geometry and content.
    visited = []
    for before, (workspace, monitor, state) in zip(arranged, layout):
        session.call("activateWorkspace", workspace)
        actor = wait_for(lambda workspace=workspace: find(session.eval(SHOWN_WINDOWS),
                                                          lambda w: w["workspace"] == workspace and not w["hidden"] and w["mapped"]), 10)
        # The map animation of the window ends a moment after the switch.
        time.sleep(1)
        actor = find(session.eval(SHOWN_WINDOWS), lambda w, workspace=workspace: w["workspace"] == workspace)
        after = find(session.windows(PTYXIS), lambda w, workspace=workspace: w["workspace"] == workspace)
        visited.append({"actor": actor, "window": after})
        checks.check(f"visiting workspace {workspace + 1} shows the window {state} there unchanged, with its actor following it",
                     actor and not actor["hidden"] and actor["mapped"] and actor["followsBuffer"] and
                     placement(after) == placement(before), f"before {placement(before)}, after {placement(after)}, actor {actor}")
    session.logout()
    return {"monitors": monitors, "arranged": arranged, "restored": restored, "overview": shown, "visited": visited}


# The files on the desktop, with the positions of their icons in stage coordinates: two on the first monitor, one
# below the other, and two on the second monitor, right of the first ones. Desktop Icons NG places each icon in the
# closest cell of its grid, so the first icon of each monitor is in its first row, which on the second monitor, without
# the top bar, is higher.
# GNOME Shell of the test session allocating from one arena, so that every thread reuses the memory another one freed.
# The threads which write the session file otherwise each keep the memory they freed for themselves.
ONE_ARENA = """[Service]
Environment=MALLOC_ARENA_MAX=1
"""


def write_stored_sessions(path, sessions, windows):
    """Writes a session file as mutter does, in the GVDB format, with the given number of stored sessions of the given
    number of windows each. The sessions share one table in the file, which mutter reads for each of them."""
    data = bytearray(24)

    def add(content, alignment):
        data.extend(bytes(-len(data) % alignment))
        data.extend(content)
        return len(data) - len(content), len(data)

    def value(kind, content):
        return b"v", *add(GLib.Variant("v", GLib.Variant(kind, content)).get_data_as_bytes().get_data(), 8)

    def table(items):
        """Adds a hash table without a bloom filter and with one bucket."""
        rows = []
        for name, (kind, start, end) in items.items():
            key = name.encode()
            hashed = functools.reduce(lambda h, byte: (h * 33 + byte) & 0xffffffff, key, 5381)
            rows.append(struct.pack("<IIIHcxII", hashed, 0xffffffff, add(key, 1)[0], len(key), kind, start, end))
        return b"H", *add(struct.pack("<III", 0, 1, 0) + b"".join(rows), 4)

    window = table({"state": value("u", 1), "floating-rect": value("(iiii)", (100, 100, 800, 600)),
                    "is-minimized": value("b", False), "workspace": value("i", 0)})
    session = table({"version": value("i", 1), "last-used": value("x", time.time_ns() // 1000),
                     "toplevels": table({f"window-{i}": window for i in range(windows)})})
    _kind, start, end = table({f"stored-session-{i}": session for i in range(sessions)})
    data[:24] = struct.pack("<8sIIII", b"GVariant", 0, 0, start, end)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def count_stored_sessions(path):
    """Returns the number of sessions stored in a session file."""
    data = path.read_bytes()
    start, end = struct.unpack_from("<II", data, 16)
    bloom_words, buckets = struct.unpack_from("<II", data, start)
    return (end - start - 8 - 4 * (bloom_words & 0x7ffffff) - 4 * buckets) // 24


@test
def session_file_memory(session, checks, out_dir):
    """Writing the session file, in which mutter stores the places of windows, leaves no memory behind, which needs
    patches/mutter/session-save-table-leak.patch. Each write copies the stored sessions which no application has used,
    here many of them. A Text Editor window is moved again and again, and mutter writes the file 3 seconds after each
    move."""
    dropin = pathlib.Path.home() / ".config/systemd/user/org.gnome.Shell@ubuntu.service.d"
    dropin.mkdir(parents=True, exist_ok=True)
    (dropin / "95-one-arena.conf").write_text(ONE_ARENA)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    session_file = pathlib.Path.home() / ".local/share/gnome-shell/session.gvdb"
    stored = 2000
    write_stored_sessions(session_file, stored, 4)
    session.login()
    pid = session.eval("new imports.gi.Gio.Credentials().get_unix_pid()")
    environment = pathlib.Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    checks.check("GNOME Shell allocates from one arena", b"MALLOC_ARENA_MAX=1" in environment, str(pid))
    session.call("spawnCommandLine", "gnome-text-editor")
    window = shown_window(session, TEXT_EDITOR, lambda w: True)
    checks.check("Text Editor opened a window", bool(window), str(window_summary(window)))
    if not window:
        return {}

    def memory():
        """Returns the memory of GNOME Shell without its mapped files, in MB."""
        session.eval("(() => { imports.system.gc(); return true; })()")
        status = pathlib.Path(f"/proc/{pid}/status").read_text()
        return int(re.search(r"^RssAnon:\s+(\d+) kB", status, re.MULTILINE)[1]) / 1024

    # The first writes make room for the copy, which the next ones reuse.
    warm_up, measured = 2, 6
    used = []
    for i in range(warm_up + measured):
        written = session_file.stat().st_mtime_ns
        session.call("moveResizeWindow", window["id"], 100 + 20 * i, 100, 800, 600)
        if not wait_for(lambda written=written: session_file.stat().st_mtime_ns != written, 10):
            break
        time.sleep(0.5)
        used.append(round(memory(), 1))
    kept = count_stored_sessions(session_file)
    checks.check(f"mutter wrote the session file after each of {warm_up + measured} moves, with the stored sessions and "
                 "the one of Text Editor", len(used) == warm_up + measured and kept == stored + 1, str([len(used), kept]))
    growth = (used[-1] - used[warm_up - 1]) / measured if len(used) == warm_up + measured else None
    checks.check("a write leaves less than 3 MB in GNOME Shell", growth is not None and growth < 3, str([growth, used]))
    session.logout()
    return {"memory": used}


DESKTOP_ICONS = {"left-1": (80, 40), "left-2": (80, 600), "right-1": (1930, 10), "right-2": (1930, 600)}


def desktop_windows(session):
    """Returns the desktop windows of Desktop Icons NG by the index of their monitor."""
    return {w["monitor"]: w for w in session.call("desktopWindows")}


def screenshot_area(session, path, x, y, width, height):
    """Saves a screenshot of an area of the screen, in stage coordinates, as a PNG file, and returns its pixels, or
    None when GNOME Shell did not save it within 10 seconds. The files themselves differ in the time they were made."""
    path.unlink(missing_ok=True)
    session.call("screenshotArea", x, y, width, height, str(path))
    if not wait_for(path.exists, 10):
        return None
    return GdkPixbuf.Pixbuf.new_from_file(str(path)).get_pixels()


def set_up_desktop_icons(session, checks):
    """Logs in with two monitors and the files of DESKTOP_ICONS on the desktop, their icons at their positions, and
    returns the geometries of the monitors and the desktop windows of Desktop Icons NG by the index of their monitor, or
    None and None, logged out, when the session does not have them."""
    home = pathlib.Path.home()
    dropin = home / ".config/systemd/user/org.gnome.Shell@ubuntu.service.d"
    dropin.mkdir(parents=True, exist_ok=True)
    (dropin / "95-two-monitors.conf").write_text(TWO_MONITORS)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    session.gsettings("org.gnome.shell.extensions.ding", "show-trash", "false")
    session.gsettings("org.gnome.shell.extensions.ding", "show-home", "false")
    desktop = home / "Desktop"
    desktop.mkdir(exist_ok=True)
    for name in DESKTOP_ICONS:
        (desktop / f"{name}.txt").write_text(f"{name}\n")
    session.login()
    monitors = session.eval(MONITORS)
    checks.check("GNOME Shell has two monitors side by side", monitors and len(monitors) == 2 and monitors[1][0] == monitors[0][2],
                 str(monitors))
    if not monitors or len(monitors) != 2:
        session.logout()
        return None, None

    # Desktop Icons NG reads the positions of the icons when it starts its process, which it starts again when the
    # process ends.
    for name, (x, y) in DESKTOP_ICONS.items():
        subprocess.run(["gio", "set", str(desktop / f"{name}.txt"), "metadata::nautilus-icon-position", f"{x},{y}"], check=True)
    old = {w["id"] for w in session.call("desktopWindows")}
    subprocess.run(["pkill", "-f", "ding@rastersoft.com/app/ding.js"], check=False)
    desktops = wait_for(lambda: (lambda d: d if sorted(d) == [0, 1] and not old & {w["id"] for w in d.values()} else None)(
        desktop_windows(session)), 30)
    checks.check("Desktop Icons NG has a desktop window on each monitor", desktops is not None, str(session.call("desktopWindows")))
    if not desktops:
        session.logout()
        return None, None
    # The window shows its icons a moment after it appears.
    time.sleep(3)
    return monitors, desktops


@test
def desktop_keyboard_monitors(session, checks, out_dir):
    """With two monitors, selecting an icon of the other monitor with a key moves the keyboard focus to the desktop
    window of that monitor, which Desktop Icons NG has for each monitor, and the icon shows that it is selected. While
    another window has the focus, the icon is drawn as the other selected icons are, without the thick border of the
    icon which the keys act on. Home selects the topmost icon of the leftmost column,
    although the first row of the second monitor, which has no top bar, is higher, and End the bottommost icon of the
    rightmost column. The focus needs ding-keyboard-on-several-monitors.patch, and Home needs
    ding-home-end-first-last-icon.patch of patches/gnome-shell-ubuntu-extensions/."""
    monitors, desktops = set_up_desktop_icons(session, checks)
    if not desktops:
        return {}

    def focused_desktop():
        return next((monitor for monitor, w in desktop_windows(session).items() if w["focused"]), None)

    def focus_desktop(monitor):
        session.call("activateDesktopWindow", desktops[monitor]["id"])
        return wait_for(lambda: focused_desktop() == monitor, 10)

    def press(*keys):
        for key in keys:
            session.press(key)
            time.sleep(0.7)

    # Only the icons of the second monitor change how it looks: it has neither the top bar nor the dock.
    def second_monitor(name):
        return screenshot_area(session, out_dir / f"second-monitor-{name}.png", *monitors[1])

    unselected = second_monitor("unselected")
    focus_desktop(0)
    press("Escape", "Home", "Right")
    moved = wait_for(lambda: focused_desktop() == 1, 5)
    time.sleep(0.5)
    selected = second_monitor("selected")
    checks.check("Home and then Right on the desktop of the first monitor move the focus to the desktop of the second monitor",
                 moved, str(session.call("desktopWindows")))
    checks.check("the icon selected on the second monitor shows that it is selected", selected is not None and selected != unselected,
                 "second-monitor-selected.png")

    # Another window has the focus, on the first monitor.
    session.call("activateApp", TEXT_EDITOR)
    editor = shown_window(session, TEXT_EDITOR, lambda w: True)
    if editor:
        session.call("moveResizeWindow", editor["id"], monitors[0][0] + 200, monitors[0][1] + 200, 800, 600)
    time.sleep(1)
    other_window = second_monitor("other-window")
    checks.check("while another window has the focus, the icon is drawn as selected, without the thick border",
                 editor is not None and other_window is not None and other_window not in (unselected, selected),
                 f"second-monitor-other-window.png, {window_summary(editor)}")
    focus_desktop(1)
    time.sleep(0.5)
    shown = second_monitor("focused-again")
    checks.check("focusing the desktop of the second monitor again shows the selection again", shown is not None and shown != unselected,
                 "second-monitor-focused-again.png")

    press("End", "Left")
    back = wait_for(lambda: focused_desktop() == 0, 5)
    time.sleep(0.5)
    checks.check("End and then Left on the desktop of the second monitor move the focus back to the desktop of the first monitor",
                 back and second_monitor("moved-back") == unselected,
                 f"second-monitor-moved-back.png, {session.call('desktopWindows')}")

    # Ctrl+Space selects the icon, and Return opens its file. End selects an icon of the second monitor, so the focus
    # moves there.
    opened = {}
    for key, name, monitor in (("Home", "left-1", 0), ("End", "right-2", 1)):
        focus_desktop(0)
        press("Escape", key)
        checks.check(f"after {key} on the desktop of the first monitor, the desktop of monitor {monitor + 1} has the focus",
                     wait_for(lambda monitor=monitor: focused_desktop() == monitor, 5), str(session.call("desktopWindows")))
        session.press("space", "Control_L")
        time.sleep(0.7)
        session.press("Return")
        window = shown_window(session, TEXT_EDITOR, lambda w, name=name: f"{name}.txt" in (w["title"] or ""), 20)
        opened[key] = window and window["title"]
        checks.check(f"{key} selects {name}", window is not None and f"{name}.txt" in (window["title"] or ""),
                     str([w["title"] for w in session.windows(TEXT_EDITOR)]))
    session.logout()
    return {"monitors": monitors, "desktops": desktops, "opened": opened}


@test
def desktop_click_and_arrows(session, checks, out_dir):
    """With two monitors, a click on an icon moves the keyboard selection of Desktop Icons NG to it, which
    ding-keyboard-and-mouse-select-alike.patch of patches/gnome-shell-ubuntu-extensions/ needs: Return then opens the
    clicked file, and not nothing, as when the icon which the keys selected before on the other monitor counts as
    selected too. The arrow keys on the desktop of a monitor start on its first icon when the keyboard selection is on
    the other monitor, as after choosing that desktop in the switcher of Ctrl+Alt+Tab, which
    ding-keyboard-on-several-monitors.patch needs, and the desktop keeps the keyboard focus."""
    # The virtual pointer's way to an icon in the corner of the second monitor would otherwise set off the hot corner,
    # and the overview would receive the click.
    session.gsettings("org.gnome.desktop.interface", "enable-hot-corners", "false")
    monitors, desktops = set_up_desktop_icons(session, checks)
    if not desktops:
        return {}

    def focused_desktop():
        return next((monitor for monitor, w in desktop_windows(session).items() if w["focused"]), None)

    def focus_desktop(monitor):
        session.call("activateDesktopWindow", desktops[monitor]["id"])
        return wait_for(lambda: focused_desktop() == monitor, 10)

    def press(*keys):
        for key in keys:
            session.press(key)
            time.sleep(0.7)

    def opened(name):
        window = shown_window(session, TEXT_EDITOR, lambda w: f"{name}.txt" in (w["title"] or ""), 15)
        return window is not None and f"{name}.txt" in (window["title"] or "")

    def editors():
        return [w["title"] for w in session.windows(TEXT_EDITOR)]

    # The keys select left-1 on the first monitor, and a click selects right-1 on the second one. Desktop Icons NG
    # places an icon with its top left corner near its position.
    focus_desktop(0)
    press("Escape", "Home")
    x, y = DESKTOP_ICONS["right-1"]
    session.call("clickAt", x + 40, y + 40)
    clicked = wait_for(lambda: focused_desktop() == 1, 5)
    time.sleep(0.7)
    press("Return")
    checks.check("Return after a click on right-1 opens right-1, which the click selected, while the keys had selected "
                 "left-1 before", clicked and opened("right-1"), f"{desktop_windows(session)}, {editors()}")

    # The keys select left-1 on the first monitor again, and the switcher's entry of the second monitor's desktop gives
    # it the keyboard focus. Down then selects right-1, its first icon, and Down again right-2.
    focus_desktop(0)
    press("Escape", "Home")
    focus_desktop(1)
    press("Down")
    stayed = focused_desktop() == 1
    press("Down")
    session.press("space", "Control_L")
    time.sleep(0.7)
    press("Return")
    checks.check("on the desktop of the second monitor, Down twice selects right-2, below its first icon, while the keys "
                 "had selected left-1 on the first monitor, and the desktop keeps the keyboard focus",
                 stayed and opened("right-2"), f"{desktop_windows(session)}, {editors()}")
    session.logout()
    return {"monitors": monitors, "desktops": desktops}


@test
def desktop_selection(session, checks, out_dir):
    """With two monitors, Desktop Icons NG selects icons with the keyboard and the mouse alike: the icon which the keys
    act on has the thick border, a plain arrow key or click leaves only that icon selected, and Shift or Ctrl keeps the
    icons selected before, with the thin border, which ding-keyboard-and-mouse-select-alike.patch of
    patches/gnome-shell-ubuntu-extensions/ needs. The actions on the selection act on every selected icon, so Return
    opens a file only when a single icon is selected. The thick border stays shown on the second monitor while the
    desktop of the first monitor has the keyboard focus, which ding-keyboard-on-several-monitors.patch needs."""
    session.gsettings("org.gnome.desktop.interface", "enable-hot-corners", "false")
    monitors, desktops = set_up_desktop_icons(session, checks)
    if not desktops:
        return {}

    def focused_desktop():
        return next((monitor for monitor, w in desktop_windows(session).items() if w["focused"]), None)

    def focus_desktop(monitor):
        session.call("activateDesktopWindow", desktops[monitor]["id"])
        return wait_for(lambda: focused_desktop() == monitor, 10)

    def press(key, *modifiers):
        session.press(key, *modifiers)
        time.sleep(0.7)

    def click(name):
        x, y = DESKTOP_ICONS[name]
        session.call("clickAt", x + 40, y + 40)
        time.sleep(1)

    def opens(name):
        """Presses Return, and returns whether it opened the file of name, and only then closes its window."""
        before = {w["id"] for w in session.windows(TEXT_EDITOR)}
        press("Return")
        window = wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["id"] not in before), 10)
        if window:
            close_window(session, TEXT_EDITOR, window)
            time.sleep(1)
        return bool(window) and f"{name}.txt" in (window["title"] or ""), window and window["title"]

    def second_monitor(name):
        return screenshot_area(session, out_dir / f"second-monitor-{name}.png", *monitors[1])

    unselected = second_monitor("unselected")

    # A click on right-1, then Down on the desktop of the first monitor, which selects left-1 there.
    click("right-1")
    focus_desktop(0)
    press("Down")
    result, title = opens("left-1")
    checks.check("after a click on right-1, Down on the desktop of the first monitor leaves only left-1 selected",
                 result, str(title))

    # A click on left-1, then Down, which moves to left-2.
    click("left-1")
    press("Down")
    result, title = opens("left-2")
    checks.check("after a click on left-1, Down leaves only left-2 selected", result, str(title))

    # Shift with Up selects left-1 too, and a plain Right moves to right-1 on the second monitor, the closest icon.
    focus_desktop(0)
    press("Up", "Shift_L")
    press("Right")
    result, title = opens("right-1")
    checks.check("after Shift with Up selected left-1 and left-2, Right leaves only right-1 selected", result, str(title))

    # Shift with Down from right-1 selects right-2 too, so Return opens nothing, as two icons are selected.
    focus_desktop(1)
    press("Down", "Shift_L")
    result, title = opens("right-2")
    checks.check("Shift with Down from right-1 keeps right-1 selected with right-2", not title, str(title))

    # The keys select right-2 again, the icon which had the keyboard selection last, and the desktop of the first
    # monitor receives the keyboard focus. GTK can draw the keyboard focus only in the window which has it, so the
    # screenshots need not be the same.
    press("Escape")
    press("Up")
    selected = second_monitor("selected")
    focus_desktop(0)
    time.sleep(0.5)
    shown = second_monitor("other-desktop")
    checks.check("the icon with the keyboard selection on the second monitor shows it while the desktop of the first "
                 "monitor has the keyboard focus", selected is not None and selected != unselected and
                 shown is not None and shown != unselected, "second-monitor-selected.png, second-monitor-other-desktop.png")
    session.logout()
    return {"monitors": monitors, "desktops": desktops}



@test
def desktop_preview_and_focus(session, checks, out_dir):
    """Space on the desktop previews the icon with the keyboard selection, the one selected last, also when Shift with
    an arrow key selected another icon with it, which ding-keyboard-and-mouse-select-alike.patch of
    patches/gnome-shell-ubuntu-extensions/ needs. apps/fake_previewer.py stands in for Sushi and records the files which
    Desktop Icons NG asks it to preview. A window which received the keyboard focus from the desktop, here the window of
    the file which Return on an icon opens, gives it back to the desktop when it closes, although another window is open
    on the workspace, which ding-return-focus-to-desktop.patch needs. A window which received the keyboard focus from
    another window gives it back to that window."""
    monitors, desktops = set_up_desktop_icons(session, checks)
    if not desktops:
        return {}

    def focused_desktop():
        return next((monitor for monitor, w in desktop_windows(session).items() if w["focused"]), None)

    def focus_desktop(monitor):
        session.call("activateDesktopWindow", desktops[monitor]["id"])
        return wait_for(lambda: focused_desktop() == monitor, 10)

    def press(key, *modifiers):
        session.press(key, *modifiers)
        time.sleep(0.7)

    previews = out_dir / "previews.txt"

    def previewed():
        return previews.read_text().splitlines() if previews.exists() else []

    def preview():
        """Presses Space and returns the URI of the file which Desktop Icons NG then asks to preview, or None."""
        before = len(previewed())
        press("space")
        return wait_for(lambda: (lambda uris: uris[before] if len(uris) > before else None)(previewed()), 5)

    def close(window):
        return close_window(session, TEXT_EDITOR, window)

    since = time.time()
    subprocess.run(["systemd-run", "--user", "--quiet", "--collect", "--", "python3", "-I",
                    str(REPO_DIR / "tests/session/apps/fake_previewer.py"), str(previews)], check=True)
    available = wait_for(lambda: any("Nautilus-Sushi" in line and "is now available" in line
                                     for line in session.journal(since)), 20)
    checks.check("Desktop Icons NG finds the stand-in for Sushi", available, "")

    # Down selects left-1, the first icon of the first monitor, and Shift with Down selects left-2 too, which then has
    # the keyboard selection. Escape unselects both, and Down selects left-2 again, the icon which had the keyboard
    # selection last, and Shift with Up left-1 too. The selected icons are the same both times, so the first of them in
    # Desktop Icons NG's list of icons is the same both times too.
    focus_desktop(0)
    press("Escape")
    press("Down")
    press("Down", "Shift_L")
    down = preview()
    checks.check("after Shift with Down from left-1, Space previews left-2, which has the keyboard selection",
                 bool(down) and down.endswith("/left-2.txt"), str(down))
    press("Escape")
    press("Down")
    press("Up", "Shift_L")
    up = preview()
    checks.check("after Shift with Up from left-2, Space previews left-1, which has the keyboard selection",
                 bool(up) and up.endswith("/left-1.txt"), str(up))

    # Text Editor has a window on the workspace, which the desktop of the first monitor then receives the keyboard focus
    # from. Return opens left-1, which has the keyboard selection, in a window of its own.
    session.call("activateApp", TEXT_EDITOR)
    other = shown_window(session, TEXT_EDITOR, lambda w: True)
    checks.check("Text Editor opened a window", other is not None, str(window_summary(other)))
    if not other:
        session.logout()
        return {}
    focus_desktop(0)
    press("Escape")
    press("Down")
    press("Return")
    opened = shown_window(session, TEXT_EDITOR, lambda w: "left-1.txt" in (w["title"] or ""))
    checks.check("Return on the desktop opens left-1 in a window with the keyboard focus", opened is not None,
                 str([window_summary(w) for w in session.windows(TEXT_EDITOR)]))
    if opened:
        close(opened)
        checks.check("when the window of left-1 closes, the desktop of the first monitor, which had the keyboard focus "
                     "before it, receives it again, and not the other window of Text Editor",
                     wait_for(lambda: focused_desktop() == 0, 10),
                     str([session.call("desktopWindows"), [window_summary(w) for w in session.windows(TEXT_EDITOR)]]))

    # A file which a program opens while the other window of Text Editor has the keyboard focus opens in a window which
    # receives the keyboard focus from that window, and gives it back to it when it closes.
    session.call("activateApp", TEXT_EDITOR)
    refocused = shown_window(session, TEXT_EDITOR, lambda w: w["id"] == other["id"])
    checks.check("the other window of Text Editor has the keyboard focus again", refocused is not None,
                 str([(w["id"], window_summary(w)) for w in session.windows(TEXT_EDITOR)]))
    note = pathlib.Path.home() / "note.txt"
    note.write_text("note\n")
    session.run_in_session("gio", "open", str(note))
    opened = shown_window(session, TEXT_EDITOR, lambda w: "note.txt" in (w["title"] or ""))
    checks.check("a file opened by another program opens in a window of Text Editor with the keyboard focus",
                 opened is not None, str([(w["id"], window_summary(w)) for w in session.windows(TEXT_EDITOR)]))
    if opened:
        close(opened)
        checks.check("when that window closes, the other window of Text Editor, which had the keyboard focus before it, "
                     "receives it again, and not the desktop",
                     wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["id"] == other["id"] and w["focused"]), 10),
                     str([session.call("desktopWindows"), [(w["id"], window_summary(w)) for w in session.windows(TEXT_EDITOR)]]))
    session.logout()
    return {"previews": previewed()}


FIREFOX = "firefox.desktop"
WEB_PORT = 8000


def write_pages(directory, names):
    """Writes a page for each name, whose title is the name, which Firefox shows in its window's title."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / f"{name}.html").write_text(f"<!DOCTYPE html><title>{name}</title><p>{name}</p>\n")


def serve(directory):
    """Serves the files in directory over HTTP on localhost, as the links which a terminal opens point to a web server."""
    return subprocess.Popen([sys.executable, "-I", "-m", "http.server", "--bind", "127.0.0.1", "--directory", str(directory),
                             str(WEB_PORT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def firefox_session_saved():
    """Whether a Firefox profile of the user has the session file Firefox writes only when it quits cleanly, and
    moves away when it starts."""
    home = pathlib.Path.home()
    return any(home.glob(".config/mozilla/firefox/*/sessionstore.jsonlz4")) or \
        any(home.glob(".mozilla/firefox/*/sessionstore.jsonlz4"))


def ended_before_shell(session, since, pid):
    """Returns whether the scope of the application launched as process pid ended before GNOME Shell began to shut
    down, according to the journal since a time in seconds since the epoch, and the two lines which tell."""
    lines = session.journal(since)
    ended = next((line for line in lines if f"-{pid}.scope" in line and
                  any(word in line for word in ("Deactivated", "Consumed", "Stopped "))), None)
    shell = next((line for line in lines if "Shutting down GNOME Shell" in line), None)
    return ended is not None and shell is not None and lines.index(ended) < lines.index(shell), [ended, shell]


def titled(name):
    return lambda w: (w["title"] or "").startswith(name)


@test
def firefox(session, checks, out_dir):
    """Firefox returns its windows to their workspaces, positions and sizes after logging out and in again, each with
    its page, without activating them, while every launch from the dock and every link opened from a terminal opens a
    new window on the current workspace and focuses it."""
    home = pathlib.Path.home()
    pages = home / "pages"
    write_pages(pages, ["page-one", "page-two", "page-three", "page-four"])
    server = serve(pages)
    # Links open in Firefox, as in the user's session, where Firefox is the default browser.
    (home / ".config").mkdir(exist_ok=True)
    (home / ".config/mimeapps.list").write_text(
        "[Default Applications]\nx-scheme-handler/http=firefox.desktop\nx-scheme-handler/https=firefox.desktop\ntext/html=firefox.desktop\n")
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{FIREFOX}']")
    url = f"localhost:{WEB_PORT}"

    def load(page):
        session.press("l", "Control_L")
        time.sleep(0.5)
        session.type_text(f"{url}/{page}.html\n")

    try:
        session.login()
        session.call("activateWorkspace", 1)
        session.call("clickDockIcon", FIREFOX)
        first = shown_window(session, FIREFOX, lambda w: True, 60)
        checks.check("started from the dock on the current workspace, focused",
                     first and first["workspace"] == 1 and first["focused"], str(window_summary(first)))
        if not first:
            return {}
        time.sleep(2)
        load("page-one")
        first = wait_for(lambda: find(session.windows(FIREFOX), titled("page-one")), 30)
        checks.check("the first window shows its page", first, str([window_summary(w) for w in session.windows(FIREFOX)]))

        # A link opened from a terminal on workspace 5 opens in a new window there.
        session.call("activateWorkspace", 4)
        session.run_in_session("xdg-open", f"http://{url}/page-two.html")
        second = shown_window(session, FIREFOX, titled("page-two"), 30)
        checks.check("a link opened from a terminal opens in a new window on the current workspace, focused",
                     second and second["workspace"] == 4 and second["focused"], str(window_summary(second)))
        geometry = (100, 120, 1000, 600)
        if second:
            session.call("moveResizeWindow", second["id"], *geometry)

        # Clicked in the dock on workspace 8, where it has no window, it opens a new window there.
        session.call("activateWorkspace", 7)
        known = {w["id"] for w in session.windows(FIREFOX)}
        session.call("clickDockIcon", FIREFOX)
        third = shown_window(session, FIREFOX, lambda w: w["id"] not in known, 30)
        checks.check("clicked in the dock on a workspace without its window, it opens a new one there, focused",
                     third and third["workspace"] == 7 and third["focused"], str(window_summary(third)))
        if third:
            time.sleep(2)
            load("page-three")
            wait_for(lambda: find(session.windows(FIREFOX), titled("page-three")), 30)

        # Firefox saves its session every second.
        time.sleep(4)
        before = session.windows(FIREFOX)
        logout_started = time.time()
        dialogs = session.logout()
        checks.check("logging out asks nothing", not dialogs, str(dialogs))
        # Without a clean quit, the next start is a recovery from a crash, which restores the windows as they were.
        checks.check("logging out ends Firefox cleanly, with its session saved", firefox_session_saved())
        # Firefox quits when the session ends, and GNOME Shell and the processes of Firefox have to be there until it
        # has quit.
        ended, lines = ended_before_shell(session, logout_started, before[0]["pid"])
        checks.check("logging out lets Firefox quit before GNOME Shell shuts down", ended, str(lines))

        session.login()
        session.call("activateWorkspace", 10)
        session.call("clickDockIcon", FIREFOX)
        new = shown_window(session, FIREFOX, lambda w: w["workspace"] == 10, 60)
        wait_for(lambda: len(session.windows(FIREFOX)) >= 4, 30)
        time.sleep(3)
        after = session.windows(FIREFOX)
        for name, workspace in (("page-one", 1), ("page-two", 4), ("page-three", 7)):
            window = find(after, titled(name))
            checks.check(f"the window with {name} returns to its workspace, not focused",
                         window and window["workspace"] == workspace and not window["focused"], str(window_summary(window)))
        restored_second = find(after, titled("page-two"))
        if restored_second:
            placed = (restored_second["x"], restored_second["y"], restored_second["width"], restored_second["height"])
            checks.check("the window with page-two returns to its position and size", placed == geometry, f"{placed}, was {geometry}")
        checks.check("the launch after logging in opens a new window on the current workspace, focused",
                     new and new["focused"], str(window_summary(new)))
        checks.check("restoring switched no workspace", session.call("workspaces")["active"] == 10, str(session.call("workspaces")))
        # Restoring a session can ask mutter to activate a window without an event of the user behind the request,
        # which makes mutter mark the window as demanding attention.
        attention = [window_summary(w) for w in session.windows(FIREFOX) if w["demandsAttention"]]
        checks.check("no restored window demands attention", not attention, str(attention))

        # A link opened from a terminal while it runs opens in a new window on the current workspace too.
        session.call("activateWorkspace", 11)
        session.run_in_session("xdg-open", f"http://{url}/page-four.html")
        fourth = shown_window(session, FIREFOX, titled("page-four"), 30)
        checks.check("a link opened from a terminal after restoring opens in a new window on the current workspace, focused",
                     fourth and fourth["workspace"] == 11 and fourth["focused"], str(window_summary(fourth)))
        # The session monitor of Firefox ends with the portal's process, so Firefox creates a new one when the portal
        # starts again.
        subprocess.run(["systemctl", "--user", "restart", "xdg-desktop-portal.service"], check=True)
        monitor = wait_for(lambda: "firefox_session_monitor" in subprocess.run(
            ["busctl", "--user", "tree", "--list", "org.freedesktop.portal.Desktop"], capture_output=True, text=True).stdout, 30)
        checks.check("after a restart of the portal, Firefox monitors the session again", monitor)
        pid = session.windows(FIREFOX)[0]["pid"]
        logout_started = time.time()
        session.logout()
        checks.check("logging out again ends Firefox cleanly, with its session saved", firefox_session_saved())
        ended, lines = ended_before_shell(session, logout_started, pid)
        checks.check("logging out again lets Firefox quit before GNOME Shell shuts down", ended, str(lines))
        # xdg-desktop-portal-gtk logs each inhibit session still open when it stops waiting for them at the end of the
        # session, such as one which the portal created before it restarted.
        still_open = [line for line in session.journal(logout_started) if "still open" in line]
        checks.check("logging out again waits for no inhibit session from before the portal restarted", not still_open,
                     str(still_open))
        return {"before": before, "after": after, "dialogs": dialogs}
    finally:
        server.terminate()


# The page of the selected tab of each browser window.
FIREFOX_WINDOW_PAGES = """
const pages = [];
for (const win of Services.wm.getEnumerator("navigator:browser")) {
  pages.push(win.gBrowser.selectedBrowser.currentURI.spec);
}
return pages;
"""


@test
def firefox_launch_window(session, checks, out_dir):
    """A start of Firefox which restores the previous session opens a new window for the launch, with
    session-restore-launch-window.patch of patches/firefox/, and that window shows the start page, which Firefox leaves
    to session restore, and not an empty page. Quit in Firefox's File menu then saves both windows, and the next start
    restores them. A window with the empty page has no history, so Firefox did not save it."""
    process = r"^/usr/lib/firefox/firefox( |$)"
    command = "env MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1 firefox --marionette"
    install_global_menu(session)
    session.login()

    def gone():
        return wait_for(lambda: not session.windows(FIREFOX) and not processes(process), 30)

    session.call("spawnCommandLine", command)
    shown_window(session, FIREFOX, lambda w: True, 60)
    time.sleep(5)
    click_path(session, ["File", "Quit"])
    checks.check("File, Quit quits Firefox", bool(gone()))

    session.call("spawnCommandLine", command)
    before = wait_for(lambda: (lambda ws: ws if len(ws) >= 2 else None)(session.windows(FIREFOX)), 60) or []
    checks.check("the next start restores the window and opens a new one for the launch", len(before) == 2,
                 str([window_summary(w) for w in before]))
    time.sleep(5)
    pages = Marionette().run(FIREFOX_WINDOW_PAGES)
    checks.check("both windows show the start page", pages == ["about:home", "about:home"], str(pages))
    click_path(session, ["File", "Quit"])
    checks.check("File, Quit quits Firefox again", bool(gone()))

    session.call("spawnCommandLine", command)
    after = wait_for(lambda: (lambda ws: ws if len(ws) >= 3 else None)(session.windows(FIREFOX)), 60) or \
        session.windows(FIREFOX)
    checks.check("the next start restores both windows and opens a new one for the launch", len(after) == 3,
                 str([window_summary(w) for w in after]))
    session.logout()
    return {"before": before, "pages": pages, "after": after}


@test
def firefox_local_handler(session, checks, out_dir):
    """Firefox launches an executable chosen as a handler through GIO, so that GLib starts it in a systemd scope of its
    own, app-gnome-handler-PID.scope, with patches/glib2.0/, and the handler does not end together with Firefox: with a
    URI, as the application of a URI scheme, with a file, as the application chosen for a MIME type, and with a file, as
    the default application a mailcap file names. tests/firefox/test_local_handler.py runs Firefox headless in a unit
    of the user's service manager and has it launch the handler."""
    # GLib names the scope after the Exec key up to its first space, so the directory of the handler needs no quoting.
    work = pathlib.Path.home() / "local-handler"
    session.login()
    try:
        session.run_in_session("sh", "-c", f"exec python3 -I {REPO_DIR / 'tests/firefox/test_local_handler.py'} "
                               f"/usr/lib/firefox/firefox {work} --scope > {out_dir / 'local-handler.log'} 2>&1")
    except subprocess.CalledProcessError:
        # A failed check makes the script exit with 1, and its result.json tells which.
        pass
    try:
        result = json.loads((work / "result.json").read_text())
    except (OSError, ValueError) as error:
        checks.check("test_local_handler.py wrote its results", False, f"{error}, see local-handler.log")
        session.logout()
        return {}
    checks.check("Firefox ran the script which launches the handler", result["script"] == "launched", str(result["script"]))
    for name, how in (("uri", "with a URI, as the application of a URI scheme"),
                      ("chosen", "with a file, as the application chosen for a MIME type"),
                      ("mailcap", "with a file, as the default application a mailcap file names")):
        launch = result["launches"][name]
        checks.check(f"Firefox launches the handler {how}, with its argument unchanged", launch["launched"], str(launch))
        checks.check(f"the handler launched {how} runs through gio-launch-desktop", launch["through_gio"], str(launch))
        checks.check(f"the handler launched {how} runs in a scope of its own", launch["in_scope"], str(launch["cgroup"]))
    checks.check("Firefox launches the handler no other way", not result["unexpected"], str(result["unexpected"]))
    checks.check("Firefox exits with status 0", result["exit_status"] == 0, str(result["exit_status"]))
    session.logout()
    return result


CHROMIUM = "chromium.desktop"


def chromium_units():
    """Returns the units Chromium's processes are in, with how many processes each."""
    units = {}
    for pid in processes(r"^/usr/lib/chromium/chromium( |$)"):
        unit = unit_of(cgroup_of(pid))
        units[unit] = units.get(unit, 0) + 1
    return units


@test
def chromium(session, checks, out_dir):
    """Chromium ends cleanly when the user logs out, with its helpers stopped only after the browser process
    exited, and returns its windows to their workspaces, positions and sizes after logging in again, without activating
    them. Its helpers start in the scope its launch put it into, while the browser process moves into a scope of its
    own."""
    home = pathlib.Path.home()
    pages = home / "pages"
    write_pages(pages, ["page-one", "page-two"])
    server = serve(pages)
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{CHROMIUM}']")
    url = f"localhost:{WEB_PORT}"

    def load(page):
        session.press("l", "Control_L")
        time.sleep(0.5)
        session.type_text(f"{url}/{page}.html\n")

    try:
        session.login()
        session.call("activateWorkspace", 1)
        session.call("clickDockIcon", CHROMIUM)
        first = shown_window(session, CHROMIUM, lambda w: True, 60)
        checks.check("started from the dock on the current workspace, focused",
                     first and first["workspace"] == 1 and first["focused"], str(window_summary(first)))
        if not first:
            return {}
        time.sleep(2)
        load("page-one")
        wait_for(lambda: find(session.windows(CHROMIUM), titled("page-one")), 30)

        session.call("activateWorkspace", 4)
        known = {w["id"] for w in session.windows(CHROMIUM)}
        session.call("clickDockIcon", CHROMIUM)
        second = shown_window(session, CHROMIUM, lambda w: w["id"] not in known, 30)
        checks.check("clicked in the dock on a workspace without its window, it opens a new one there, focused",
                     second and second["workspace"] == 4 and second["focused"], str(window_summary(second)))
        geometry = (100, 120, 1000, 600)
        if second:
            time.sleep(2)
            load("page-two")
            wait_for(lambda: find(session.windows(CHROMIUM), titled("page-two")), 30)
            session.call("moveResizeWindow", second["id"], *geometry)

        units = chromium_units()
        checks.check("Chromium's helpers are in the scope its launch put it into, the browser process in one of its own",
                     len(units) == 2 and any(re.match(r"^app-gnome-chromium-[0-9]+\.scope$", u or "") for u in units),
                     str(units))
        time.sleep(3)
        before = session.windows(CHROMIUM)
        logout_started = time.time()
        dialogs = session.logout()
        checks.check("logging out asks nothing", not dialogs, str(dialogs))
        crashes = [line for line in session.journal(logout_started)
                   if "GPU process isn't usable" in line or re.search(r"chromium.*(SIGTRAP|core dumped|Crashpad)", line)]
        checks.check("Chromium did not crash at logout", not crashes, str(crashes[:5]))
        preferences = json.loads((home / ".config/chromium/Default/Preferences").read_text())
        exit_type = preferences.get("profile", {}).get("exit_type")
        checks.check("Chromium recorded that the session ended", exit_type == "SessionEnded", str(exit_type))

        session.login()
        session.call("activateWorkspace", 10)
        # Without a click, the launch has no activation token which mutter accepts. With one, Chromium activates a restored
        # window with it, on the workspace of that window.
        session.call("activateApp", CHROMIUM)
        wait_for(lambda: find(session.windows(CHROMIUM), titled("page-two")), 60)
        time.sleep(3)
        after = session.windows(CHROMIUM)
        for name, workspace in (("page-one", 1), ("page-two", 4)):
            window = find(after, titled(name))
            checks.check(f"the window with {name} returns to its workspace, not focused",
                         window and window["workspace"] == workspace and not window["focused"], str(window_summary(window)))
        restored_second = find(after, titled("page-two"))
        if restored_second:
            placed = (restored_second["x"], restored_second["y"], restored_second["width"], restored_second["height"])
            checks.check("the window with page-two returns to its position and size", placed == geometry, f"{placed}, was {geometry}")
        checks.check("restoring switched no workspace", session.call("workspaces")["active"] == 10, str(session.call("workspaces")))
        # TODO: Start Chromium with clickDockIcon and check that no restored window demands attention, with Chromium 160.
        #       Before Chromium 160, it asks mutter to activate every window it restores, without an event of the user behind
        #       the request, so mutter marks each of them as demanding attention, and the first one uses the activation token
        #       of the launch, which switches to its workspace. Until then, this test and chromium_quit start Chromium without
        #       a click, and the test only records these windows in result.json.
        #       See: https://issues.chromium.org/issues/582928432
        attention = [window_summary(w) for w in session.windows(CHROMIUM) if w["demandsAttention"]]
        session.logout()
        return {"before": before, "after": after, "units": units, "dialogs": dialogs, "demanding_attention": attention}
    finally:
        server.terminate()


SHUTDOWN_INHIBITOR = "Stop application scopes before shutdown"


def session_manager_running(session):
    """Returns whether gnome-session's manager still owns its name on the session bus, which it releases when it exits
    at the end of the session."""
    try:
        (owned,) = session.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                                         GLib.Variant("(s)", ("org.gnome.SessionManager",)), GLib.VariantType("(b)"),
                                         Gio.DBusCallFlags.NONE, 5000, None).unpack()
        return owned
    except GLib.Error:
        return False


def browser_process():
    """Returns the ID of Chromium's browser process, the one in the scope Chromium created for itself, or None."""
    for pid in processes(r"^/usr/lib/chromium/chromium( |$)"):
        if re.match(r"^app-org\.chromium\.Chromium-[0-9]+\.scope$", unit_of(cgroup_of(pid)) or ""):
            return pid
    return None


@test
def shutdown(session, checks, out_dir):
    """When logind announces a shutdown, Chromium exits before the shutdown starts, as a service of the user holds
    logind's delay inhibitor until it ended the GNOME session and Chromium's browser process exited, and Chromium neither
    crashes nor loses its session. Without it, logind starts the shutdown while the browser process still runs, and its
    helpers can die first."""
    home = pathlib.Path.home()
    pages = home / "pages"
    write_pages(pages, ["page-one"])
    server = serve(pages)
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{CHROMIUM}']")
    try:
        session.login()
        own = lambda: [i for i in session.logind()["inhibitors"]
                       if i["who"] == SHUTDOWN_INHIBITOR and i["uid"] == os.getuid() and i["released"] is None]
        held = wait_for(own, 20)
        checks.check("the service holds a delay inhibitor for shutdowns",
                     held and held[0]["mode"] == "delay" and held[0]["what"] == "shutdown", str(held))

        session.call("clickDockIcon", CHROMIUM)
        shown_window(session, CHROMIUM, lambda w: True, 60)
        time.sleep(2)
        session.press("l", "Control_L")
        time.sleep(0.5)
        session.type_text(f"localhost:{WEB_PORT}/page-one.html\n")
        wait_for(lambda: find(session.windows(CHROMIUM), titled("page-one")), 30)
        browser = browser_process()
        checks.check("Chromium's browser process runs in a scope of its own", browser, str(chromium_units()))
        time.sleep(3)

        announced = time.time()
        exited = None
        ended = None

        # Polled often, so that when the browser process exited and the session ended are known closely enough to
        # compare them with when the inhibitor was released.
        def released():
            nonlocal exited, ended
            if exited is None and browser and not pathlib.Path(f"/proc/{browser}").exists():
                exited = time.time()
            if ended is None and not session_manager_running(session):
                ended = time.time()
            inhibitor = next((i for i in session.logind()["inhibitors"] if held and i["taken"] == held[0]["taken"]), None)
            return inhibitor if inhibitor and inhibitor["released"] else None

        session.prepare_for_shutdown(True)
        inhibitor = wait_for(released, 30, 0.01)
        checks.check("the inhibitor is released once logind announced the shutdown", inhibitor,
                     f"{inhibitor['released'] - announced:.3f} s after the announcement" if inhibitor else "not released")
        if inhibitor:
            # The poll which saw the release may have been the first to see the process gone too.
            if exited is None and browser and not pathlib.Path(f"/proc/{browser}").exists():
                exited = time.time()
            checks.check("Chromium's browser process exited before the inhibitor was released",
                         exited is not None and exited - announced <= inhibitor["released"] - announced + 0.02,
                         f"exited {exited - announced:.3f} s, released {inhibitor['released'] - announced:.3f} s after the announcement"
                         if exited else "the browser process did not exit")
            checks.check("the GNOME session ended before the inhibitor was released",
                         ended is not None and ended - announced <= inhibitor["released"] - announced + 0.02,
                         f"ended {ended - announced:.3f} s, released {inhibitor['released'] - announced:.3f} s after the announcement"
                         if ended else "the session did not end")
        crashes = [line for line in session.journal(announced)
                   if "GPU process isn't usable" in line or re.search(r"chromium.*(SIGTRAP|core dumped|Crashpad)", line)]
        checks.check("Chromium did not crash", not crashes, str(crashes[:5]))
        preferences = json.loads((home / ".config/chromium/Default/Preferences").read_text())
        exit_type = preferences.get("profile", {}).get("exit_type")
        checks.check("Chromium recorded that the session ended", exit_type == "SessionEnded", str(exit_type))
        session.wait_for_end()
        return {"logind": session.logind()}
    finally:
        server.terminate()


@test
def terminal_reboot(session, checks, out_dir):
    """A shutdown or a reboot which starts outside of GNOME, as with systemctl reboot in a terminal, ends the GNOME
    session before logind starts it, as stop-application-scopes-before-shutdown.py ends the session with a logout when
    logind announces it, and releases its delay inhibitor only after that. Applications then save their state as at a
    logout: Ptyxis brings back a window opened and a directory changed a second before the announcement, which SIGTERM
    from the stopping service manager would have lost."""
    home = pathlib.Path.home()
    (home / "one").mkdir()
    (home / "two").mkdir()
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")
    geometry = (100, 120, 1000, 600)

    session.login()
    own = lambda: [i for i in session.logind()["inhibitors"]
                   if i["who"] == SHUTDOWN_INHIBITOR and i["uid"] == os.getuid() and i["released"] is None]
    held = wait_for(own, 20)
    checks.check("the service holds a delay inhibitor for shutdowns", bool(held), str(held))
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", PTYXIS)
    first = shown_window(session, PTYXIS, lambda w: True)
    if not first:
        checks.check("Ptyxis opened a window", False)
        return {}
    time.sleep(1)
    session.type_text("cd one\n")
    time.sleep(5)
    session.call("activateWorkspace", 4)
    session.call("clickDockIcon", PTYXIS)
    second = shown_window(session, PTYXIS, lambda w: w["id"] != first["id"])
    checks.check("a launch on another workspace opened a second window", bool(second), str(session.windows(PTYXIS)))
    if not second:
        return {}
    time.sleep(1)
    session.type_text("cd two\n")
    session.call("moveResizeWindow", second["id"], *geometry)
    time.sleep(1)

    announced = time.time()
    ended = None
    quit = None

    # Polled often, so that when gnome-session exited and when Ptyxis quit are known closely enough to compare them with
    # when the inhibitor was released.
    def released():
        nonlocal ended, quit
        if ended is None and not session_manager_running(session):
            ended = time.time()
        if quit is None and not processes_of("ptyxis"):
            quit = time.time()
        inhibitor = next((i for i in session.logind()["inhibitors"] if held and i["taken"] == held[0]["taken"]), None)
        return inhibitor if inhibitor and inhibitor["released"] else None

    session.prepare_for_shutdown(True)
    inhibitor = wait_for(released, 30, 0.01)
    # released() looks at gnome-session and Ptyxis before at the inhibitor, so a session which ended and a Ptyxis which
    # quit before the release are seen at the latest by the poll which sees the release.

    def after(moment):
        return f"{moment - announced:.3f} s" if moment is not None else "not"

    timing = (f"session ended {after(ended)}, Ptyxis quit {after(quit)}, inhibitor released "
              f"{after(inhibitor['released'] if inhibitor else None)} after the announcement")
    checks.check("the GNOME session ended before the inhibitor was released",
                 inhibitor and ended is not None and ended <= inhibitor["released"] + 0.02, timing)
    checks.check("Ptyxis quit before the inhibitor was released",
                 inhibitor and quit is not None and quit <= inhibitor["released"] + 0.02, timing)
    session.wait_for_end()
    # The shutdown does not happen in the container, and the service holds a new inhibitor once logind says so.
    session.prepare_for_shutdown(False)

    session.login()
    session.call("activateWorkspace", 10)
    session.call("clickDockIcon", PTYXIS)
    shown_window(session, PTYXIS, lambda w: w["workspace"] == 10, 30)
    time.sleep(3)
    after = session.windows(PTYXIS)
    restored = find(after, lambda w: w["workspace"] == 4)
    checks.check("the window opened a second before the announcement returns to its workspace", bool(restored),
                 str([window_summary(w) for w in after]))
    if restored:
        placed = (restored["x"], restored["y"], restored["width"], restored["height"])
        checks.check("the window returns to its position and size", placed == geometry, f"{placed}, was {geometry}")
        text = pwd_and_copy_terminal(session, restored)
        checks.check("the window's shell starts in the directory changed to a second before the announcement",
                     f"{home}/two\n" in text, repr(text[-200:]))
    session.logout()
    return {"after": after, "logind": session.logind()}


@test
def chromium_quit(session, checks, out_dir):
    """Ctrl+Q quits Chromium, through the extension and native messaging host of this repository, as a logout does: the
    browser process exits on SIGTERM and records that the session ended, so that the next start restores every window,
    each on its workspace, and nothing crashes."""
    home = pathlib.Path.home()
    pages = home / "pages"
    write_pages(pages, ["page-one", "page-two"])
    server = serve(pages)
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{CHROMIUM}']")
    url = f"localhost:{WEB_PORT}"

    def load(page):
        session.press("l", "Control_L")
        time.sleep(0.5)
        session.type_text(f"{url}/{page}.html\n")

    try:
        session.login()
        for workspace, page in ((1, "page-one"), (4, "page-two")):
            session.call("activateWorkspace", workspace)
            known = {w["id"] for w in session.windows(CHROMIUM)}
            session.call("clickDockIcon", CHROMIUM)
            if not shown_window(session, CHROMIUM, lambda w: w["id"] not in known, 60):
                checks.check(f"Chromium opened a window on workspace {workspace + 1}", False)
                return {}
            time.sleep(2)
            load(page)
            wait_for(lambda: find(session.windows(CHROMIUM), titled(page)), 30)
        browser = browser_process()
        time.sleep(3)

        pressed = time.time()
        session.press("q", "Control_L")
        gone = wait_for(lambda: not session.windows(CHROMIUM) and not processes(r"^/usr/lib/chromium/chromium( |$)"), 20)
        checks.check("Ctrl+Q quits Chromium with all its windows and processes", gone,
                     str([window_summary(w) for w in session.windows(CHROMIUM)]))
        crashes = [line for line in session.journal(pressed)
                   if "GPU process isn't usable" in line or re.search(r"chromium.*(SIGTRAP|core dumped|Crashpad)", line)]
        checks.check("Chromium did not crash", not crashes, str(crashes[:5]))
        preferences = json.loads((home / ".config/chromium/Default/Preferences").read_text())
        exit_type = preferences.get("profile", {}).get("exit_type")
        checks.check("Chromium recorded that the session ended, as at a logout", exit_type == "SessionEnded", str(exit_type))

        session.call("activateWorkspace", 10)
        # Without a click, the launch has no activation token which mutter accepts. With one, Chromium activates a restored
        # window with it, on the workspace of that window.
        session.call("activateApp", CHROMIUM)
        wait_for(lambda: find(session.windows(CHROMIUM), titled("page-two")), 60)
        time.sleep(3)
        after = session.windows(CHROMIUM)
        for name, workspace in (("page-one", 1), ("page-two", 4)):
            window = find(after, titled(name))
            checks.check(f"the next start restores the window with {name} to its workspace, not focused",
                         window and window["workspace"] == workspace and not window["focused"], str(window_summary(window)))
        session.logout()
        return {"browser": browser, "after": after}
    finally:
        server.terminate()


RESERVE_SPACE = "reserve-space@mitar.tnode.com"


def sizes_while(session, window_id, seconds):
    """Returns the distinct sizes a window had while sampled for seconds."""
    sizes = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        window = find(session.windows(), lambda w: w["id"] == window_id)
        if window:
            size = (window["width"], window["height"])
            if size not in sizes:
                sizes.append(size)
        time.sleep(0.1)
    return sizes


@test
def lock_screen(session, checks, out_dir):
    """Locking the screen leaves a maximized window its size with reserve-space@mitar.tnode.com, although GNOME Shell
    disables the dock meanwhile, whose space a window would otherwise fill, as it does without the extension. The locked
    screen offers no screenshots: quick settings have no screenshot button, and Print and Shift+Print do nothing."""
    home = pathlib.Path.home()
    extensions = home / ".local/share/gnome-shell/extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_DIR / "gnome-extensions" / RESERVE_SPACE, extensions / RESERVE_SPACE)
    screenshots = home / "Pictures/Screenshots"
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{TEXT_EDITOR}']")

    def maximized_window():
        known = {w["id"] for w in session.windows(TEXT_EDITOR)}
        session.call("clickDockIcon", TEXT_EDITOR)
        window = shown_window(session, TEXT_EDITOR, lambda w: w["id"] not in known, 30)
        if not window:
            return None, None
        session.call("maximizeWindow", window["id"])
        time.sleep(2)
        window = find(session.windows(), lambda w: w["id"] == window["id"])
        return window, (window["width"], window["height"])

    # Without the extension, the window fills the dock's space while the screen is locked.
    session.login()
    window, size = maximized_window()
    if not window:
        checks.check("Text Editor started", False)
        return {}
    checks.check("the maximized window leaves the dock its space", window["maximized"] and window["width"] < 1920, str(window_summary(window)))
    session.call("lock")
    without = sizes_while(session, window["id"], 3)
    checks.check("without reserve-space, locking resizes the maximized window", without != [size], f"{without}, was {size}")
    session.call("unlock")
    session.logout()

    # The extension is enabled at login, as configure-gnome-desktop.sh enables it. GNOME Shell then enables it before
    # the dock, which it would otherwise disable and enable again when it disables the dock for the lock screen.
    session.enable_extensions(RESERVE_SPACE)
    session.login()
    checks.check("reserve-space is enabled", session.call("extensionState", RESERVE_SPACE), str(session.call("extensionState", RESERVE_SPACE)))
    window, size = maximized_window()
    if not window:
        checks.check("Text Editor started again", False)
        return {}
    # The extension follows the space the dock reserves a few seconds after it settled.
    time.sleep(7)
    chrome_unlocked = session.call("trackedChrome")
    session.call("lock")
    checks.check("the screen is locked", wait_for(lambda: session.call("locked"), 5))
    while_locked = sizes_while(session, window["id"], 3)
    chrome_locked = session.call("trackedChrome")
    checks.check("with reserve-space, locking leaves the maximized window its size", while_locked == [size], f"{while_locked}, was {size}")

    state = session.call("screenshotState")
    checks.check("the locked screen's quick settings have no screenshot button", state["button"] is False, str(state))
    before = sorted(screenshots.iterdir()) if screenshots.is_dir() else []
    session.press("Print")
    time.sleep(1)
    checks.check("Print opens no screenshot UI on the locked screen", not session.call("screenshotState")["open"],
                 str(session.call("screenshotState")))
    session.press("Print", "Shift_L")
    time.sleep(2)
    after = sorted(screenshots.iterdir()) if screenshots.is_dir() else []
    checks.check("Shift+Print saves no screenshot on the locked screen", after == before, str(after))

    session.call("unlock")
    after_unlock = sizes_while(session, window["id"], 7)
    checks.check("with reserve-space, unlocking leaves the maximized window its size", after_unlock == [size], f"{after_unlock}, was {size}")
    checks.check("unlocked, quick settings have the screenshot button again", session.call("screenshotState")["button"] is True,
                 str(session.call("screenshotState")))
    session.logout()
    return {"size": size, "without": without, "while_locked": while_locked, "after_unlock": after_unlock,
            "chrome_unlocked": chrome_unlocked, "chrome_locked": chrome_locked}


def screen_saver(session, method, reply_type=None):
    """Calls a method of org.gnome.ScreenSaver, as gsd-power does. Returns its result, or raises GLib.Error, also when no
    reply arrives within 10 seconds, which is less than the 25 seconds after which D-Bus calls time out by default."""
    reply = session.bus.call_sync("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", method, None,
                                  GLib.VariantType(reply_type) if reply_type else None, Gio.DBusCallFlags.NONE, 10000, None)
    return reply.unpack()


@test
def lock_reply(session, checks, out_dir):
    """The Lock method of org.gnome.ScreenSaver replies also when the lock screen is already shown, which needs
    patches/gnome-shell/reply-to-lock-while-shown.patch, and when it locks the screen. gsd-power waits for the reply when
    the lid is closed while an application inhibits suspending, and turns the screen on only after it."""
    session.login()
    times = {}

    def check_lock(name, what):
        start = time.monotonic()
        try:
            screen_saver(session, "Lock")
            error = None
        except GLib.Error as e:
            error = e.message
        times[name] = round(time.monotonic() - start, 2)
        checks.check(what, error is None, f"{error or 'replied'} after {times[name]} seconds")
        checks.check(f"the screen is locked after that call ({name})", session.call("locked"))

    # The test extension creates the lock screen, and with it the D-Bus interface, when it locks the screen first.
    session.call("lock")
    checks.check("the screen is locked", wait_for(lambda: session.call("locked"), 5))
    check_lock("shown", "Lock replies while the lock screen is already shown")

    session.call("unlock")
    checks.check("the screen is unlocked", wait_for(lambda: not session.call("locked") and not screen_saver(session, "GetActive", "(b)")[0], 10))
    check_lock("hidden", "Lock replies when it locks the screen")
    check_lock("again", "Lock replies when it is called again")

    session.call("unlock")
    session.logout()
    return {"times": times}


def power_save_mode(session):
    """Returns mutter's PowerSaveMode, which gsd-power sets, 0 while the screen is on and 3 while it is off."""
    reply = session.bus.call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig", "org.freedesktop.DBus.Properties",
                                  "Get", GLib.Variant("(ss)", ("org.gnome.Mutter.DisplayConfig", "PowerSaveMode")),
                                  GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 40000, None)
    return reply.unpack()[0]


def login_with_lid(session, checks):
    """Logs in with a gsd-power which acts as on a laptop without an external monitor and logs what it does."""
    # mutter reports the virtual monitor as an external one, with which gsd-power does nothing when the lid closes. With this
    # variable, which its own tests set, gsd-power reads from a file whether an external monitor is connected.
    monitor = pathlib.Path.home() / "external-monitor"
    monitor.write_text("0")
    unit = pathlib.Path.home() / ".config/systemd/user/org.gnome.SettingsDaemon.Power.service.d"
    unit.mkdir(parents=True)
    (unit / "session-test.conf").write_text(f"[Service]\nEnvironment=GSD_MOCK_EXTERNAL_MONITOR_FILE={monitor} G_MESSAGES_DEBUG=all\n")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    session.login()

    def ready():
        held = [i for i in session.logind()["inhibitors"] if i["what"] == "sleep" and i["released"] is None]
        return set(processes(r"^/usr/libexec/gsd-power$")) & {i["pid"] for i in held}

    checks.check("gsd-power runs and holds its sleep inhibitor", wait_for(ready, 20), str(session.logind()["inhibitors"]))


def logged_by_gsd_power(session, since, text):
    return [line for line in session.journal(since) if "gsd-power[" in line and text in line]


@test
def lid_open(session, checks, out_dir):
    """The screen turns on right after the lid is opened, also when the lid was closed while an application inhibited
    suspending and the screen was locked already, which needs patches/gnome-shell/reply-to-lock-while-shown.patch. gsd-power
    then waits for GNOME Shell's reply to the Lock method of org.gnome.ScreenSaver before it does anything else."""
    login_with_lid(session, checks)
    session.bus.call_sync("org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager", "Inhibit",
                          GLib.Variant("(susu)", ("session-test", 0, "Playing audio", 4)), None, Gio.DBusCallFlags.NONE, 10000, None)
    checks.check("an application inhibits suspending", any(i["flags"] == 4 for i in session.inhibitors()), str(session.inhibitors()))
    # GNOME Shell locks the screen when logind announces a suspend, which it does not listen to in the test session.
    session.call("lock")
    checks.check("the screen is locked", wait_for(lambda: session.call("locked"), 5))
    checks.check("the screen turns off when it is locked", wait_for(lambda: power_save_mode(session) == 3, 5), str(power_save_mode(session)))

    # logind announces the suspend before the closed lid, and the opened lid before the resume.
    since = time.time()
    session.prepare_for_sleep(True)
    session.set_lid_closed(True)
    calls = wait_for(lambda: logged_by_gsd_power(session, since, "Suspend is inhibited but lid is closed, locking the screen"), 5)
    checks.check("gsd-power calls Lock when the lid is closed", calls, str(calls))
    opened = time.monotonic()
    session.set_lid_closed(False)
    session.prepare_for_sleep(False)
    turned_on = wait_for(lambda: power_save_mode(session) == 0, 40)
    seconds = round(time.monotonic() - opened, 2)
    checks.check("the screen turns on within 5 seconds after the lid is opened", turned_on and seconds < 5, f"{seconds} seconds")

    session.call("unlock")
    session.logout()
    return {"seconds": seconds}


@test
def resume_idle_mode(session, checks, out_dir):
    """The screen stays on after a resume while the user is active, also when gsd-power lost its request to be told when the
    user is active, which needs patches/gnome-settings-daemon/leave-idle-mode-on-resume.patch. gsd-power makes the request
    when it turns the screen off, and it is lost when mutter does not answer for longer than the 25 seconds after which D-Bus
    calls time out, as when the session is frozen for a suspend which fails."""
    login_with_lid(session, checks)
    since = time.time()
    session.call("lockAndBlock", 27)
    # The session answers again only after GNOME Shell was blocked.
    time.sleep(1)
    checks.check("the screen is locked", wait_for(lambda: session.call("locked"), 40))
    lost = wait_for(lambda: logged_by_gsd_power(session, since, "Failed to acquire idle monitor proxy"), 10)
    checks.check("gsd-power lost its request", lost, str(lost))
    checks.check("the screen is off", wait_for(lambda: power_save_mode(session) == 3, 5), str(power_save_mode(session)))

    session.prepare_for_sleep(True)
    session.prepare_for_sleep(False)
    session.call("wakeUpScreen")
    checks.check("the screen turns on after the resume", wait_for(lambda: power_save_mode(session) == 0, 5), str(power_save_mode(session)))
    # gsd-power turns the screen off again 15 seconds after a wake-up without the user being active.
    modes = []
    start = time.monotonic()
    while time.monotonic() - start < 18:
        session.press("Shift_L")
        mode = power_save_mode(session)
        if not modes or modes[-1][1] != mode:
            modes.append((round(time.monotonic() - start, 1), mode))
        time.sleep(0.5)
    checks.check("the screen stays on while keys are pressed", [mode for _, mode in modes] == [0], str(modes))

    session.call("unlock")
    session.logout()
    return {"modes": modes}


@test
def portal_inhibit(session, checks, out_dir):
    """An application which inhibits logging out through the Inhibit portal and uninhibits right after, as GTK does, leaves
    no inhibitor of gnome-session behind."""
    session.login()
    result_file = out_dir / "portal-inhibit.json"
    session.run_in_session("python3", "-I", str(REPO_DIR / "tests/session/portal_inhibit.py"), "200", str(result_file))
    result = json.loads(result_file.read_text())
    checks.check("closing each request right after inhibiting succeeds", result["close_error_count"] == 0, str(result))
    checks.check("no inhibitor is left after closing every request", result["left"] == 0, str(result))
    session.logout()
    return result


@test
def restart_bus(session, checks, out_dir):
    """Logging out restarts the session bus also while the start of a service which needs it waits in a queued job, as
    the start of xdg-desktop-portal does when Desktop Icons NG starts its process again while GNOME Shell shuts down."""
    units = pathlib.Path.home() / ".config/systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    (units / "session-test-slow.service").write_text("[Service]\nType=oneshot\nExecStart=/bin/sleep 120\n")
    (units / "session-test-needs-bus.service").write_text(
        "[Unit]\nRequires=dbus.service\nWants=session-test-slow.service\nAfter=dbus.service session-test-slow.service\n\n"
        "[Service]\nExecStart=/bin/true\n")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)

    session.login()
    # The service waits for the slow one to finish, so its start job is still queued when the session ends.
    subprocess.run(["systemctl", "--user", "start", "--no-block", "session-test-needs-bus.service"], check=True)

    def queued():
        jobs = subprocess.run(["systemctl", "--user", "list-jobs", "--no-legend", "--plain"], capture_output=True, text=True)
        return "session-test-needs-bus.service" in jobs.stdout

    checks.check("the start of a service which needs the session bus is queued", wait_for(queued, 5))
    try:
        session.logout()
        restarted, detail = True, ""
    except RuntimeError as error:
        restarted, detail = False, str(error)
    checks.check("logging out restarts the session bus", restarted, detail)
    # The slow service is stopped before it finished starting, which systemd records as a failure of the test's own.
    names = ["session-test-needs-bus.service", "session-test-slow.service"]
    subprocess.run(["systemctl", "--user", "stop", *names], check=False)
    subprocess.run(["systemctl", "--user", "reset-failed", *names], check=False)
    return {}


# The entries of the open switcher of Ctrl+Alt+Tab: the name of each, the monitor of its window, the number its icon
# shows, and the area of the switcher on the stage.
SWITCHER_ENTRIES = """(() => {
  const popup = Main.ctrlAltTabManager._popup;
  if (!popup)
    return null;
  const [x, y] = popup._switcherList.get_transformed_position();
  const [width, height] = popup._switcherList.get_transformed_size();
  return {
    entries: popup._items.map(item => ({
      name: item.name,
      monitor: item.proxy?.meta_window?.get_monitor() ?? null,
      number: item.iconActor?.get_children?.().find(child => child instanceof imports.gi.St.Label)?.text ?? null,
    })),
    area: [x, y, width, height].map(Math.round),
  };
})()"""


@test
def switcher_desktops(session, checks, out_dir):
    """The switcher of Ctrl+Alt+Tab names each desktop window of Desktop Icons NG Desktop, and with two monitors, the
    icon of each shows the number of its monitor, 1 for the first and 2 for the second, as the Displays settings number
    the virtual monitors, which needs patches/gnome-shell/ctrl-alt-tab-numbered-desktops.patch. The switcher otherwise
    shows the titles of the windows, Desktop Icons 1 and Desktop Icons 2, shortened."""
    session.gsettings("org.gnome.desktop.wm.keybindings", "switch-panels", "['<Primary>Escape']")
    monitors, desktops = set_up_desktop_icons(session, checks)
    if not desktops:
        return {}
    session.call("setKey", "Control_L", True)
    time.sleep(0.2)
    session.press("Escape")
    shown = wait_for(lambda: session.eval(SWITCHER_ENTRIES), 5)
    # The switcher is shown a moment after it opens.
    time.sleep(1)
    if shown:
        screenshot_area(session, out_dir / "switcher.png", *shown["area"])
    session.press("Escape")
    time.sleep(0.5)
    session.call("setKey", "Control_L", False)
    entries = shown["entries"] if shown else []
    numbers = sorted((e["monitor"], e["number"]) for e in entries if e["name"] == "Desktop")
    checks.check("the switcher names the desktop window of each monitor Desktop, with the number of its monitor",
                 numbers == [(0, "1"), (1, "2")], str(entries))
    session.logout()
    return {"entries": entries}


# Pushes modals for actors a and b, with the key focus on actor x before b, and pops b, which gives the key focus back to
# x. Moving the key focus to x pushes a modal for actor c and pops the one of a, as GNOME Shell's menu manager does when
# the key focus moves to the source of another menu while a menu is open. Then pops c, and returns what each pop threw,
# GNOME Shell's count of modals after each pop, and whether the action mode is the one of the desktop again. When a modal
# is pushed before, it also returns the class, style class and name of the actor which has the stage's grab then.
REENTRANT_POP = """(() => {
  const {Shell, St} = imports.gi;
  const [a, b, c, x] = [0, 1, 2, 3].map(() => new St.Widget({reactive: true, can_focus: true}));
  [a, b, c, x].forEach(actor => Main.uiGroup.add_child(actor));
  const result = {before: Main.modalCount};
  const grabbed = global.stage.get_grab_actor();
  if (result.before && grabbed)
    result.grab = `${grabbed.constructor.name} ${grabbed.style_class ?? ''} ${grabbed.name ?? ''}`;
  const grabA = Main.pushModal(a, {actionMode: Shell.ActionMode.POPUP});
  global.stage.set_key_focus(x);
  const grabB = Main.pushModal(b, {actionMode: Shell.ActionMode.POPUP});
  let grabC = null;
  const id = global.stage.connect('notify::key-focus', () => {
    if (global.stage.key_focus !== x || grabC)
      return;
    grabC = Main.pushModal(c, {actionMode: Shell.ActionMode.POPUP});
    Main.popModal(grabA);
  });
  try { Main.popModal(grabB); } catch (e) { result.popB = String(e); }
  global.stage.disconnect(id);
  result.afterB = Main.modalCount;
  try { Main.popModal(grabC); } catch (e) { result.popC = String(e); }
  result.afterC = Main.modalCount;
  result.normal = Main.actionMode === Shell.ActionMode.NORMAL;
  // Destroying an actor pops a modal still pushed for it.
  [a, b, c, x].forEach(actor => actor.destroy());
  result.afterDestroy = Main.modalCount;
  return result;
})()"""


@test
def modal_reentrant_pop(session, checks, out_dir):
    """Popping a modal whose restored key focus pushes and pops other modals leaves GNOME Shell's stack of modals right,
    which needs patches/gnome-shell/pop-modal-before-restoring-focus.patch: Main.popModal() removed the record of the
    popped modal only after restoring the key focus, by its position from before, which another modal had then. The
    record of the popped modal stayed without its grab, the next pop failed with "incorrect pop", and the action mode of a
    menu could stay, in which the keybindings of the desktop did nothing."""
    session.login()
    result = session.eval(REENTRANT_POP)
    checks.check("no modal is pushed before", result["before"] == 0, str(result))
    checks.check("popping the modal whose restored key focus pushes and pops other modals succeeds, and one modal stays",
                 "popB" not in result and result["afterB"] == 1, str(result))
    checks.check("popping the modal pushed meanwhile succeeds, and no modal stays, with the action mode of the desktop",
                 "popC" not in result and result["afterC"] == 0 and result["normal"], str(result))
    session.logout()
    return result


# Counts the calls of animateSwitch() of GNOME Shell's workspace switch animation, which animates every switch of
# workspaces made while the overview is hidden, so that a test can tell that its switches were animated, records for
# each call whether the switch was still in progress when it returned, as with animations, and hides the overview.
COUNT_ANIMATED_SWITCHES = """(() => {
  const controller = Main.wm._workspaceAnimation;
  controller.testAnimatedSwitches = 0;
  controller.testInProgressAfterAnimate = [];
  const animateSwitch = controller.animateSwitch;
  controller.animateSwitch = function (...args) {
    this.testAnimatedSwitches++;
    const result = animateSwitch.apply(this, args);
    this.testInProgressAfterAnimate.push(this._switchData !== null);
    return result;
  };
  Main.overview.hide();
  return true;
})()"""

# The state of the workspace switch animation: the active workspace, whether the last switch finished, the groups of the
# animation left in the stage, the value of GNOME Shell's workspaces adjustment, which the overview and the workspace
# indicator follow, the number of animated switches, and whether the last of them was in progress when animateSwitch()
# returned.
SWITCH_STATE = """(() => {
  const controller = Main.wm._workspaceAnimation;
  return {
    active: global.workspace_manager.get_active_workspace_index(),
    finished: controller._switchData === null,
    groups: Main.uiGroup.get_children().filter(actor => actor.constructor.name.includes('MonitorGroup')).length,
    adjustment: Main.overview._overview.controls._workspaceAdjustment.value,
    animated: controller.testAnimatedSwitches,
    inProgressAfterAnimate: controller.testInProgressAfterAnimate.at(-1) ?? null,
  };
})()"""

# Swipes to the workspace of an index, as a swipe on the touchpad does, through the handlers of the swipe tracker of the
# workspace switch animation: the swipe begins on the primary monitor and ends at the progress of the workspace.
SWIPE_TO_WORKSPACE = """(index => {
  const controller = Main.wm._workspaceAnimation;
  const tracker = controller._swipeTracker;
  controller._switchWorkspaceBegin(tracker, Main.layoutManager.primaryIndex);
  const workspace = global.workspace_manager.get_workspace_by_index(index);
  const progress = controller._switchData.baseMonitorGroup.getWorkspaceProgress(workspace);
  controller._switchWorkspaceUpdate(tracker, progress);
  controller._switchWorkspaceEnd(tracker, 250, progress);
  return true;
})(%d)"""


def switch_workspace(session, index, swipe=False):
    """Switches to the workspace of an index with the workspace switcher, or with a swipe, and returns the state of the
    workspace switch animation once the workspace is active and the switch finished, or after 5 seconds."""
    if swipe:
        session.eval(SWIPE_TO_WORKSPACE % index)
    else:
        session.call("activateWorkspace", index)
    return wait_for(lambda: (lambda state: state if state["active"] == index and state["finished"] else None)(
        session.eval(SWITCH_STATE)), 5) or session.eval(SWITCH_STATE)


@test
def workspace_switch_monitors(session, checks, out_dir):
    """With animations turned off and two monitors, switching workspaces with the workspace switcher and with a swipe
    finishes each switch on its workspace, and GNOME Shell does not touch the destroyed groups of the switch animation,
    which needs patches/gnome-shell/workspace-switch-primary-last.patch. Without animations the transition of the primary
    monitor's group completed at once and finished the switch, which destroyed the groups of both monitors before the
    group of the second monitor was eased, so every switch logged "has been already disposed" errors. With animations,
    the switch still finishes only once the primary monitor's group, which the workspaces adjustment follows, reached the
    workspace, so the adjustment is at the workspace after each switch."""
    dropin = pathlib.Path.home() / ".config/systemd/user/org.gnome.Shell@ubuntu.service.d"
    dropin.mkdir(parents=True, exist_ok=True)
    (dropin / "95-two-monitors.conf").write_text(TWO_MONITORS)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    session.gsettings("org.gnome.desktop.interface", "enable-animations", "false")
    session.login()
    monitors = session.eval(MONITORS)
    checks.check("GNOME Shell has two monitors", bool(monitors) and len(monitors) == 2, str(monitors))
    session.eval(COUNT_ANIMATED_SWITCHES)
    since = time.time()
    states = [switch_workspace(session, index) for index in (1, 2, 1, 0)]
    states += [switch_workspace(session, index, swipe=True) for index in (1, 0)]
    checks.check("each switch finished on its workspace, with no group of the animation left",
                 all(s["active"] == i and s["finished"] and s["groups"] == 0 for s, i in zip(states, (1, 2, 1, 0, 1, 0))),
                 str(states))
    checks.check("the switches with the workspace switcher were animated, and the swipes were not",
                 states[-1]["animated"] == 4, str(states[-1]))

    # GNOME Shell turns animations off when it renders in software, as in the container, unless they are forced.
    session.gsettings("org.gnome.desktop.interface", "enable-animations", "true")
    session.eval("(() => { global.force_animations = true; return true; })()")
    animated = []
    for index in (1, 0):
        switch_workspace(session, index)
        time.sleep(0.5)
        animated.append(session.eval(SWITCH_STATE))
    checks.check("with animations, each switch was still in progress when animateSwitch() returned and finished on its "
                 "workspace, with the workspaces adjustment at its index",
                 all(s["active"] == i and s["finished"] and s["inProgressAfterAnimate"] and abs(s["adjustment"] - i) < 1e-6
                     for s, i in zip(animated, (1, 0))), str(animated))
    time.sleep(1)
    disposed = [line for line in session.journal(since) if "already disposed" in line]
    checks.check("GNOME Shell logs no use of a destroyed object", not disposed, str(disposed[:4]))
    session.logout()
    return {"monitors": monitors, "states": states, "animated": animated, "disposed": disposed}


@test
def workspace_switch_vertical(session, checks, out_dir):
    """With the workspaces in one column, as V-Shell arranges them, an animated switch of workspaces leaves GNOME Shell's
    workspaces adjustment, which the overview and the workspace indicator follow, at the index of the active workspace,
    and logs no NaN, which needs patches/gnome-shell/workspace-switch-vertical-adjustment.patch. In one column the switch
    animation moves the group of each workspace but the first up by the height of the top bar, so the progress of a group
    was not its position among the workspaces of the switch, which the adjustment followed in every frame: the adjustment
    stopped short of the workspace, and in a switch between two workspaces after the first one it looked up a workspace
    before the first and became NaN, which GObject refused with a warning. Animations are turned on for the test, which
    configure-gnome-desktop.sh turns off: without them the overview's workspaces set the adjustment to the workspace
    after the switch animation did."""
    session.gsettings("org.gnome.desktop.interface", "enable-animations", "true")
    session.login()
    # GNOME Shell turns animations off when it renders in software, as in the container, unless they are forced.
    session.eval("(() => { global.force_animations = true; return true; })()")
    layout = session.eval("(() => { const manager = global.workspace_manager; "
                          "manager.override_workspace_layout(Meta.DisplayCorner.TOPLEFT, false, -1, 1); "
                          "return [manager.layout_rows, manager.layout_columns, Main.panel.height]; })()")
    checks.check("the workspaces are in one column, under a top bar", layout[0] == -1 and layout[1] == 1 and layout[2] > 0,
                 str(layout))
    session.eval(COUNT_ANIMATED_SWITCHES)
    since = time.time()
    states = []
    for index in (1, 2, 1, 0):
        switch_workspace(session, index)
        # The overview's workspaces ease the adjustment to the workspace too, when the switch begins, and the switch
        # animation sets it in every frame until it finishes.
        time.sleep(0.5)
        states.append(session.eval(SWITCH_STATE))
    checks.check("each switch was animated, still in progress when animateSwitch() returned, and finished on its "
                 "workspace", all(s["active"] == i and s["finished"] and s["inProgressAfterAnimate"]
                                  for s, i in zip(states, (1, 2, 1, 0))) and states[-1]["animated"] == 4, str(states))
    checks.check("after each switch the workspaces adjustment is at the index of the active workspace",
                 all(s["adjustment"] is not None and abs(s["adjustment"] - s["active"]) < 1e-6 for s in states), str(states))
    time.sleep(1)
    nan = [line for line in session.journal(since) if 'value "nan"' in line]
    checks.check("GNOME Shell logs no NaN", not nan, str(nan[:4]))
    session.logout()
    return {"layout": layout, "states": states, "nan": nan}


@test
def switcher_quick_release(session, checks, out_dir):
    """Ctrl+Esc, to which configure-gnome-keys.sh binds the switcher of Ctrl+Alt+Tab, keeps working after a press whose
    Ctrl was released before the switcher opened, as with keys tapped quickly, which needs
    patches/gnome-shell/ctrl-alt-tab-forget-closed-switcher.patch. The switcher then chooses its preselected second
    entry at once: Top Bar while a window has the focus, as the entry of the windows comes first then, and the entry of
    the windows while the top bar has the keyboard."""
    session.gsettings("org.gnome.desktop.wm.keybindings", "switch-panels", "['<Primary>Escape']")
    session.login()
    session.call("activateApp", TEXT_EDITOR)
    window = shown_window(session, TEXT_EDITOR, lambda w: True)
    checks.check("Text Editor opened a window", window is not None, str(window_summary(window)))
    if not window:
        session.logout()
        return {}

    def wait_keyboard(predicate):
        return wait_for(lambda: (lambda state: state if predicate(state) else None)(session.eval(TOP_BAR_KEYBOARD)), 5) or \
            session.eval(TOP_BAR_KEYBOARD)

    # The virtual keyboard sends the presses and releases at once, before GNOME Shell handles the binding.
    session.press("Escape", "Control_L")
    state = wait_keyboard(lambda k: k["inTopBar"] and k["window"] is None)
    checks.check("a quick Ctrl+Esc while Text Editor has the focus gives the keyboard to the top bar",
                 state["inTopBar"] and state["window"] is None, str(state))
    session.press("Escape", "Control_L")
    state = wait_keyboard(lambda k: k["window"] == window["title"])
    checks.check("a second quick Ctrl+Esc gives the focus back to the window", state["window"] == window["title"],
                 str(state))
    session.logout()
    return {}


@test
def portal_after_logout(session, checks, out_dir):
    """The GTK backend of xdg-desktop-portal, which xdg-desktop-portal starts through D-Bus activation, is not started
    once the session ended, so an activation which waited in systemd's queue while the session stopped leaves no
    failed unit."""
    session.login()
    session.logout()
    activation = subprocess.run(["busctl", "--user", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                 "StartServiceByName", "su", "org.freedesktop.impl.portal.desktop.gtk", "0"],
                                capture_output=True, text=True, timeout=60)

    def state():
        result = subprocess.run(["systemctl", "--user", "show", "--property=ActiveState", "--value", "xdg-desktop-portal-gtk.service"],
                                capture_output=True, text=True)
        value = result.stdout.strip()
        return value if value not in ("activating", "deactivating") else None

    final = wait_for(state, 10)
    checks.check("the GTK portal backend is not started once the session ended", final == "inactive",
                 f"state {final}, activation: {(activation.stdout or activation.stderr).strip()}")
    return {"state": final, "activation": (activation.stdout or activation.stderr).strip()}


GLOBAL_MENU = "global-menu@mitar.tnode.com"
SIGNAL = "signal-desktop"


def menu_registrations(session):
    """Returns the registrations global-menu-registrar holds, as (sender, process ID, window ID, object path), or None
    when it does not answer."""
    try:
        reply = session.bus.call_sync("local.GlobalMenuRegistrar", "/local/GlobalMenuRegistrar", "local.GlobalMenuRegistrar",
                                      "ListRegistrations", None, GLib.VariantType("(a(suuo))"), Gio.DBusCallFlags.NONE, 5000,
                                      None)
    except GLib.Error:
        return None
    return reply.unpack()[0]


def menu_titles(session, sender, path):
    """Returns the labels of the top-level items of a com.canonical.dbusmenu menu, or the error as a string."""
    try:
        reply = session.bus.call_sync(sender, path, "com.canonical.dbusmenu", "GetLayout", GLib.Variant("(iias)", (0, 1, [])),
                                      GLib.VariantType("(u(ia{sv}av))"), Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error as error:
        return str(error)
    _revision, (_id, _properties, children) = reply.unpack()
    return [properties.get("label") for _child_id, properties, _children in children]


def exported_menu(session, properties=()):
    """Returns the menu which the global menu shows, read from the application over com.canonical.dbusmenu, as the bus
    name and object path of the menu and its root item, (id, properties, children), with the given properties of each
    item or with all of them when none are given, or None."""
    menu = session.eval(f"""(() => {{
        const model = Main.extensionManager.lookup('{GLOBAL_MENU}')?.stateObj?._menuBar?._model;
        return model?._busName ? [model._busName, model._path] : null;
    }})()""")
    if not menu:
        return None
    try:
        reply = session.bus.call_sync(menu[0], menu[1], "com.canonical.dbusmenu", "GetLayout",
                                      GLib.Variant("(iias)", (0, -1, list(properties))),
                                      GLib.VariantType("(u(ia{sv}av))"), Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error:
        return None
    return menu[0], menu[1], reply.unpack()[1]


def exported_items(root):
    """Returns the visible items of an exported menu, see exported_menu(), as (path, id, properties), with path the
    labels of the menus which lead to the item and of the item itself. A dbusmenu label marks its mnemonic with an
    underscore and doubles the other underscores, so the labels of the path are without underscores."""
    items = []

    def walk(node, path):
        for child in node[2]:
            item_id, properties, _children = child
            if not properties.get("visible", True):
                continue
            item_path = (*path, properties.get("label", "").replace("_", ""))
            items.append((item_path, item_id, properties))
            walk(child, item_path)
    walk(root, ())
    return items


def exported_snapshot(session):
    """Returns the menu which the global menu shows, see exported_menu(), as a dict with the bus name and object path of
    the menu, "menu", and its visible items, "items", see exported_items(), or None."""
    menu = exported_menu(session)
    return {"menu": menu[:2], "items": exported_items(menu[2])} if menu else None


def snapshot_properties(snapshot):
    """Returns the properties of the items of a snapshot of exported_snapshot() by their paths."""
    return {path: properties for path, _id, properties in (snapshot or {}).get("items", [])}


def placeholder_items(snapshot):
    """Returns the paths of the items of a snapshot of exported_snapshot() which have no property at all, as the
    placeholder item has which Gecko puts into an empty submenu without the fix of Mozilla bug 2013119. Every other item
    has a label or a type."""
    return [path for path, _id, properties in (snapshot or {}).get("items", []) if not properties]


def disabled_submenus(snapshot, paths):
    """Returns whether a snapshot of exported_snapshot() has a disabled submenu at each of the paths."""
    items = snapshot_properties(snapshot)
    return all(items.get(path, {}).get("enabled") is False and items[path].get("children-display") == "submenu"
               for path in paths)


def submenus_without_placeholders(snapshot, paths):
    """Returns whether a snapshot of exported_snapshot() has a submenu at each of the paths and no placeholder item."""
    items = snapshot_properties(snapshot)
    return bool(items) and not placeholder_items(snapshot) and all(
        items.get(path, {}).get("children-display") == "submenu" for path in paths)


def toggle_marks(session, menus, expected, read_window=None):
    """Reads the marks of the check and radio items with the labels of expected, {label: checked}, in the menu of the
    global menu at the path menus, as {"window": marks, "exported": marks, "shown": marks}: the marks of the elements in
    the application's window, which read_window returns, when it is given, the marks which the application exports, read
    before the menu opens, as an application can export its menu anew when one of its menus opens, and the marks which
    the open menu shows. Waits for the marks of each to be the expected ones, and closes the menu."""
    def exported():
        items = snapshot_properties(exported_snapshot(session))
        return {label: items.get((*menus, label), {}).get("toggle-state") for label in expected}

    def shown(state):
        items = state["items"] if len(menus) == 1 else open_submenu_items(state["items"], menus[-1])
        return {item_label(item): item.startswith("[x] ") for item in items or []
                if isinstance(item, str) and item_label(item) in expected}

    found = {}
    if read_window:
        wait_for(lambda: read_window() == expected, 5)
        found["window"] = read_window()
    wait_for(lambda: exported() == expected, 3)
    found["exported"] = exported()
    click_path(session, menus)
    found["shown"] = shown(wait_menu(session, lambda s: shown(s) == expected, 5))
    close_menus(session)
    return found


def toggled(steps):
    """Returns whether each of steps, (expected, found) with found from toggle_marks(), found the expected marks."""
    return bool(steps) and all(marks == expected for expected, found in steps for marks in found.values())


def exported_shortcut(session, path):
    """Returns the shortcut which the application exports for the item of the global menu at the path, as the set of its
    modifiers and its key in lower case, an empty set for an item without a shortcut, or None without such an item."""
    properties = snapshot_properties(exported_snapshot(session)).get(tuple(path))
    if properties is None:
        return None
    # The property is a list of shortcuts, each a list of modifiers followed by the name of the key.
    return {name.lower() for keys in properties.get("shortcut", []) for name in keys}


def wait_shortcut(session, path, expected):
    """Waits until the application exports the expected shortcut for an item, and returns the one it exports, see
    exported_shortcut(). No menu may open meanwhile, as an application can export its menu anew then."""
    wait_for(lambda: exported_shortcut(session, path) == expected, 5)
    return exported_shortcut(session, path)


def changed_ids(start, end, menus):
    """Compares the IDs of the labeled items of the given top-level menus in two snapshots of exported_snapshot(), and
    returns how many items both have and the paths of those whose ID differs, or None when the snapshots are not of the
    same menu."""
    if not start or not end or start["menu"] != end["menu"]:
        return None
    before, after = ({path: item_id for path, item_id, _properties in snapshot["items"] if path[0] in menus and all(path)}
                     for snapshot in (start, end))
    common = [path for path in before if path in after]
    return len(common), [" > ".join(path) for path in common if before[path] != after[path]]


def kept_ids(start, end, menus, minimum=30):
    """Returns whether at least minimum labeled items of the given top-level menus are in both snapshots of
    exported_snapshot(), each with the same ID, see changed_ids()."""
    compared = changed_ids(start, end, menus)
    return bool(compared) and compared[0] >= minimum and not compared[1]


def menu_item_icon(session, label):
    """Returns the icon-data of the item with the given label in the menu which the global menu shows, read from the
    application over com.canonical.dbusmenu, or None. Labels are compared without underscores, see exported_items()."""
    menu = exported_menu(session, ["label", "icon-data"])
    if not menu:
        return None

    def find(node):
        _id, properties, children = node
        if properties.get("label", "").replace("_", "") == label.replace("_", "") and properties.get("icon-data"):
            return bytes(properties["icon-data"])
        return next(filter(None, map(find, children)), None)
    return find(menu[2])


def processes_of(name):
    """Returns the IDs of the processes of the user whose executable has the given file name."""
    pids = set()
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if pathlib.Path(os.readlink(entry / "exe")).name == name:
                pids.add(int(entry.name))
        except OSError:
            pass
    return pids


@test
def global_menu_login(session, checks, out_dir):
    """An Electron application started at login exports its menu. Electron registers its menu with
    com.canonical.AppMenu.Registrar only when the name has an owner at the moment it sets the menu, and GNOME Shell enables
    extensions only after the applications started at login run, so global-menu-registrar.service owns the name from
    before they start, for a user who enabled global-menu@mitar.tnode.com. Signal is the Electron application, natively on
    Wayland, as GNOME starts it."""
    home = pathlib.Path.home()
    write_desktop_file(home / ".config/autostart", "signal-autostart", "Signal", f"exec {SIGNAL} --ozone-platform=wayland")
    session.enable_extensions(GLOBAL_MENU)

    session.login()
    registrations = wait_for(lambda: [r for r in menu_registrations(session) or [] if r[1] in processes_of(SIGNAL)], 60)
    checks.check("Signal started at login registered its menu", bool(registrations), str(menu_registrations(session)))
    # Electron sets a default menu when it starts, File, Edit, View and Window, which Signal replaces a moment later with
    # its own, whose titles have mnemonics, _File, _Edit, _View, _Window and _Help.
    signal_menu = ["_File", "_Edit", "_View", "_Window", "_Help"]

    def titles_now():
        current = [r for r in menu_registrations(session) or [] if r[1] in processes_of(SIGNAL)]
        return menu_titles(session, current[-1][0], current[-1][3]) if current else None

    titles = wait_for(lambda: (lambda t: t if t == signal_menu else None)(titles_now()), 30) or titles_now()
    checks.check("Signal exports its own menu", titles == signal_menu, str(titles))
    session.logout()
    return {"registrations": registrations, "titles": titles}


APPS_DIR = REPO_DIR / "tests/session/apps"


# The extensions which change the top bar on the configured desktop, which prepare-container.sh installs, by their
# UUID, with the name of their settings in gnome-extensions/ and under /org/gnome/shell/extensions/, in the order the
# desktop enables them.
TOP_BAR_EXTENSIONS = {"just-perfection-desktop@just-perfection": "just-perfection",
                      "vertical-workspaces@G-dH.github.com": "vertical-workspaces"}


def install_top_bar_extensions(session):
    """Enables Just Perfection and V-Shell with this repository's settings at the next login, as the configured desktop
    has them."""
    for name in TOP_BAR_EXTENSIONS.values():
        with open(REPO_DIR / "gnome-extensions" / f"{name}.dconf") as settings:
            subprocess.run(["dconf", "load", f"/org/gnome/shell/extensions/{name}/"], stdin=settings, check=True)
    session.enable_extensions(*TOP_BAR_EXTENSIONS)
    # The virtual pointer's first move into the top bar would otherwise open the overview through the hot corner. V-Shell
    # sets enable-hot-corners from its own setting whenever it enables, so the hot corner is turned off there too.
    session.gsettings("org.gnome.desktop.interface", "enable-hot-corners", "false")
    subprocess.run(["dconf", "write", "/org/gnome/shell/extensions/vertical-workspaces/hot-corner-action", "0"], check=True)


def install_global_menu(session):
    """Installs global-menu@mitar.tnode.com for the test user and enables it at the next login, after Just Perfection
    and V-Shell with this repository's settings, as the configured desktop has them, which shows the clock at the far
    right of the top bar."""
    extensions = pathlib.Path.home() / ".local/share/gnome-shell/extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(extensions / GLOBAL_MENU, ignore_errors=True)
    shutil.copytree(REPO_DIR / "gnome-extensions" / GLOBAL_MENU, extensions / GLOBAL_MENU)
    install_top_bar_extensions(session)
    session.enable_extensions(GLOBAL_MENU)


def menu_state(session):
    return session.call("globalMenu")


def wait_menu(session, predicate, timeout=10):
    """Waits until the state of the global menu satisfies predicate, and returns that state, or the last one."""
    return wait_for(lambda: (lambda state: state if predicate(state) else None)(menu_state(session)), timeout) \
        or menu_state(session)


def close_menus(session):
    """Presses Escape until no menu of the global menu is open and no title is selected, as Escape closes one level at a
    time, an open submenu, a menu or a selected title, and returns the state then."""
    state = menu_state(session)
    for _ in range(4):
        if state["open"] is None and state["selected"] is None:
            break
        session.press("Escape")
        before = [state[k] for k in ("open", "selected", "focus", "items")]
        state = wait_menu(session, lambda s, before=before: [s[k] for k in ("open", "selected", "focus", "items")] != before, 2)
    return state


def item_label(item):
    """Returns the label of an item as globalMenu() describes it, without its marks."""
    if isinstance(item, dict):
        return item["label"]
    return item.removeprefix("[x] ").removesuffix(" (disabled)")


def read_events(path):
    """Returns the events a test application logged, see apps/menuapp.py."""
    try:
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except FileNotFoundError:
        return []


def submenu_open(items, label):
    """Returns whether the submenu with the given label is open among items as globalMenu() describes them, also
    inside open submenus."""
    for item in items or []:
        if isinstance(item, dict):
            if item["label"] == label and item["open"]:
                return True
            if item["open"] and submenu_open(item["items"], label):
                return True
    return False


def open_submenu_items(items, label):
    """Returns the items of the open submenu with the given label among items as globalMenu() describes them, also inside
    open submenus, or None when no such submenu is open."""
    for item in items or []:
        if isinstance(item, dict) and item["open"]:
            found = item["items"] if item["label"] == label else open_submenu_items(item["items"], label)
            if found is not None:
                return found
    return None


# The label of the overflow button of the global menu, which has the menus which do not fit into the top bar.
OVERFLOW = "\u00bb"


def menu_open(state, title):
    """Returns whether the menu with the given title is open, also as a submenu of the overflow button."""
    return state["open"] == title or (state["open"] == OVERFLOW and submenu_open(state["items"], title))


def click_path(session, path):
    """Clicks the titles and items of the global menu along path, such as ("View", "Zoom", "Zoom In"), waiting after each
    click until the menu or submenu it opens is open. A title or submenu which did not open is clicked once more: an
    application can change its menu while it is open, as Visual Studio Code does, which the test cannot wait for. The
    title is clicked once the top bar shows it, as the menu of a new window comes a moment after the window."""
    wait_menu(session, lambda state: path[0] in state["titles"], 30)
    for attempt in range(2):
        session.call("clickGlobalMenu", path[0])
        if menu_open(wait_menu(session, lambda state: menu_open(state, path[0]), 5), path[0]):
            break
        if attempt:
            raise RuntimeError(f"{path[0]} did not open: {global_menu_internals(session)}")
    for i, label in enumerate(path[1:], start=1):
        last = i == len(path) - 1
        for _ in range(2):
            session.call("clickGlobalMenuItem", label)
            if last or submenu_open(wait_menu(session, lambda state: submenu_open(state["items"], label), 5)["items"],
                                    label):
                break
        time.sleep(0.5)


def check_menu_titles(session, checks, name, titles, timeout=30):
    """Checks that the global menu shows the application's name followed by the given titles, or by File and at least
    one more menu when titles is None, and returns the titles of the menus."""
    expected = (lambda found: found == titles) if titles else (lambda found: len(found) >= 2 and found[0] == "File")
    state = wait_menu(session, lambda s: expected(s["titles"][1:]), timeout)
    checks.check(f"{name}: the top bar shows the application's name followed by its menus {titles or 'File, ...'}",
                 state["shown"] and expected(state["titles"][1:]) and state["titles"][0] != "", str(state))
    return state["titles"][1:]


def global_menu_internals(session):
    """Returns what the global menu extension holds, for the details of a failed check: its state and error as GNOME
    Shell has them (state 1 is active and 2 inactive), the extensions GNOME Shell considers enabled, whether its menu
    bar is in the left box of the top bar, its grabbed keys, GNOME Shell's action mode, the focused window, and the items
    of the first menu."""
    return session.eval(f"""(() => {{
        const record = Main.extensionManager.lookup('{GLOBAL_MENU}');
        const extension = record?.stateObj;
        const bar = extension?._menuBar;
        const first = bar?._buttons[0];
        return {{
            state: record?.state ?? null,
            error: record?.error || null,
            enabledExtensions: Main.extensionManager._enabledExtensions ?? null,
            barInLeftBox: bar ? bar._box.get_parent() === Main.panel._leftBox : null,
            grabs: extension?._keyboard
                ? [...extension._keyboard._grabs.keys()].map(a => imports.gi.Meta.external_binding_name_for_action(a))
                : null,
            actionMode: Main.actionMode,
            focusWindow: global.display.focus_window?.title ?? null,
            firstItems: first?.menu._getMenuItems().length ?? null,
            focusOnOpen: bar?._focusOnOpen?.label.text ?? null,
            menus: bar?._buttons.map(b => [b.label.text, b.menu._getMenuItems().length, b.menu.isOpen]) ?? null,
            model: bar?._model?._topLevel?.().map(node => node.children?.length ?? null) ?? null,
        }};
    }})()""")


def check_menu_keys(session, checks, name, titles, mnemonic):
    """Checks the keys of the global menu. F10 and a tap of the left Alt open the menu of the application's name with
    the keyboard focus on its first item, and Right moves from it to the first menu. Alt with the mnemonic of the first
    menu opens that menu with the keyboard focus on its first item. Right and Left move to the next menu and back, and
    Escape closes the menu, which Left opened, at once. In the menu of the application's name, which F10 or the tap of
    Alt opened, Escape closes the menu and leaves the name selected, and a second Escape ends the selection. An
    application which exports no mnemonics has mnemonic None, and the keys are checked from the menu of the
    application's name."""
    first, second = titles[0], titles[1]
    app = menu_state(session)["titles"][0]
    # F10 and a tap of Alt open the menu of the title under the pointer.
    session.call("movePointerAway")

    def first_item(state):
        return next((item_label(i) for i in state["items"] or [] if i != "---"), None)

    for how, key in (("F10", "F10"), ("a tap of the left Alt", "Alt_L")):
        session.press(key)
        state = wait_menu(session, lambda s: s["open"] == app)
        checks.check(f"{name}: {how} opens the menu of the application's name with the keyboard focus on its first item",
                     state["open"] == app and state["focus"] == first_item(state),
                     str(state) if state["open"] == app else f"{state}, {global_menu_internals(session)}")
        session.press("Escape")
        state = wait_menu(session, lambda s: s["open"] is None and s["selected"] == app)
        checks.check(f"{name}: Escape closes the menu of the application's name, opened with {how}, and leaves the name "
                     "selected", state["open"] is None and state["selected"] == app, str(state))
        session.press("Escape")
        state = wait_menu(session, lambda s: s["selected"] is None)
        checks.check(f"{name}: a second Escape ends the selection", state["selected"] is None, str(state))

    session.press("Alt_L")
    wait_menu(session, lambda s: s["open"] == app)
    session.press("Right")
    state = wait_menu(session, lambda s: s["open"] == first)
    checks.check(f"{name}: Right moves from the menu of the application's name to {first}", state["open"] == first,
                 str(state) if state["open"] == first else f"{state}, {global_menu_internals(session)}")
    if mnemonic:
        close_menus(session)
        session.press(mnemonic, "Alt_L")
        state = wait_menu(session, lambda s: s["open"] == first)
        checks.check(f"{name}: Alt+{mnemonic.upper()} opens {first} with the keyboard focus on its first item",
                     state["open"] == first and state["focus"] == first_item(state), str(state))
        # Right on a submenu, as LibreOffice's first item New is, opens the submenu, so the focus moves on to an item.
        submenus = {i["label"] for i in state["items"] or [] if isinstance(i, dict)}
        for _ in range(5):
            if state["focus"] not in submenus:
                break
            session.press("Down")
            state = wait_menu(session, lambda s, focus=state["focus"]: s["focus"] != focus, 2)
    session.press("Right")
    state = wait_menu(session, lambda s: s["open"] == second)
    checks.check(f"{name}: Right moves to {second}", state["open"] == second, str(state))
    session.press("Left")
    state = wait_menu(session, lambda s: s["open"] == first)
    checks.check(f"{name}: Left moves back to {first}", state["open"] == first, str(state))
    session.press("Escape")
    state = wait_menu(session, lambda s: s["open"] is None)
    time.sleep(0.5)
    state = menu_state(session)
    checks.check(f"{name}: Escape closes {first}, which Left opened without going into it, and leaves no title selected",
                 state["open"] is None and state["selected"] is None, str(state))

def menu_app(session, checks, out_dir, toolkit):
    """The test application apps/menuapp.py, whose menu bar the global menu shows instead of the window: the keys open
    its menus, its items act when clicked or chosen with the keyboard, also in a submenu, a checked item shows its mark,
    an item shows its icon, the labels of a menu with a check mark or an icon line up, and the window keeps its keyboard
    focus throughout."""
    install_global_menu(session)
    log = out_dir / f"menuapp-{toolkit}.log"
    session.login()
    session.call("spawnCommandLine", f"env QT_QPA_PLATFORM=wayland python3 {APPS_DIR}/menuapp.py {toolkit} {log}")
    title = f"menu-test-{toolkit}"
    window = shown_window(session, None, lambda w: w["title"] == title, 30)
    checks.check(f"{toolkit}: the window opened", bool(window), str(window_summary(window)))

    titles = ["File", "Edit", "View"]
    check_menu_titles(session, checks, toolkit, titles)
    hidden = wait_for(lambda: [e["value"] for e in read_events(log) if e["event"] == "menubar-hidden"], 10)
    checks.check(f"{toolkit}: the window hides its own menu bar", bool(hidden) and all(hidden), str(hidden))

    # Mutter reports the left Alt held on its own, with patches/mutter/watched-modifiers.patch.
    session.call("setKey", "Alt_L", True)
    held = wait_menu(session, lambda s: s["underlinedTitles"] == titles)
    session.call("setKey", "Shift_L", True)
    combined = wait_menu(session, lambda s: not s["underlinedTitles"])
    session.call("setKey", "Shift_L", False)
    session.call("setKey", "Alt_L", False)
    time.sleep(0.5)
    after = menu_state(session)
    checks.check(f"{toolkit}: while the left Alt is held, the titles underline the letters of their mnemonics",
                 held["underlinedTitles"] == titles and held["open"] is None, str(held))
    checks.check(f"{toolkit}: another key pressed with Alt hides the underlines, and its release opens no menu",
                 not combined["underlinedTitles"] and after["open"] is None and not after["underlinedTitles"],
                 str([combined, after]))
    check_menu_keys(session, checks, toolkit, titles, "f")

    # A letter which no item of the open menu has opens the menu with that mnemonic. The menu of the application's
    # name, which a tap of Alt opens, has no mnemonics, and File has no item with V.
    app = menu_state(session)["titles"][0]
    session.press("Alt_L")
    wait_menu(session, lambda s: s["open"] == app)
    session.press("e")
    state = wait_menu(session, lambda s: s["open"] == "Edit" and s["focus"] == "Copy")
    checks.check(f"{toolkit}: after a tap of Alt, E opens Edit with the keyboard focus on its first item",
                 state["open"] == "Edit" and state["focus"] == "Copy", str(state))
    close_menus(session)
    session.press("f", "Alt_L")
    wait_menu(session, lambda s: s["open"] == "File")
    session.press("v")
    state = wait_menu(session, lambda s: s["open"] == "View")
    checks.check(f"{toolkit}: in File, V opens View", state["open"] == "View", str(state))
    close_menus(session)
    # A tap of Alt in a menu which the mouse opened underlines the letters of the mnemonics and leaves the menu open,
    # and a second tap closes it.
    session.call("clickGlobalMenu", "Edit")
    wait_menu(session, lambda s: s["open"] == "Edit" and s["layout"])
    session.press("Alt_L")
    time.sleep(1)
    state = menu_state(session)
    checks.check(f"{toolkit}: a tap of Alt in Edit, which a click opened, leaves it open and underlines the letters of "
                 "the mnemonics", state["open"] == "Edit" and state["underlinedTitles"] == titles and
                 all(item["underlined"] for item in state["layout"] or []), str(state))
    session.press("Alt_L")
    state = wait_menu(session, lambda s: s["open"] is None)
    checks.check(f"{toolkit}: a second tap of Alt closes Edit", state["open"] is None, str(state))

    def activated():
        return [e["value"] for e in read_events(log) if e["event"] == "activate"]

    session.press("f", "Alt_L")
    state = wait_menu(session, lambda s: s["open"] == "File" and s["layout"] and all(i["underlined"] for i in s["layout"]))
    checks.check(f"{toolkit}: a menu opened with Alt+F underlines the letters of the mnemonics, in the titles too",
                 all(i["underlined"] for i in state["layout"] or []) and state["underlinedTitles"] == titles, str(state))
    session.press("Return")
    checks.check(f"{toolkit}: Return activates the item with the keyboard focus, New",
                 wait_for(lambda: "_New" in activated(), 5), str(activated()))
    session.call("clickGlobalMenu", "Edit")
    state = wait_menu(session, lambda s: s["open"] == "Edit" and s["layout"])
    checks.check(f"{toolkit}: a menu opened with a click underlines no letters",
                 not any(i["underlined"] for i in state["layout"] or []) and not state["underlinedTitles"], str(state))
    # No item has the keyboard focus, as the pointer rests on the title, so Space acts on the title, which stays
    # selected, and Space opens its menu again, as a click does.
    count = len(activated())
    session.press("space")
    after = wait_menu(session, lambda s: s["open"] is None and s["selected"] == "Edit")
    time.sleep(0.5)
    checks.check(f"{toolkit}: Space in a menu opened with a click, with no item focused, closes it, activates no item "
                 "and leaves its title selected", state["focus"] is None and after["open"] is None and
                 after["selected"] == "Edit" and len(activated()) == count, str([state, after, activated()]))
    session.press("space")
    state = wait_menu(session, lambda s: s["open"] == "Edit" and s["layout"])
    time.sleep(0.5)
    state = menu_state(session)
    checks.check(f"{toolkit}: Space on the selected Edit opens it again, with no item focused",
                 state["open"] == "Edit" and state["focus"] is None, str(state))
    session.press("space")
    state = wait_menu(session, lambda s: s["open"] is None and s["selected"] == "Edit")
    checks.check(f"{toolkit}: and Space closes it again", state["open"] is None and state["selected"] == "Edit",
                 str(state))
    session.press("space")
    wait_menu(session, lambda s: s["open"] == "Edit" and s["layout"])
    session.press("Escape")
    state = wait_menu(session, lambda s: s["open"] is None and s["selected"] == "Edit")
    checks.check(f"{toolkit}: Escape closes Edit, opened with Space, and leaves it selected, as Space does",
                 state["open"] is None and state["selected"] == "Edit", str(state))
    session.press("Right")
    state = wait_menu(session, lambda s: s["selected"] == "View")
    checks.check(f"{toolkit}: Right selects View", state["selected"] == "View" and state["open"] is None, str(state))
    session.press("Down")
    state = wait_menu(session, lambda s: s["open"] == "View" and s["focus"] == "Show Toolbar")
    checks.check(f"{toolkit}: Down opens View with the keyboard focus on its first item",
                 state["open"] == "View" and state["focus"] == "Show Toolbar", str(state))
    session.press("Escape")
    state = wait_menu(session, lambda s: s["open"] is None and s["selected"] == "View")
    checks.check(f"{toolkit}: Escape closes View and leaves it selected", state["open"] is None and
                 state["selected"] == "View", str(state))
    session.press("Escape")
    state = wait_menu(session, lambda s: s["selected"] is None)
    news = activated().count("_New")
    session.press("n", "Control_L")
    checks.check(f"{toolkit}: a second Escape ends the selection, and the keys reach the window again, Ctrl+N activating "
                 "New", state["selected"] is None and wait_for(lambda: activated().count("_New") > news, 5),
                 str([state, activated()]))

    def select_edit():
        session.call("clickGlobalMenu", "Edit")
        wait_menu(session, lambda s: s["open"] == "Edit" and s["layout"])
        session.press("space")
        return wait_menu(session, lambda s: s["open"] is None and s["selected"] == "Edit")

    # The other ends of the selection: a click on another title, which opens that menu, a click elsewhere, an item
    # chosen in the menu opened from the selected title, and another key, which reaches the window.
    select_edit()
    session.call("clickGlobalMenu", "File")
    state = wait_menu(session, lambda s: s["open"] == "File")
    checks.check(f"{toolkit}: with Edit selected, a click on File ends the selection and opens File",
                 state["open"] == "File" and state["selected"] is None, str(state))
    close_menus(session)
    select_edit()
    session.call("clickAway")
    state = wait_menu(session, lambda s: s["selected"] is None)
    checks.check(f"{toolkit}: with Edit selected, a click elsewhere ends the selection",
                 state["selected"] is None and state["open"] is None, str(state))
    select_edit()
    session.press("space")
    wait_menu(session, lambda s: s["open"] == "Edit" and s["layout"])
    copies = activated().count("_Copy")
    session.call("clickGlobalMenuItem", "Copy")
    state = wait_menu(session, lambda s: s["open"] is None and s["selected"] is None)
    checks.check(f"{toolkit}: Copy clicked in Edit, opened from the selected title, ends the selection",
                 state["selected"] is None and wait_for(lambda: activated().count("_Copy") > copies, 5), str(state))
    select_edit()
    session.press("x")
    state = wait_menu(session, lambda s: s["selected"] is None)

    # Qt logs no text of its text field.
    def typed():
        return toolkit == "qt" or any(e["event"] == "text" and "x" in e["value"] for e in read_events(log))

    checks.check(f"{toolkit}: with Edit selected, X ends the selection and reaches the window"
                 f"{'' if toolkit == 'qt' else ', whose text field receives it'}",
                 state["selected"] is None and wait_for(typed, 5), str([state, read_events(log)[-3:]]))

    # Escape closes one level at a time: the submenu Zoom, opened with the keyboard, then View, whose title stays
    # selected, and then the selection.
    session.press("v", "Alt_L")
    wait_menu(session, lambda s: s["open"] == "View" and s["focus"] == "Show Toolbar")
    session.press("z")
    wait_menu(session, lambda s: submenu_open(s["items"], "Zoom") and s["focus"] == "Zoom In")
    session.press("Escape")
    state = wait_menu(session, lambda s: s["open"] == "View" and not submenu_open(s["items"], "Zoom"))
    checks.check(f"{toolkit}: Escape in the submenu Zoom of View closes only Zoom, with the keyboard focus back on Zoom",
                 state["open"] == "View" and not submenu_open(state["items"], "Zoom") and state["focus"] == "Zoom",
                 str(state))
    session.press("Escape")
    state = wait_menu(session, lambda s: s["open"] is None and s["selected"] == "View")
    checks.check(f"{toolkit}: a second Escape closes View and leaves it selected",
                 state["open"] is None and state["selected"] == "View", str(state))
    session.press("Escape")
    state = wait_menu(session, lambda s: s["selected"] is None)
    checks.check(f"{toolkit}: a third Escape ends the selection", state["selected"] is None, str(state))
    # The pointer opened Edit and the keyboard was not used in it, so Escape closes it with everything else.
    session.call("clickGlobalMenu", "Edit")
    wait_menu(session, lambda s: s["open"] == "Edit" and s["layout"])
    session.press("Escape")
    wait_menu(session, lambda s: s["open"] is None)
    time.sleep(0.5)
    state = menu_state(session)
    checks.check(f"{toolkit}: Escape closes Edit, which a click opened, and leaves no title selected",
                 state["open"] is None and state["selected"] is None, str(state))

    # F10 and a tap of Alt open the menu of the title under the pointer, also when the pointer rests there after its
    # menu closed.
    session.press("F10")
    state = wait_menu(session, lambda s: s["open"] == "Edit" and s["focus"] == "Copy")
    checks.check(f"{toolkit}: with the pointer resting on Edit, F10 opens Edit with the keyboard focus on its first item",
                 state["open"] == "Edit" and state["focus"] == "Copy", str(state))
    close_menus(session)
    session.call("hoverTopBar", "View")
    session.press("Alt_L")
    state = wait_menu(session, lambda s: s["open"] == "View" and s["focus"] == "Show Toolbar")
    checks.check(f"{toolkit}: with the pointer on View, a tap of Alt opens View with the keyboard focus on its first item",
                 state["open"] == "View" and state["focus"] == "Show Toolbar", str(state))
    close_menus(session)
    session.call("movePointerAway")
    click_path(session, ["Edit", "Paste"])
    checks.check(f"{toolkit}: clicking Edit, Paste activates Paste", wait_for(lambda: "_Paste" in activated(), 5),
                 str(activated()))
    # A menu which opens under the pointer gives the item there the keyboard focus.
    session.call("movePointerAway")
    session.press("e", "Alt_L")
    wait_menu(session, lambda s: s["open"] == "Edit")
    time.sleep(0.5)
    before = menu_state(session)["focus"]
    session.press("p")
    first = wait_menu(session, lambda s: s["focus"] != before)["focus"]
    session.press("p")
    second = wait_menu(session, lambda s: s["focus"] != first)["focus"]
    checks.check(f"{toolkit}: in Edit, P moves the keyboard focus between Paste and Preferences, which share it",
                 {first, second} == {"Paste", "Preferences"} and "_Preferences" not in activated(),
                 str((before, first, second)))
    close_menus(session)
    session.press("v", "Alt_L")
    wait_menu(session, lambda s: s["open"] == "View")
    session.press("z")
    state = wait_menu(session, lambda s: submenu_open(s["items"], "Zoom") and s["focus"] == "Zoom In")
    checks.check(f"{toolkit}: in View, Z opens the submenu Zoom with the keyboard focus on Zoom In",
                 submenu_open(state["items"], "Zoom") and state["focus"] == "Zoom In", str(state))
    session.press("o")
    checks.check(f"{toolkit}: then O activates Zoom Out", wait_for(lambda: "Zoom _Out" in activated(), 5),
                 str(activated()))
    click_path(session, ["View", "Zoom", "Zoom In"])
    checks.check(f"{toolkit}: clicking View, Zoom, Zoom In activates the item of the submenu",
                 wait_for(lambda: "Zoom _In" in activated(), 5), str(activated()))
    # A submenu in a submenu leaves the submenu around it open.
    click_path(session, ["View", "Zoom", "Zoom Presets"])
    state = wait_menu(session, lambda s: submenu_open(s["items"], "Zoom Presets"), 5)
    checks.check(f"{toolkit}: clicking Zoom Presets in View, Zoom opens it in Zoom, which stays open",
                 submenu_open(state["items"], "Zoom") and submenu_open(state["items"], "Zoom Presets"), str(state))
    session.call("clickGlobalMenuItem", "Half Size")
    checks.check(f"{toolkit}: clicking Half Size in Zoom Presets activates the item of the inner submenu",
                 wait_for(lambda: "_Half Size" in activated(), 5), str(activated()))
    # The keys reach it as well: P in Zoom opens Zoom Presets, and Escape there closes only Zoom Presets.
    close_menus(session)
    session.press("v", "Alt_L")
    wait_menu(session, lambda s: s["open"] == "View")
    session.press("z")
    wait_menu(session, lambda s: submenu_open(s["items"], "Zoom") and s["focus"] == "Zoom In")
    session.press("p")
    state = wait_menu(session, lambda s: submenu_open(s["items"], "Zoom Presets") and s["focus"] == "Half Size")
    checks.check(f"{toolkit}: in Zoom, P opens Zoom Presets inside Zoom with the keyboard focus on Half Size",
                 submenu_open(state["items"], "Zoom Presets") and state["focus"] == "Half Size", str(state))
    session.press("Escape")
    state = wait_menu(session, lambda s: submenu_open(s["items"], "Zoom") and
                      not submenu_open(s["items"], "Zoom Presets") and s["focus"] == "Zoom Presets")
    checks.check(f"{toolkit}: Escape in Zoom Presets closes only Zoom Presets, with the keyboard focus back on it",
                 submenu_open(state["items"], "Zoom") and not submenu_open(state["items"], "Zoom Presets") and
                 state["focus"] == "Zoom Presets", str(state))
    close_menus(session)
    click_path(session, ["View", "Show Toolbar"])
    checks.check(f"{toolkit}: clicking View, Show Toolbar activates it", wait_for(lambda: "Show _Toolbar" in activated(), 5),
                 str(activated()))
    session.call("clickGlobalMenu", "View")
    state = wait_menu(session, lambda s: s["open"] == "View" and "[x] Show Toolbar" in (s["items"] or []) and
                      all(item["x"] is not None for item in s["layout"] or []))
    checks.check(f"{toolkit}: Show Toolbar shows its check mark", "[x] Show Toolbar" in (state["items"] or []), str(state))
    starts = {item["x"] for item in state["layout"] or []}
    checks.check(f"{toolkit}: in View, Zoom has the space of a check mark too, so the labels line up",
                 len(state["layout"] or []) == 2 and len(starts) == 1, str(state["layout"]))
    close_menus(session)
    session.call("clickGlobalMenu", "File")
    state = wait_menu(session, lambda s: s["open"] == "File" and s["layout"] and
                      all(item["x"] is not None for item in s["layout"]))
    layout = {item["label"]: item for item in state["layout"] or []}
    checks.check(f"{toolkit}: Open shows its icon, and New has the space of an icon, so the labels line up",
                 layout.get("Open", {}).get("icon") is True and layout.get("New", {}).get("icon") is False and
                 len({item["x"] for item in layout.values()}) == 1, str(state["layout"]))
    # GNOME Shell places a menu wider than the monitor partly left of it, so the label of Long ends with an ellipsis.
    monitor = session.eval("(() => { const m = Main.layoutManager.primaryMonitor; return {x: m.x, width: m.width}; })()")
    bounds = state["bounds"] or {}
    checks.check(f"{toolkit}: File, with the label of Long wider than the monitor, lies within the monitor",
                 bool(bounds) and bounds["x"] >= monitor["x"] and
                 bounds["x"] + bounds["width"] <= monitor["x"] + monitor["width"], str([bounds, monitor]))
    # A shortcut of the window, with patches/mutter/forward-key-event.patch, acts as if the menu were not open.
    news = activated().count("_New")
    session.press("n", "Control_L")
    state = wait_menu(session, lambda s: s["open"] is None)
    checks.check(f"{toolkit}: Ctrl+N, the shortcut of New, closes the open menu and activates New in the window",
                 state["open"] is None and wait_for(lambda: activated().count("_New") > news, 5),
                 str([state, activated()]))
    session.call("clickGlobalMenu", "Edit")
    wait_menu(session, lambda s: s["open"] == "Edit")
    pastes = activated().count("_Paste")
    session.press("Insert", "Shift_L")
    state = wait_menu(session, lambda s: s["open"] is None)

    # Qt gives Shift+Insert to the focused text field, as its own paste, and not to the shortcut of Paste.
    def pasted():
        if toolkit == "qt":
            return any(e["event"] == "key" and e["value"] == "Shift+Insert" for e in read_events(log))
        return activated().count("_Paste") > pastes

    checks.check(f"{toolkit}: Shift+Insert closes the open menu and reaches the window, "
                 f"{'its text field' if toolkit == 'qt' else 'which activates Paste'}",
                 state["open"] is None and wait_for(pasted, 5), str([state, read_events(log)[-5:]]))

    events = read_events(log)
    lost = [e for e in events if e["event"] in ("active", "focus") and e["value"] is False]
    checks.check(f"{toolkit}: the window never lost its active state or its keyboard focus", not lost, str(events))

    # The window loses its keyboard focus from here on, while menus of GNOME Shell are open. Left in the menu of the
    # application's name moves onto the Activities button, which closes the menu and leaves the keyboard in the top bar
    # there, see TopBarFocus, and Right moves back to the name, which underlines the letters of the mnemonics, as the
    # keyboard focus is on a title. Right in View, the last menu, opens the next menu of the top bar, and Left opens View
    # again from the keyboard, so it underlines the letters at once. A tap of Alt opens the menu of the title under the
    # pointer, so the pointer moves away first.
    app = menu_state(session)["titles"][0]
    session.call("movePointerAway")
    session.press("Alt_L")
    wait_menu(session, lambda s: s["open"] == app)
    session.press("Left")
    left = wait_menu(session, lambda s: s["open"] is None)
    session.press("Right")
    state = wait_menu(session, lambda s: s["selected"] == app and s["underlinedTitles"] == titles, 3)
    checks.check(f"{toolkit}: Left from the menu of the application's name closes it, and Right back moves the keyboard "
                 "focus to the name, with the letters of the mnemonics underlined", left["open"] is None and
                 state["open"] is None and state["selected"] == app and state["underlinedTitles"] == titles,
                 str([left, state]))
    close_menus(session)
    session.press("v", "Alt_L")
    wait_menu(session, lambda s: s["open"] == "View")
    session.press("Right")
    right = wait_menu(session, lambda s: s["open"] is None)
    others = session.call("openTopBarMenus")
    session.press("Left")
    state = wait_menu(session, lambda s: s["open"] == "View" and s["underlinedTitles"] == titles, 3)
    checks.check(f"{toolkit}: Right from View into the next menu of the top bar and Left back open View again with the "
                 "letters of the mnemonics underlined", right["open"] is None and state["open"] == "View" and
                 state["underlinedTitles"] == titles, str([others, right, state]))
    close_menus(session)
    session.logout()
    return {"events": events}


@test
def global_menu_gtk3(session, checks, out_dir):
    """The global menu with a GTK 3 window, which GTK exports through gtk_shell1, see menu_app()."""
    return menu_app(session, checks, out_dir, "gtk3")


@test
def global_menu_gtk4(session, checks, out_dir):
    """The global menu with a GTK 4 window, which GTK exports through gtk_shell1, see menu_app()."""
    return menu_app(session, checks, out_dir, "gtk4")


@test
def global_menu_qt(session, checks, out_dir):
    """The global menu with a Qt 6 window, which Qt exports over com.canonical.dbusmenu and names with
    org_kde_kwin_appmenu, see menu_app()."""
    return menu_app(session, checks, out_dir, "qt")


def cjk_count(text):
    """Returns how many CJK ideographs text has, the characters an input method for Chinese composes."""
    return sum(1 for char in text if "\u4e00" <= char <= "\u9fff")


@test
def global_menu_input_method(session, checks, out_dir):
    """With an input method which composes text, IBus with its Pinyin engine, the keys pressed in an open menu of the
    global menu reach the menu. Mutter gives every key to the input method first, so the input method would otherwise
    compose them into the text field of the window, which keeps its keyboard focus while the menu is open:
    patches/mutter/keep-keyboard-focus.patch moves the focus of the input method away from the window meanwhile. The
    GTK 4 window of apps/menuapp.py uses the input method through mutter, as GTK does on Wayland."""
    session.gsettings("org.gnome.desktop.input-sources", "sources", "[('ibus', 'libpinyin')]")
    install_global_menu(session)
    log = out_dir / "menuapp-gtk4.log"
    session.login()
    session.call("spawnCommandLine", f"env GTK_IM_MODULE=wayland python3 {APPS_DIR}/menuapp.py gtk4 {log}")
    window = shown_window(session, None, lambda w: w["title"] == "menu-test-gtk4", 30)
    checks.check("the window opened", bool(window), str(window_summary(window)))
    if not window:
        return {}
    check_menu_titles(session, checks, "gtk4", ["File", "Edit", "View"])

    def text():
        return next((e["value"] for e in reversed(read_events(log)) if e["event"] == "text"), "")

    # The text field of the window receives the focus of the input method a moment after the window opens. A key typed
    # before reaches the window unchanged, and IBus then received the following keys of the field without composing
    # anything from them.
    checks.check("the text field of the window has the focus of the input method",
                 wait_for(lambda: session.call("inputMethodFocused"), 30))
    # The input method takes some time to start with the session.
    composed = wait_for(lambda: (session.type_text("ni "), wait_for(lambda: cjk_count(text()) > 0, 3))[1] and text(), 30)
    checks.check("the input method composes text in the window: n, i and Space commit a Chinese character",
                 bool(composed) and cjk_count(composed) > 0, repr(text()))
    if not composed:
        session.logout()
        return {"events": read_events(log)}

    session.call("clickGlobalMenu", "Edit")
    before = wait_menu(session, lambda s: s["open"] == "Edit" and s["items"])["focus"]
    session.press("p")
    state = wait_menu(session, lambda s: s["focus"] in ("Paste", "Preferences"))
    checks.check("P in the open menu Edit reaches the menu, which moves the keyboard focus to Paste",
                 state["focus"] in ("Paste", "Preferences"), str([before, state]))
    # The input method would also receive Escape, on which it drops what it composed. The first Escape closes the menu,
    # in which the keyboard moved the focus, to its title, and the second ends the selection of the title.
    session.press("Escape")
    wait_menu(session, lambda s: s["open"] is None and s["selected"] == "Edit")
    session.press("Escape")
    closed = wait_menu(session, lambda s: s["open"] is None and s["selected"] is None)
    session.press("space")
    wait_for(lambda: text() != composed, 5)
    checks.check("Escape closes the menu, a second one ends the selection of its title, and Space after them reaches the "
                 "text field as a space, nothing composed of P", closed["open"] is None and closed["selected"] is None and
                 text() == composed + " ", repr([closed["open"], closed["selected"], composed, text()]))
    session.logout()
    return {"events": read_events(log)}


@test
def global_menu_date_menu(session, checks, out_dir):
    """The pointer moved from an open menu of the global menu onto the clock opens the date menu, and moved back opens
    the menu of the global menu again, as GNOME Shell switches between the menus of the top bar. The window keeps its
    keyboard focus while the menu of the global menu is open, and loses it while the date menu is open, as with any
    other menu of GNOME Shell. GNOME Shell holds its grab throughout and only the actor of the grab changes, so
    patches/mutter/keep-keyboard-focus.patch decides again whether the window keeps its focus whenever that actor
    changes. The window is the GTK 4 window of apps/menuapp.py, which logs the focus of its text field."""
    install_global_menu(session)
    log = out_dir / "menuapp-gtk4.log"
    session.login()
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/menuapp.py gtk4 {log}")
    window = shown_window(session, None, lambda w: w["title"] == "menu-test-gtk4", 30)
    checks.check("the window opened", bool(window), str(window_summary(window)))
    if not window:
        return {}
    check_menu_titles(session, checks, "gtk4", ["File", "Edit", "View"])
    bar = session.call("topBar")
    checks.check("Just Perfection shows the clock at the far right of the top bar, as configured",
                 bar["right"]["items"][-1:] == ["dateMenu"], str(bar))

    def focus():
        return [e["value"] for e in read_events(log) if e["event"] == "focus"]

    session.call("clickGlobalMenu", "File")
    state = wait_menu(session, lambda s: s["open"] == "File")
    time.sleep(1)
    at_open = focus()
    checks.check("File opened with a click, and the window keeps its keyboard focus",
                 state["open"] == "File" and at_open[-1:] == [True], str([state["open"], at_open]))

    session.call("hoverTopBar", "dateMenu")
    date_open = wait_for(lambda: session.call("openTopBarMenus") == ["dateMenu"] and menu_state(session)["open"] is None, 5)
    checks.check("the pointer moved onto the clock opens the date menu and closes File", bool(date_open),
                 str([session.call("openTopBarMenus"), menu_state(session)["open"]]))
    checks.check("the window loses its keyboard focus while the date menu is open",
                 wait_for(lambda: focus()[len(at_open):][-1:] == [False], 5), str(focus()[len(at_open):]))
    at_date = focus()

    session.call("hoverTopBar", "File")
    state = wait_menu(session, lambda s: s["open"] == "File")
    others = session.call("openTopBarMenus")
    checks.check("the pointer moved back onto File opens File and closes the date menu",
                 state["open"] == "File" and others == [], str([state["open"], others]))
    checks.check("the window has its keyboard focus again while File is open",
                 wait_for(lambda: focus()[len(at_date):][-1:] == [True], 5), str(focus()[len(at_date):]))

    # File opened by the pointer, so Escape closes it with the selection of its title.
    session.press("Escape")
    state = wait_menu(session, lambda s: s["open"] is None)
    time.sleep(1)
    state = menu_state(session)
    checks.check("Escape closes File, which the pointer opened, leaves no title selected, and the window keeps its "
                 "keyboard focus", state["open"] is None and state["selected"] is None and focus()[-1:] == [True],
                 str([state["open"], state["selected"], focus()]))
    session.logout()
    return {"events": read_events(log)}


# Where the keyboard is: the title of the focused window, whether the keyboard focus is in the top bar, and its
# accessible name there, whether the top bar holds the grab of TopBarFocus of the global menu, GNOME Shell's count of
# modals, whether its action mode is the one of the desktop, in which its keybindings work, and whether the overview is
# shown.
TOP_BAR_KEYBOARD = """(() => {
  const focus = global.stage.get_key_focus();
  return {
    window: global.display.focus_window?.get_title() ?? null,
    inTopBar: !!focus && Main.panel.contains(focus),
    focus: focus ? (focus.accessible_name || focus.label?.text || focus.constructor.name) : null,
    grab: global.stage.get_grab_actor() === Main.panel,
    modals: Main.modalCount,
    normal: Main.actionMode === imports.gi.Shell.ActionMode.NORMAL,
    overview: Main.overview.visible,
  };
})()"""


def press_switcher(session):
    """Presses Ctrl+Esc, which configure-gnome-keys.sh binds to the switcher of Ctrl+Alt+Tab. The switcher preselects its
    second entry, the top bar, while the first is the focused window, and chooses it when Ctrl is released. Ctrl stays
    held until the switcher is open, as a person holds it, see switcher_quick_release()."""
    session.call("setKey", "Control_L", True)
    time.sleep(0.2)
    session.press("Escape")
    time.sleep(1)
    session.call("setKey", "Control_L", False)


@test
def global_menu_top_bar(session, checks, out_dir):
    """The Top Bar entry of the switcher of Ctrl+Alt+Tab, which configure-gnome-keys.sh binds to Ctrl+Esc, gives the
    keyboard to the top bar and leaves the focused window focused, so that the global menu keeps showing its menus. The
    window loses its keyboard focus meanwhile, as while a menu of GNOME Shell is open, and has it again while one of its
    own menus is open. The arrow keys move along the top bar, also past the global menu, Return opens the menu of a
    title, and Escape closes it, back to its title. Escape gives the keyboard back to the window, as do an item chosen in
    a menu and a shortcut of the window, which then reaches the window. A click into the window gives the keyboard back
    too, and the window does not receive it. The window is the GTK 4 window of apps/menuapp.py, which logs the focus of
    its text field, its clicks and its activated items."""
    install_global_menu(session)
    session.gsettings("org.gnome.desktop.wm.keybindings", "switch-panels", "['<Primary>Escape']")
    log = out_dir / "menuapp-gtk4.log"
    session.login()
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/menuapp.py gtk4 {log}")
    title = "menu-test-gtk4"
    window = shown_window(session, None, lambda w: w["title"] == title, 30)
    checks.check("the window opened", bool(window), str(window_summary(window)))
    if not window:
        return {}
    titles = ["File", "Edit", "View"]
    check_menu_titles(session, checks, "gtk4", titles)
    app = menu_state(session)["titles"][0]

    def events(name):
        return [e["value"] for e in read_events(log) if e["event"] == name]

    def keyboard():
        return session.eval(TOP_BAR_KEYBOARD)

    def wait_keyboard(predicate, timeout=5):
        return wait_for(lambda: (lambda state: state if predicate(state) else None)(keyboard()), timeout) or keyboard()

    def enter_top_bar():
        before = keyboard()
        press_switcher(session)
        state = wait_keyboard(lambda k: k["inTopBar"] and k["grab"])
        checks.check("Ctrl+Esc and Top Bar give the keyboard to the top bar", state["inTopBar"] and state["grab"],
                     str([before, state]))
        return state

    def press(*keys):
        for key in keys:
            session.press(key)
            time.sleep(0.5)

    focus_before = len(events("focus"))
    state = enter_top_bar()
    shown = menu_state(session)
    checks.check("Ctrl+Esc and Top Bar give the keyboard to the top bar, on the Activities button, and the window stays "
                 "focused with its menus shown", state["inTopBar"] and state["grab"] and state["focus"] == "Activities" and
                 state["window"] == title and shown["shown"] and shown["titles"][1:] == titles, str([state, shown]))
    checks.check("the window loses its keyboard focus meanwhile",
                 wait_for(lambda: events("focus")[focus_before:][-1:] == [False], 5), str(events("focus")[focus_before:]))

    press("Right", "Right")
    state = menu_state(session)
    checks.check("Right twice moves along the top bar to File, and the titles underline the letters of their mnemonics",
                 state["selected"] == "File" and state["open"] is None and state["underlinedTitles"] == titles, str(state))
    focus_closed = len(events("focus"))
    press("Return")
    state = wait_menu(session, lambda s: s["open"] == "File")
    checks.check("Return opens File, and the window has its keyboard focus while File is open",
                 state["open"] == "File" and wait_for(lambda: events("focus")[focus_closed:][-1:] == [True], 5),
                 str([state["open"], events("focus")[focus_closed:]]))
    press("Escape")
    state = wait_menu(session, lambda s: s["open"] is None)
    time.sleep(0.5)
    state, top_bar = menu_state(session), keyboard()
    checks.check("Escape closes File, and the top bar keeps the keyboard on File", state["open"] is None and
                 state["selected"] == "File" and top_bar["inTopBar"] and top_bar["grab"], str([state, top_bar]))

    for _ in range(4):
        press("Right")
        top_bar = keyboard()
        if top_bar["focus"] not in [app, *titles]:
            break
    state = menu_state(session)
    checks.check("Right moves on past the global menu along the top bar, which still shows the menus of the window",
                 top_bar["inTopBar"] and top_bar["focus"] not in [app, *titles] and top_bar["window"] == title and
                 state["shown"] and state["open"] is None, str([top_bar, state]))

    focus_left = len(events("focus"))
    press("Escape")
    state = wait_keyboard(lambda k: not k["inTopBar"] and not k["grab"])
    checks.check("Escape gives the keyboard back to the window", not state["inTopBar"] and not state["grab"] and
                 state["window"] == title and wait_for(lambda: events("focus")[focus_left:][-1:] == [True], 5),
                 str([state, events("focus")[focus_left:]]))

    # The letter of a mnemonic on a title opens that menu with the keyboard focus on its first item, and Escape closes
    # it back to its title in the top bar, from where Right moves on past the global menu.
    enter_top_bar()
    press("Right")
    press("e")
    state = wait_menu(session, lambda s: s["open"] == "Edit" and s["focus"] == "Copy")
    checks.check("E on a title opens Edit with the keyboard focus on its first item", state["open"] == "Edit" and
                 state["focus"] == "Copy", str(state))
    press("Escape")
    state, top_bar = wait_menu(session, lambda s: s["open"] is None), keyboard()
    checks.check("Escape closes Edit back to its title in the top bar", state["open"] is None and
                 state["selected"] == "Edit" and top_bar["inTopBar"] and top_bar["grab"], str([state, top_bar]))
    for _ in range(4):
        press("Right")
        top_bar = keyboard()
        if top_bar["focus"] not in [app, *titles]:
            break
    checks.check("Right moves on from Edit past the global menu", top_bar["inTopBar"] and
                 top_bar["focus"] not in [app, *titles], str(top_bar))
    press("Escape")
    wait_keyboard(lambda k: not k["grab"])

    clicks = len(events("click"))
    enter_top_bar()
    session.call("clickWindow", window["id"])
    state = wait_keyboard(lambda k: not k["inTopBar"] and not k["grab"])
    time.sleep(0.5)
    checks.check("a click into the window gives the keyboard back to the window, which does not receive the click",
                 not state["inTopBar"] and not state["grab"] and state["window"] == title and
                 len(events("click")) == clicks, str([state, events("click")[clicks:]]))
    session.call("clickWindow", window["id"])
    checks.check("the next click reaches the window", wait_for(lambda: len(events("click")) > clicks, 5),
                 str(events("click")[clicks:]))

    activated = len(events("activate"))
    enter_top_bar()
    press("Right", "Right", "Down")
    state = wait_menu(session, lambda s: s["open"] == "File" and s["focus"] == "New")
    press("Return")
    top_bar = wait_keyboard(lambda k: not k["inTopBar"] and not k["grab"])
    checks.check("Down opens File with New focused, and Return chooses New and gives the keyboard back to the window",
                 state["focus"] == "New" and events("activate")[activated:] == ["_New"] and not top_bar["inTopBar"] and
                 not top_bar["grab"], str([state["open"], state["focus"], events("activate")[activated:], top_bar]))

    activated = len(events("activate"))
    enter_top_bar()
    session.press("n", "Control_L")
    top_bar = wait_keyboard(lambda k: not k["inTopBar"] and not k["grab"])
    checks.check("Ctrl+N gives the keyboard back to the window, which acts on it",
                 not top_bar["inTopBar"] and not top_bar["grab"] and
                 wait_for(lambda: events("activate")[activated:] == ["_New"], 5),
                 str([top_bar, events("activate")[activated:]]))
    state = keyboard()
    checks.check("no modal of GNOME Shell stays, and its keybindings work", state["modals"] == 0 and state["normal"],
                 str(state))
    session.logout()
    return {"events": read_events(log)}


@test
def global_menu_activities(session, checks, out_dir):
    """The arrow keys from an open menu of the top bar onto the Activities button close the menu and leave the keyboard
    in the top bar on that button, see TopBarFocus of the global menu, where Space opens the overview, and Escape closes
    it. GNOME Shell's menu manager opens the empty menu of the button instead, which holds a grab with nothing shown, in
    which Escape does not close the overview and a click anywhere opens the overview. A click into the window with the
    keyboard on the button gives the keyboard back to the window and opens no overview, and so does the pointer moved
    from an open menu onto the button. The keys of sequence D, which once left GNOME Shell's modal of the overview
    without its grab, as Main.popModal() was not safe against reentry, leave no modal behind, with
    patches/gnome-shell/pop-modal-before-restoring-focus.patch. The window is the GTK 4 window of apps/menuapp.py."""
    install_global_menu(session)
    session.gsettings("org.gnome.desktop.wm.keybindings", "switch-panels", "['<Primary>Escape']")
    log = out_dir / "menuapp-gtk4.log"
    since = time.time()
    session.login()
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/menuapp.py gtk4 {log}")
    title = "menu-test-gtk4"
    window = shown_window(session, None, lambda w: w["title"] == title, 30)
    checks.check("the window opened", bool(window), str(window_summary(window)))
    if not window:
        return {}
    check_menu_titles(session, checks, "gtk4", ["File", "Edit", "View"])
    app = menu_state(session)["titles"][0]
    session.call("movePointerAway")

    def keyboard():
        return session.eval(TOP_BAR_KEYBOARD)

    def wait_keyboard(predicate, timeout=5):
        return wait_for(lambda: (lambda state: state if predicate(state) else None)(keyboard()), timeout) or keyboard()

    def press(*keys, wait=0.6):
        for key in keys:
            session.press(key)
            time.sleep(wait)

    def clicks():
        return [e for e in read_events(log) if e["event"] == "click"]

    def settled(label):
        state = wait_keyboard(lambda k: k["modals"] == 0 and k["normal"] and not k["overview"])
        checks.check(f"{label}: no modal of GNOME Shell stays, and its keybindings work",
                     state["modals"] == 0 and state["normal"] and not state["overview"], str(state))

    session.press("Alt_L")
    wait_menu(session, lambda s: s["open"] == app)
    press("Left")
    state, top_bar = menu_state(session), wait_keyboard(lambda k: k["focus"] == "Activities" and k["grab"])
    checks.check("Left from the menu of the application's name onto the Activities button closes the menu, and the top "
                 "bar keeps the keyboard on the button", state["open"] is None and top_bar["focus"] == "Activities" and
                 top_bar["grab"] and top_bar["modals"] == 1 and top_bar["normal"], str([state["open"], top_bar]))
    press("space", wait=1.5)
    top_bar = wait_keyboard(lambda k: k["overview"])
    checks.check("Space opens the overview", top_bar["overview"] and not top_bar["grab"], str(top_bar))
    press("Escape", wait=1.5)
    top_bar = wait_keyboard(lambda k: not k["overview"])
    checks.check("Escape closes the overview", not top_bar["overview"], str(top_bar))
    settled("after the overview")

    session.call("activateWindow", window["id"])
    session.press("Alt_L")
    wait_menu(session, lambda s: s["open"] == app)
    press("Left")
    wait_keyboard(lambda k: k["focus"] == "Activities" and k["grab"])
    before = len(clicks())
    session.call("clickWindow", window["id"])
    time.sleep(1.5)
    top_bar = keyboard()
    checks.check("a click into the window with the keyboard on the Activities button gives the keyboard back to the "
                 "window, opens no overview and does not reach the window", not top_bar["grab"] and
                 not top_bar["overview"] and top_bar["window"] == title and len(clicks()) == before, str(top_bar))
    settled("after the click")

    session.call("clickGlobalMenu", "File")
    wait_menu(session, lambda s: s["open"] == "File")
    session.call("hoverTopBar", "activities")
    state = wait_menu(session, lambda s: s["open"] is None)
    top_bar = keyboard()
    checks.check("the pointer moved from File onto the Activities button closes File, and the top bar does not keep the "
                 "keyboard", state["open"] is None and not top_bar["grab"] and top_bar["modals"] == 0, str(top_bar))
    before = len(clicks())
    session.call("clickWindow", window["id"])
    time.sleep(1.5)
    top_bar = keyboard()
    checks.check("a click into the window then opens no overview and reaches the window", not top_bar["overview"] and
                 len(clicks()) > before, str(top_bar))
    settled("after the pointer")

    # Sequence D: Ctrl+Esc, the menu of the application's name, Left onto the Activities button, Right back, Left again,
    # Space, Super and a click into the window.
    session.call("activateWindow", window["id"])
    press_switcher(session)
    wait_keyboard(lambda k: k["grab"])
    press("Right", "Return", "Left", "Right", "Left")
    press("space", wait=1.5)
    press("Super_L", wait=1.5)
    session.call("clickWindow", window["id"])
    time.sleep(1.5)
    session.eval("Main.overview.hide(); true")
    settled("after sequence D")
    pops = [line for line in session.journal(since) if "incorrect pop" in line]
    checks.check("GNOME Shell reports no incorrect pop of a modal", not pops, str(pops))
    session.logout()
    return {"events": read_events(log)}


@test
def global_menu_app_name(session, checks, out_dir):
    """An application without menus, Ptyxis, has the menu of its name: the items of its desktop file, the items of the
    window, and Quit, and Minimize there minimizes the window. Quit is labelled with the number of the application's
    windows, also those on other workspaces, which it quits too, while Ubuntu Dock counts only the windows on the active
    workspace with its isolate-workspaces, as configure-gnome-desktop.sh sets it. Once the window is minimized, the
    desktop of Desktop Icons NG has the focus, and the top bar shows no menus for it."""
    install_global_menu(session)
    session.login()
    session.call("activateApp", PTYXIS)
    window = shown_window(session, PTYXIS, lambda w: True, 30)
    checks.check("Ptyxis opened a window", bool(window), str(window_summary(window)))
    # The focus of a window at its start is the subject of the test ptyxis, and a window which did not receive it in a
    # slow session is activated here.
    if window and not window["focused"]:
        session.call("activateWindow", window["id"])
        window = shown_window(session, PTYXIS, lambda w: w["id"] == window["id"], 10)
    state = wait_menu(session, lambda s: len(s["titles"]) == 1 and s["titles"][0] != "", 10)
    checks.check("the top bar shows only the name of Ptyxis", len(state["titles"]) == 1 and state["titles"][0] != "",
                 str(state))
    name = state["titles"][0]
    session.press("Alt_L")
    state = wait_menu(session, lambda s: s["open"] == name)
    checks.check("a tap of the left Alt opens the menu of the application's name", state["open"] == name, str(state))
    labels = [item_label(i) for i in state["items"] or []]
    checks.check("the menu has New Window, the window's items and Quit",
                 "New Window" in labels and "Minimize" in labels and "Close" in labels and labels[-1] == "Quit", str(labels))
    close_menus(session)

    def quit_label():
        session.call("activateWindow", window["id"])
        shown_window(session, PTYXIS, lambda w: w["id"] == window["id"] and w["focused"], 10)
        session.press("Alt_L")
        items = wait_menu(session, lambda s: s["open"] == name)["items"] or []
        close_menus(session)
        return item_label(items[-1]) if items else None

    # The second window is moved once it is shown, as mutter activates a new window when it shows it, also on another
    # workspace.
    session.call("openNewWindow", PTYXIS)
    other = shown_window(session, PTYXIS, lambda w: w["id"] != window["id"], 30)
    checks.check("Ptyxis opened a second window", bool(other), str(session.windows(PTYXIS)))
    if other:
        session.call("moveWindowToWorkspace", other["id"], 1)
        label = quit_label()
        checks.check("with the second window on another workspace, Quit counts both windows", label == "Quit 2 Windows",
                     str(label))

    session.call("activateWindow", window["id"])
    focused = shown_window(session, PTYXIS, lambda w: w["id"] == window["id"] and w["focused"], 10)
    session.press("Alt_L")
    wait_menu(session, lambda s: s["open"] == name)
    session.call("clickGlobalMenuItem", "Minimize")
    minimized = wait_for(lambda: next((w["minimized"] for w in session.windows(PTYXIS) if w["id"] == window["id"]), None), 5)
    checks.check("Minimize minimizes the window", bool(minimized),
                 str([window_summary(focused), session.call("workspaces"), session.windows(PTYXIS)]))
    # Meta.WindowType.DESKTOP is 1.
    desktop = wait_for(lambda: session.eval("global.display.focus_window?.get_window_type() === 1"), 10)
    state = wait_menu(session, lambda s: not s["shown"], 5)
    checks.check("with the desktop focused, the top bar shows no menus", desktop and not state["shown"],
                 str([session.eval("global.display.focus_window?.title ?? null"), state]))
    session.logout()
    return {"labels": labels}


def electron_or_browser(session, checks, name, command, title, titles, mnemonic, effects, timeout=60):
    """Starts an application with a menu, whose window has title in its title, checks the titles and keys of the global
    menu, then performs each of effects, (action, description, check) with action a path of the global menu to click or
    a function to call with the window, and checks the effect with check(window), which returns a truthy value when it
    happened."""
    install_global_menu(session)
    session.login()
    session.call("spawnCommandLine", command)
    window = shown_window(session, None, lambda w: title in (w["title"] or ""), timeout)
    checks.check(f"{name}: the window opened, focused", bool(window and window["focused"]), str(window_summary(window)))
    if not window:
        return {}
    titles = check_menu_titles(session, checks, name, titles, timeout)
    if len(titles) >= 2:
        check_menu_keys(session, checks, name, titles, mnemonic)
    for action, description, check in effects:
        if callable(action):
            action(window)
        else:
            click_path(session, action)
            description = f"clicking {', '.join(action)} {description}"
        passed = bool(wait_for(lambda: check(window), 30))
        detail = str(session.windows())
        # The last focus changes and raises show which window took the focus, and whether GNOME Shell or the
        # application asked for it.
        if not passed:
            detail += f", window events: {session.call('windowEvents')}, menu: {menu_state(session)}"
        checks.check(f"{name}: {description}", passed, detail)
    result = {"menu": menu_state(session), "windows": session.windows()}
    session.logout()
    return result


def fullscreen(session):
    return lambda window: next((w["fullscreen"] for w in session.windows() if w["id"] == window["id"]), False)


def focused(session):
    return lambda window: next((w["focused"] for w in session.windows() if w["id"] == window["id"]), False)


def more_windows(session, count=1):
    return lambda window: len(session.windows(window["app"])) > count


@test
def global_menu_signal(session, checks, out_dir):
    """Signal, an Electron application, registers its menu with global-menu-registrar, and its window is found by its
    process. Toggle Full Screen in its View menu acts on the window only when Electron has a focused window, which the
    window keeps while the menu is open only with patches/mutter/keep-keyboard-focus.patch."""
    return electron_or_browser(session, checks, "Signal", f"{SIGNAL} --ozone-platform=wayland", "Signal",
                               ["File", "Edit", "View", "Window", "Help"], "f",
                               [(["View", "Toggle Full Screen"], "makes the window fullscreen", fullscreen(session))])


@test
def global_menu_reenable(session, checks, out_dir):
    """Disabling the extension and enabling it again brings Signal's menu back to the top bar: global-menu-registrar
    gives up com.canonical.AppMenu.Registrar while the extension is disabled and owns it again once it is enabled, and
    Electron registers its windows again whenever the name has a new owner. Toggle Full Screen in its View menu then acts
    on the window, as before. While the extension is disabled, Electron keeps the menu bar of its window hidden, so the
    window has no menu, which is Electron's (https://github.com/electron/electron/issues/56066) and not checked here."""
    install_global_menu(session)
    session.login()
    session.call("spawnCommandLine", f"{SIGNAL} --ozone-platform=wayland")
    window = shown_window(session, None, lambda w: "Signal" in (w["title"] or ""), 60)
    checks.check("the window opened, focused", bool(window and window["focused"]), str(window_summary(window)))
    if not window:
        return {}
    titles = ["File", "Edit", "View", "Window", "Help"]
    check_menu_titles(session, checks, "Signal", titles, 60)

    session.gsettings("org.gnome.shell", "enabled-extensions",
                      json.dumps([TEST_EXTENSION, *TOP_BAR_EXTENSIONS]).replace('"', "'"))
    gone = wait_for(lambda: registrar_owner(session) is None, 10)
    state = wait_menu(session, lambda s: not s["shown"])
    # GNOME Shell disables an extension, which removes the menu bar, then enables again the extensions enabled after it,
    # waiting for those whose enable() waits, and only then marks it inactive and updates its list of enabled extensions.
    # It enables only an inactive extension missing from that list, so the test waits for it to finish, as a user does
    # (https://gitlab.gnome.org/GNOME/gnome-shell/-/work_items/9555).
    inactive = wait_for(lambda: extension_state(session, GLOBAL_MENU) == EXTENSION_INACTIVE, 30)
    checks.check("disabling the extension makes global-menu-registrar give up its name and removes the menu from the top bar",
                 bool(gone) and not state["shown"] and bool(inactive),
                 str([registrar_owner(session), state, extension_state(session, GLOBAL_MENU)]))

    session.enable_extensions(GLOBAL_MENU)
    owner = wait_for(lambda: registrar_owner(session), 10)
    state = wait_menu(session, lambda s: s["shown"] and s["titles"][1:] == titles, 30)
    checks.check("enabling it again shows Signal's menu in the top bar again",
                 bool(owner) and state["shown"] and state["titles"][1:] == titles,
                 str([owner, state, menu_registrations(session), global_menu_internals(session)]))
    click_path(session, ["View", "Toggle Full Screen"])
    checks.check("Toggle Full Screen in its View menu makes the window fullscreen again",
                 wait_for(lambda: fullscreen(session)(window), 30), str(session.windows()))
    session.logout()
    return {}


# Visual Studio Code can welcome a new user with a dialog to sign in, experimentalOnboarding, which then receives the
# shortcuts instead of the window.
VSCODE_SETTINGS = json.dumps({"window.titleBarStyle": "native", "workbench.startupEditor": "none",
                              "workbench.welcomePage.experimentalOnboarding": False, "security.workspace.trust.enabled": False})


@test
def global_menu_vscode(session, checks, out_dir):
    """Visual Studio Code, with the native title bar configure-gnome-desktop.sh sets, registers its menu as Electron
    does, a menu of its own for each window. New Window in its File menu opens a window, and so does Ctrl+Shift+N, which
    the global menu leaves to the window, also while the menu of the application's name is open after a tap of Alt. The
    top bar shows the menu of each new window once it has the focus, and the menu of the first window again once it is
    activated, with all its titles at once, as the global menu keeps the menu of each window while the window exists.
    While the windows open, the top bar shows the menu of the window which has the focus, also while Electron registered
    a new window which mutter does not show yet, see RegistrarClient.lookup() of the global menu. A new window can have
    the focus before Visual Studio Code answers for its menu, see PROBE_RETRY_MS in registrar.js of the global menu, and
    the top bar keeps the menu it showed before until then. Full Screen in its View menu acts only when Electron has a
    focused window. It comes last, as a fullscreen window hides the top bar, with the first window focused again, so
    that the click reaches the focused one of four windows, and the other three stay as they are. Visual Studio Code
    sets its whole menu again whenever one of its menus opens, which must not replace the items under the pointer."""
    settings = pathlib.Path.home() / ".config/Code/User/settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(VSCODE_SETTINGS)
    titles = ["File", "Edit", "Selection", "View", "Go", "Run", "Terminal", "Help"]
    # The key of the menu the top bar showed for each window, by the window's ID.
    menu_keys = {}

    def new_window(action):
        def run(window):
            if window["id"] not in menu_keys:
                menu_keys[window["id"]] = menu_state(session)["menuKey"]
                session.call("recordGlobalMenuTitles", True)
            action(window)
        return run

    def own_menu(count):
        """Returns a check whether the application has more than count windows, the newest of them focused, and the top
        bar shows a menu for it with the titles of Visual Studio Code, which no other window showed."""
        def check(window):
            windows = session.windows(window["app"])
            if len(windows) <= count:
                return False
            newest = max(windows, key=lambda w: w["id"])
            state = menu_state(session)
            others = {key for id_, key in menu_keys.items() if id_ != newest["id"]}
            if not newest["focused"] or state["titles"][1:] != titles or not state["menuKey"] or state["menuKey"] in others:
                return False
            menu_keys[newest["id"]] = state["menuKey"]
            return True
        return check

    def shortcut_in_open_menu(window):
        session.call("movePointerAway")
        session.press("Alt_L")
        wait_menu(session, lambda s: s["open"] == "Visual Studio Code")
        session.press("n", "Control_L", "Shift_L")

    def others_not_fullscreen(window):
        return not any(w["fullscreen"] for w in session.windows(window["app"]) if w["id"] != window["id"])

    # The top bar after each paint from the opening of the second window to the activation of the first one.
    shown = []

    def end_recording(window):
        shown[:] = session.call("recordGlobalMenuTitles", False)

    def titles_at_once(window):
        states = [state for state in shown if state["menuKey"] == menu_keys.get(window["id"])]
        return bool(states) and all(state["titles"] == titles for state in states)

    def other_menus():
        """Returns the recorded states in which the top bar showed the menu of another window than the focused one,
        without those of a new window whose own menu it did not show yet and for which it kept the menu it showed for
        the window which had the focus before."""
        others = []
        seen = set()
        focus = kept = last = None
        for state in shown:
            if state["focus"] not in menu_keys:
                continue
            if state["focus"] != focus:
                focus, kept = state["focus"], last
            last = state["menuKey"]
            if state["menuKey"] == menu_keys[focus]:
                seen.add(focus)
            elif focus in seen or not state["menuKey"] or state["menuKey"] != kept:
                others.append(state)
        return others

    def own_menus(window):
        return any(state["focus"] in menu_keys for state in shown) and not other_menus()

    def print_other_menus(window):
        for state in other_menus():
            print(f"VS Code: while window {state['focus']} had the focus, the top bar showed the menu "
                  f"{state['menuKey']} instead of {menu_keys[state['focus']]} at {state['time']:.1f} ms", flush=True)

    # Visual Studio Code does not use the activation token of its launch, so with strict its window has no focus.
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'smart'")
    return electron_or_browser(session, checks, "VS Code", "code --ozone-platform=wayland --new-window", "Visual Studio Code",
                               titles, "f",
                               [(new_window(lambda window: click_path(session, ["File", "New Window"])),
                                 "File, New Window opens a second window, which has the focus, and the top bar its menu",
                                 own_menu(1)),
                                (new_window(lambda window: session.press("n", "Control_L", "Shift_L")),
                                 "Ctrl+Shift+N opens a third window, which has the focus, and the top bar its menu",
                                 own_menu(2)),
                                (new_window(shortcut_in_open_menu), "Ctrl+Shift+N with the menu of the application's name "
                                 "open, after a tap of Alt, closes the menu and opens a fourth window, which has the focus, "
                                 "and the top bar its menu",
                                 lambda window: own_menu(3)(window) and not menu_state(session)["open"]),
                                (lambda window: session.call("activateWindow", window["id"]),
                                 "activating the first window focuses it, and the top bar shows its menu again",
                                 lambda window: focused(session)(window) and
                                 menu_state(session)["menuKey"] == menu_keys.get(window["id"])),
                                (end_recording, "the top bar showed the menu of the first window with all its titles "
                                 "from the first paint on, as the global menu kept the menu of the window",
                                 titles_at_once),
                                (print_other_menus, "the top bar showed the menu of the window which had the focus "
                                 "while the windows opened, also while Electron registered a window which mutter did "
                                 "not show yet, and for a new window the menu shown before until Visual Studio "
                                 "Code answered for its own", own_menus),
                                (["View", "Appearance", "Full Screen"], "makes the first window fullscreen",
                                 fullscreen(session)),
                                (lambda window: time.sleep(1), "the other three windows stay out of fullscreen",
                                 others_not_fullscreen)])


@test
def global_menu_vscode_editor_window(session, checks, out_dir):
    """An editor window of Visual Studio Code, which Ctrl+K O opens for the active editor and View: New Empty Editor
    Window opens empty, is an auxiliary window without a menu of its own, and the top bar shows the menu of the main
    window for it. Whenever one of its windows gains the focus, and often while one has it, Visual Studio Code sets its
    menu again on all its windows with Menu.setApplicationMenu() and removes it from the editor window right after.
    Electron registers a menu for the editor window and ends the registration a few milliseconds later, on a busy
    computer also 100 ms later or more, and no menu exists under its object path. The top bar shows the titles of Visual
    Studio Code at every paint from the opening of the editor window on and while the focus moves between the two
    windows, as the global menu uses a registration only once the application answered a call for the menu under its
    object path, see PROBE_RETRY_MS in its registrar.js."""
    config = pathlib.Path.home() / ".config/Code/User"
    config.mkdir(parents=True, exist_ok=True)
    (config / "settings.json").write_text(VSCODE_SETTINGS)
    # View: New Empty Editor Window has no key of its own.
    (config / "keybindings.json").write_text('[{"key": "ctrl+alt+shift+e", "command": '
                                             '"workbench.action.newEmptyEditorWindow"}]\n')
    titles = ["File", "Edit", "Selection", "View", "Go", "Run", "Terminal", "Help"]
    # The editor window, and the top bar after each paint from the opening of the editor window to the last focus move.
    editor = {}
    shown = []

    def open_editor_window(window):
        session.call("recordGlobalMenuTitles", True)
        session.press("e", "Control_L", "Alt_L", "Shift_L")

    def editor_window_open(window):
        others = [w for w in session.windows(window["app"]) if w["id"] != window["id"]]
        if len(others) != 1 or not others[0]["focused"] or menu_state(session)["titles"][1:] != titles:
            return False
        editor.update(others[0])
        return True

    def move_focus(window):
        for _ in range(3):
            for target in (window, editor):
                session.call("activateWindow", target["id"])
                wait_for(lambda: focused(session)(target), 5)
                time.sleep(2)
        shown[:] = session.call("recordGlobalMenuTitles", False)

    def titles_at_every_paint(window):
        states = [state for state in shown if state["focus"] in (window["id"], editor.get("id"))]
        return bool(states) and all(state["titles"] == titles for state in states)

    def print_paints_without_titles(window):
        for state in shown:
            if state["focus"] in (window["id"], editor.get("id")) and state["titles"] != titles:
                print(f"VS Code: while window {state['focus']} had the focus, the top bar showed the menu "
                      f"{state['menuKey']} with the titles {state['titles']} at {state['time']:.1f} ms", flush=True)

    # Visual Studio Code does not use the activation token of its launch, so with strict its window has no focus.
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'smart'")
    return electron_or_browser(session, checks, "VS Code", "code --ozone-platform=wayland --new-window", "Visual Studio Code",
                               titles, "f",
                               [(open_editor_window,
                                 "View: New Empty Editor Window opens an editor window, which has the focus, and the "
                                 "top bar shows the menu of Visual Studio Code for it", editor_window_open),
                                (move_focus, "the focus moves three times to the main window and back to the editor "
                                 "window", lambda window: bool(shown)),
                                (print_paints_without_titles, "the top bar showed the titles of Visual Studio Code at "
                                 "every paint from the opening of the editor window on, while one of its windows had "
                                 "the focus", titles_at_every_paint)])


@test
def global_menu_chromium(session, checks, out_dir):
    """Chromium names its menu with org_kde_kwin_appmenu, and New Window in its File menu opens a window."""
    return electron_or_browser(session, checks, "Chromium", "chromium --ozone-platform=wayland about:blank", "Chromium",
                               None, "f", [(["File", "New window"], "opens a second window", more_windows(session))])


def write_png(path, size=16, color=(200, 30, 30)):
    """Writes a square PNG of a single color."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + bytes(color) * size for _ in range(size))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) +
                     chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def read_png(data):
    """Returns the pixels of a PNG as RGBA tuples, for a PNG without interlacing with 8 bits per channel, RGB or RGBA,
    as GdkPixbuf writes it. Raises ValueError for another PNG."""
    width, height, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", data[16:29])
    if data[:8] != b"\x89PNG\r\n\x1a\n" or depth != 8 or color_type not in (2, 6) or interlace:
        raise ValueError(f"unsupported PNG: depth {depth}, color type {color_type}, interlace {interlace}")
    idat = b""
    position = 8
    while position < len(data):
        length, kind = struct.unpack(">I4s", data[position:position + 8])
        if kind == b"IDAT":
            idat += data[position + 8:position + 8 + length]
        position += 12 + length
    raw = zlib.decompress(idat)
    channels = 4 if color_type == 6 else 3
    stride = width * channels
    pixels = []
    previous = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind = raw[start]
        row = bytearray(raw[start + 1:start + 1 + stride])
        for i in range(stride):
            left = row[i - channels] if i >= channels else 0
            up = previous[i]
            up_left = previous[i - channels] if i >= channels else 0
            if kind == 1:
                predictor = left
            elif kind == 2:
                predictor = up
            elif kind == 3:
                predictor = (left + up) // 2
            elif kind == 4:
                estimate = left + up - up_left
                distances = (abs(estimate - left), abs(estimate - up), abs(estimate - up_left))
                predictor = left if distances[0] <= min(distances[1:]) else up if distances[1] <= distances[2] else up_left
            else:
                predictor = 0
            row[i] = (row[i] + predictor) & 0xff
        for x in range(width):
            pixel = tuple(row[x * channels:(x + 1) * channels])
            pixels.append(pixel if channels == 4 else pixel + (255,))
        previous = row
    return pixels


def ink_lightness(png):
    """Returns the mean luminance, from 0 for black to 1 for white, of the pixels of a PNG which are at least half
    opaque, or None without such pixels or without a PNG."""
    if not png:
        return None
    ink = [(0.2126 * r + 0.7152 * g + 0.0722 * b) / 255 for r, g, b, a in read_png(png) if a >= 128]
    return sum(ink) / len(ink) if ink else None


# The page whose History entry global_menu_firefox checks, also its title, which has underscores, and the page it
# visits before.
ICON_PAGE = "page_with_icon"
EARLIER_PAGE = "page_visited_earlier"
# The items of Firefox's Edit menu which are disabled in a new window, whose empty address bar has the focus.
EDIT_DISABLED = ["Undo", "Redo", "Cut", "Copy", "Delete"]


@test
def global_menu_firefox(session, checks, out_dir):
    """Firefox names its menu with org_kde_kwin_appmenu with the preferences of firefox/policies.json, and New Window in
    its File menu opens a window. The top bar names the application Firefox, as its desktop file does with
    desktop-name.patch of patches/firefox/, and not Firefox Web Browser. Firefox exports the access keys of its menus as mnemonics with
    patches/firefox/global-menu-mnemonics.patch, so Alt+F opens File, and the underscores of a label as they are, so the
    History entry of a page whose title has underscores shows them. With global-menu-icons.patch, the entry also has an
    icon, and so has the bookmark of the page the first time its folder opens, although Firefox adds the icon of a menu
    item only when it first shows the item, after it exported the item. The page visited before has no favicon, so its
    entry has Firefox's default page icon, which Firefox draws in the text color of its menus, and for the dark menus
    of the top bar with widget.gtk.global-menu.icon-color-scheme of firefox/policies.json and
    global-menu-icon-color-scheme.patch, so its pixels are light. The History menu keeps the order of its entries
    while it opens again, although Firefox lists them anew then, see DbusMenuModel._queuePropertiesChanged(), and the
    entry of a closed tab in its submenu Recently Closed Tabs keeps its icon while the submenu opens again, although
    Firefox exports the entry first without its icon then, see DbusMenuModel._submenuOpenStateChanged(). In a new
    window, a click opens the History menu with no item selected, although Firefox enables Recently Closed Tabs only as
    the menu opens, and GNOME Shell gives the keyboard focus to an item which becomes sensitive, see
    MenuBar._refill().

    Firefox exports a disabled item as disabled, such as the submenus Recently Closed Tabs and Recently Closed Windows
    of History in a new profile and the item (Empty) of an empty bookmark folder, which the top bar shows in Other
    Bookmarks. It exports a submenu which it has not filled yet, such as a bookmark folder before it first opens,
    without items, and no item without a label other than separators. Firefox updates the exported items in place when
    its menus change, so the items of File, Edit, View, Tools and Help keep their IDs while History and Bookmarks list
    their entries and their submenus open, and a menu which the top bar shows keeps its items.

    With global-menu-command-items.patch, the items of a menu have the label, the access key and the disabled state of
    their command elements when the top bar opens the menu, and Firefox keeps its edit commands up to date with the
    menu bar exported, as the top bar opens the Edit menu without its popup: in a new window, Edit shows Undo, Redo,
    Cut, Copy and Delete disabled, after typing into the address bar and selecting the text Undo, Cut and Copy enabled
    and Redo disabled, and once Undo in the top bar ran, Redo enabled.

    With global-menu-item-marks.patch, the marks of the check and radio items follow their elements also when nothing
    else of the menus changes: a click on Zoom Text Only in View > Zoom gives it a check mark, and another click removes
    it, and a click on Basic Page Style in View > Page Style, which has the radio mark, leaves the mark there."""
    pages = pathlib.Path.home() / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    write_png(pages / "icon.png")
    for name in (EARLIER_PAGE, ICON_PAGE):
        icon = '<link rel="icon" href="icon.png">' if name == ICON_PAGE else ""
        (pages / f"{name}.html").write_text(f'<!DOCTYPE html><title>{name}</title>{icon}<p>{name}</p>\n')
    server = serve(pages)
    history = {}
    # The menu which Firefox exports, read at the start and after History and Bookmarks listed their entries.
    exported = {}
    closed = [("History", "Recently Closed Tabs"), ("History", "Recently Closed Windows")]
    folders = [("Bookmarks", "Bookmarks Toolbar"), ("Bookmarks", "Other Bookmarks")]
    # The entries of History and Bookmarks are elements which Firefox creates anew whenever the menu opens.
    static = ("File", "Edit", "View", "Tools", "Help")

    def read_exported(name):
        return lambda window: exported.update({name: exported_snapshot(session)})

    def open_other_bookmarks(window):
        # A new profile has no bookmarks in Other Bookmarks.
        click_path(session, ["Bookmarks", "Other Bookmarks"])
        state = wait_menu(session, lambda s: open_submenu_items(s["items"], "Other Bookmarks"), 10)
        history["other_bookmarks"] = open_submenu_items(state["items"], "Other Bookmarks")
        close_menus(session)

    def visit(window):
        for name in (EARLIER_PAGE, ICON_PAGE):
            session.press("l", "Control_L")
            time.sleep(0.5)
            session.type_text(f"localhost:{WEB_PORT}/{name}.html\n")
            time.sleep(2)

    def open_history(window):
        # Firefox stores the icon of a page a moment after loading it, and fills the History menu when it opens.
        for _ in range(10):
            session.call("clickGlobalMenu", "History")
            state = wait_menu(session, lambda s: s["open"] == "History" and any(
                item["label"] == ICON_PAGE and item["icon"] for item in s["layout"] or []), 5)
            history["entry"] = next((item for item in state["layout"] or [] if item["label"] == ICON_PAGE), None)
            history["labels"] = [item["label"] for item in state["layout"] or []]
            close_menus(session)
            if history["entry"] and history["entry"]["icon"]:
                return
            time.sleep(1)

    def read_default_icon(window):
        session.call("clickGlobalMenu", "History")
        wait_menu(session, lambda s: s["open"] == "History" and any(
            item["label"] == EARLIER_PAGE and item["icon"] for item in s["layout"] or []), 10)
        history["default_icon"] = ink_lightness(wait_for(lambda: menu_item_icon(session, EARLIER_PAGE), 5))
        close_menus(session)

    def light_default_icon():
        return (history.get("default_icon") or 0) > 0.5

    def entries(items):
        return [label for label in map(item_label, items or []) if label in (ICON_PAGE, EARLIER_PAGE)]

    def reopened_in_order():
        orders = [order for order in history.get("reopened") or [] if len(order) == 2]
        return bool(orders) and all(order == [ICON_PAGE, EARLIER_PAGE] for order in orders)

    def reopen_history(window):
        session.call("recordGlobalMenu", True)
        session.call("clickGlobalMenu", "History")
        wait_menu(session, lambda s: s["open"] == "History", 5)
        time.sleep(2)
        history["reopened"] = [entries(items) for items in session.call("recordGlobalMenu", False) if items is not None]
        close_menus(session)

    def closed_tab_icons(states):
        """Returns whether the entry of the closed tab showed its icon in each state in which the submenu showed it."""
        icons = []
        for items in states:
            submenu = next((i for i in items or [] if i["label"] == "Recently Closed Tabs" and "items" in i), None)
            entry = next((i for i in (submenu or {}).get("items", []) if i["label"] == ICON_PAGE), None)
            if entry:
                icons.append(entry["icon"])
        return icons

    def reopen_closed_tabs(window):
        # A tab with the page, closed, which Recently Closed Tabs lists. Its first opening loads the icon.
        session.press("t", "Control_L")
        time.sleep(0.5)
        session.type_text(f"localhost:{WEB_PORT}/{ICON_PAGE}.html\n")
        time.sleep(3)
        session.press("w", "Control_L")
        time.sleep(1)
        click_path(session, ["History", "Recently Closed Tabs"])
        wait_menu(session, lambda s: any(closed_tab_icons([s["layout"]])), 10)
        close_menus(session)
        session.call("recordGlobalMenu", True)
        click_path(session, ["History", "Recently Closed Tabs"])
        time.sleep(2)
        states = session.call("recordGlobalMenu", False)
        history["closed"] = closed_tab_icons(states)
        history["closed_last"] = (states or [None])[-1]
        close_menus(session)

    def find_entry(items):
        for item in items or []:
            found = item if item["label"] == ICON_PAGE else find_entry(item.get("items"))
            if found:
                return found
        return None

    def open_bookmark(window):
        # Ctrl+D adds the page to the Bookmarks Toolbar folder, and Return closes the panel it opens. Only the first
        # opening of the folder shows whether Firefox exports an icon which it adds after exporting the item, as a later
        # change of the menus exports it in any case.
        session.press("d", "Control_L")
        time.sleep(3)
        session.press("Return")
        time.sleep(3)
        click_path(session, ["Bookmarks", "Bookmarks Toolbar"])
        state = wait_menu(session, lambda s: (find_entry(s["layout"]) or {}).get("icon"), 10)
        history["bookmark"] = find_entry(state["layout"])
        history["bookmarks"] = state["layout"]
        close_menus(session)

    def open_history_in_new_window(window):
        # The new window receives the focus a moment after it opens, and the top bar then shows its menu, which Firefox
        # exports a moment later still.
        wait_for(lambda: find(session.windows(FIREFOX), lambda w: w["focused"] and not titled(ICON_PAGE)(w)), 30)
        wait_menu(session, lambda s: "History" in s["titles"], 30)
        session.call("clickGlobalMenu", "History")
        state = wait_menu(session, lambda s: s["open"] == "History", 5)
        focused = set()
        end = time.monotonic() + 2
        while time.monotonic() < end:
            focused.add(menu_state(session)["focus"])
            time.sleep(0.05)
        history["new_window"] = {"open": state["open"], "focus": sorted(map(str, focused))}
        close_menus(session)

    def nothing_selected_in_new_window():
        return history.get("new_window") == {"open": "History", "focus": ["None"]}

    def edit_items(state):
        return {item_label(item): item.endswith(" (disabled)") for item in state["items"] or [] if isinstance(item, str)}

    def open_edit(key, predicate):
        click_path(session, ["Edit"])
        history[key] = edit_items(wait_menu(session, lambda s: s["open"] == "Edit" and predicate(edit_items(s)), 5))

    def read_edit(window):
        # The new window has nothing to undo or redo, and nothing selected in its empty address bar.
        open_edit("edit_start", lambda items: edit_start(items))
        close_menus(session)

    def edit_start(items=None):
        items = history.get("edit_start", {}) if items is None else items
        return all(items.get(label) is True for label in EDIT_DISABLED)

    def edit_typed(items):
        return items.get("Undo") is False and items.get("Redo") is True and items.get("Cut") is False and \
            items.get("Copy") is False

    def undo_from_top_bar(window):
        # Text typed into the address bar and selected enables Undo, Cut and Copy and leaves Redo disabled, and once
        # Undo ran, Redo is enabled.
        session.press("l", "Control_L")
        time.sleep(0.5)
        session.type_text("abc")
        time.sleep(0.5)
        session.press("a", "Control_L")
        time.sleep(0.5)
        open_edit("edit_typed", edit_typed)
        if history["edit_typed"].get("Undo") is False:
            session.call("clickGlobalMenuItem", "Undo")
            time.sleep(1)
        close_menus(session)
        open_edit("edit_undone", lambda items: items.get("Redo") is False)
        close_menus(session)
        session.press("Escape")
        time.sleep(0.5)

    def click_toggles(key, menus, steps):
        # Clicks an item of the menu at the path menus for each of steps, (label, expected), see toggle_marks().
        for label, expected in steps:
            click_path(session, [*menus, label])
            close_menus(session)
            history.setdefault(key, []).append((expected, toggle_marks(session, menus, expected)))

    def zoom_text_only(window):
        click_toggles("zoom", ["View", "Zoom"], [("Zoom Text Only", {"Zoom Text Only": True}),
                                                 ("Zoom Text Only", {"Zoom Text Only": False})])

    def basic_page_style(window):
        click_toggles("page_style", ["View", "Page Style"],
                      [("Basic Page Style", {"No Style": False, "Basic Page Style": True})])

    def undone():
        return edit_typed(history.get("edit_typed", {})) and history.get("edit_undone", {}).get("Redo") is False

    try:
        return electron_or_browser(session, checks, "Firefox", "firefox about:blank", "Firefox", None, "f",
                                   [(lambda window: None, "the top bar names the application Firefox, without a description",
                                     lambda window: menu_state(session)["titles"][0] == "Firefox"),
                                    (read_exported("start"), "exports Recently Closed Tabs and Recently Closed Windows of "
                                     "History, empty in a new profile, as disabled submenus",
                                     lambda window: disabled_submenus(exported.get("start"), closed)),
                                    (lambda window: None, "exports the bookmark folders, which it fills only when they open, "
                                     "as submenus without a placeholder item, and no item without a label other than "
                                     "separators", lambda window: submenus_without_placeholders(exported.get("start"), folders)),
                                    (open_other_bookmarks, "Bookmarks, Other Bookmarks, an empty folder, shows the disabled "
                                     "item (Empty)", lambda window: history.get("other_bookmarks") == ["(Empty) (disabled)"]),
                                    (read_edit, f"in a new window, Edit shows {', '.join(EDIT_DISABLED)} disabled, as "
                                     "nothing is selected in the empty address bar (global-menu-command-items.patch)",
                                     lambda window: edit_start()),
                                    (undo_from_top_bar, "after typing into the address bar and selecting the text, Edit "
                                     "shows Undo, Cut and Copy enabled and Redo disabled, and once Undo in the top bar ran, "
                                     "Redo enabled", lambda window: undone()),
                                    (visit, f"loads the page {ICON_PAGE}", lambda window: find(session.windows(), titled(ICON_PAGE))),
                                    (open_history, f"the History menu lists {ICON_PAGE} with its underscores and its icon",
                                     lambda window: bool(history.get("entry") and history["entry"]["icon"])),
                                    (read_default_icon, f"the History menu lists {EARLIER_PAGE}, which has no favicon, "
                                     "with Firefox's default page icon in light colors for the dark menus of the top bar",
                                     lambda window: light_default_icon()),
                                    (reopen_history, f"opened again, the History menu always lists {ICON_PAGE} before "
                                     f"{EARLIER_PAGE}, which was visited earlier", lambda window: reopened_in_order()),
                                    (reopen_closed_tabs, f"opened again, Recently Closed Tabs always shows the icon of the "
                                     f"closed tab of {ICON_PAGE}",
                                     lambda window: bool(history.get("closed")) and all(history["closed"])),
                                    (open_bookmark, f"the Bookmarks Toolbar menu lists the bookmark of {ICON_PAGE} with its icon "
                                     "the first time it opens", lambda window: bool(history.get("bookmark") and history["bookmark"]["icon"])),
                                    (read_exported("end"), "the items of File, Edit, View, Tools and Help keep their IDs "
                                     "while History and Bookmarks list their entries and their submenus open",
                                     lambda window: kept_ids(exported.get("start"), exported.get("end"), static)),
                                    (zoom_text_only, "clicks on Zoom Text Only in View > Zoom give it a check mark and "
                                     "remove it (global-menu-item-marks.patch)",
                                     lambda window: toggled(history.get("zoom"))),
                                    (basic_page_style, "a click on Basic Page Style in View > Page Style, which has the "
                                     "radio mark, leaves the mark there", lambda window: toggled(history.get("page_style"))),
                                    (["File", "New Window"], "opens a second window", more_windows(session)),
                                    (open_history_in_new_window, "in the new window, a click opens the History menu with "
                                     "no item selected", lambda window: nothing_selected_in_new_window())])
    finally:
        server.terminate()
        if "labels" in history and not (history["entry"] and history["entry"]["icon"]):
            checks.check(f"the History menu had the entries {history['labels']}, {ICON_PAGE} as {history['entry']}", False)
        if "closed" in history and not (history["closed"] and all(history["closed"])):
            checks.check(f"the entry of the closed tab in Recently Closed Tabs showed its icon as {history['closed']}, "
                         f"the menu last as {history.get('closed_last')}", False)
        if "new_window" in history and not nothing_selected_in_new_window():
            checks.check(f"in the new window, the History menu was {history['new_window']}", False)
        if "default_icon" in history and not light_default_icon():
            checks.check(f"the default page icon of {EARLIER_PAGE} had the mean luminance {history['default_icon']}", False)
        if "reopened" in history and not reopened_in_order():
            checks.check(f"the History menu showed its entries in the orders {history['reopened']}", False)
        if "bookmarks" in history and not (history["bookmark"] and history["bookmark"]["icon"]):
            checks.check(f"the Bookmarks menu had the items {history['bookmarks']}", False)
        start = exported.get("start")
        if start and not disabled_submenus(start, closed):
            checks.check(f"Firefox exported the submenus of History as {[snapshot_properties(start).get(p) for p in closed]}",
                         False)
        if start and not submenus_without_placeholders(start, folders):
            checks.check(f"Firefox exported the placeholder items {placeholder_items(start)} and the bookmark folders as "
                         f"{[snapshot_properties(start).get(p) for p in folders]}", False)
        if "other_bookmarks" in history and history["other_bookmarks"] != ["(Empty) (disabled)"]:
            checks.check(f"Other Bookmarks showed the items {history['other_bookmarks']}", False)
        for key in ("edit_start", "edit_typed", "edit_undone"):
            if key in history and not (edit_start() and undone()):
                checks.check(f"Edit showed the items, True for disabled, {history[key]} at {key}", False)
        for key in ("zoom", "page_style"):
            if key in history and not toggled(history[key]):
                checks.check(f"the expected marks and the ones found after each step of {key} were {history[key]}", False)
        if "end" in exported and not kept_ids(start, exported["end"], static):
            checks.check(f"the items which both menus had and the items with a new ID were "
                         f"{changed_ids(start, exported['end'], static)}", False)


class Marionette:
    """A client of the Marionette protocol of Firefox and Thunderbird, which an application started with --marionette
    and MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1 serves on port 2828, for scripts in the context of its windows."""

    def __init__(self, port=2828, timeout=60):
        end = time.monotonic() + timeout
        while True:
            try:
                self.socket = socket.create_connection(("127.0.0.1", port), timeout=30)
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(1)
        self.buffer = b""
        self.id = 0
        self._read()
        self.command("WebDriver:NewSession", {})
        self.command("Marionette:SetContext", {"value": "chrome"})

    def _read(self):
        while b":" not in self.buffer:
            self.buffer += self.socket.recv(65536)
        length, rest = self.buffer.split(b":", 1)
        while len(rest) < int(length):
            rest += self.socket.recv(65536)
        self.buffer = rest[int(length):]
        return json.loads(rest[:int(length)])

    def command(self, name, parameters):
        self.id += 1
        data = json.dumps([0, self.id, name, parameters]).encode()
        self.socket.sendall(str(len(data)).encode() + b":" + data)
        while True:
            message = self._read()
            if message[0] == 1 and message[1] == self.id:
                if message[2]:
                    raise RuntimeError(f"{name}: {message[2]}")
                return message[3]

    def use_window(self, uri):
        """Runs the scripts in the window whose document has the given URI."""
        for handle in self.command("WebDriver:GetWindowHandles", {}):
            self.command("WebDriver:SwitchToWindow", {"handle": handle})
            if self.run("return document.documentURI;") == uri:
                return
        raise RuntimeError(f"no window {uri}")

    def run(self, script):
        return self.command("WebDriver:ExecuteScript", {"script": script, "args": []})["value"]


@test
def global_menu_firefox_shortcuts(session, checks, out_dir):
    """The shortcut which Firefox exports for New Window in its File menu follows the one which the user sets on
    about:keyboard, although Firefox then changes only the key element, which is outside of the menu bar
    (global-menu-item-shortcuts.patch): Ctrl+N at the start, the customized one, none once it is removed, and Ctrl+N again
    once it is reset. Marionette calls the functions which about:keyboard calls."""
    install_global_menu(session)
    session.login()
    session.call("spawnCommandLine", "env MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1 firefox --marionette about:blank")
    window = shown_window(session, None, lambda w: "Firefox" in (w["title"] or ""), 60)
    checks.check("Firefox opened a window", bool(window), str(window_summary(window)))
    if not window:
        return {}
    wait_menu(session, lambda s: "File" in s["titles"], 30)
    marionette = Marionette()
    marionette.use_window("chrome://browser/content/browser.xhtml")
    found = {}
    for step, call, expected in (
            ("at the start", None, {"control", "n"}),
            ("once it is customized", 'changeKey("key_newNavigator", {modifiers: "accel,alt", key: "Y"})', {"control", "alt", "y"}),
            ("once it is removed", 'clearKey("key_newNavigator")', set()),
            ("once it is reset", 'resetKey("key_newNavigator")', {"control", "n"})):
        if call:
            marionette.run('ChromeUtils.importESModule("moz-src:///browser/components/customkeys/CustomKeys.sys.mjs")'
                           f".CustomKeys.{call};")
        shortcut = wait_shortcut(session, ("File", "New Window"), expected)
        found[step] = sorted(shortcut or [])
        checks.check(f"Firefox exports the shortcut of New Window {step} as {sorted(expected)}", shortcut == expected,
                     str(shortcut))
    return found


# The state of Thunderbird's menu bar toolbar in a window: whether it is collapsed, whether it is visible, its height,
# and the activations of the menu bar, which shows it, since the last call, which Alt alone causes. A collapsed toolbar
# keeps a height, but takes no space in the window.
THUNDERBIRD_MENUBAR = """
const toolbar = document.getElementById("toolbar-menubar");
if (!window.sessionTestMenubarLog) {
  window.sessionTestMenubarLog = [];
  window.addEventListener("DOMMenuBarActive", () => window.sessionTestMenubarLog.push("active"), true);
}
return {collapsed: toolbar.collapsed, visible: toolbar.checkVisibility({visibilityProperty: true}),
        height: Math.round(toolbar.getBoundingClientRect().height),
        activated: window.sessionTestMenubarLog.splice(0).length};
"""


# The label of the item which global_menu_thunderbird adds to the Tools menu with THUNDERBIRD_COMMAND_ITEM.
COMMAND_ITEM_LABEL = "Session Test Command"

# Adds a disabled command element with a label to the main window, and to the Tools menu an item without a label of its
# own, which takes the label from the command, as the items which Nostalgy++ adds. The command counts its runs.
THUNDERBIRD_COMMAND_ITEM = """
const command = document.createXULElement("command");
command.id = "sessionTestCommand";
command.setAttribute("label", "%s");
command.setAttribute("disabled", "true");
command.addEventListener("command", () => {
  window.sessionTestCommandRuns = (window.sessionTestCommandRuns ?? 0) + 1;
});
document.documentElement.appendChild(command);
const item = document.createXULElement("menuitem");
item.id = "sessionTestCommandItem";
item.setAttribute("command", "sessionTestCommand");
document.getElementById("taskPopup").appendChild(item);
""" % COMMAND_ITEM_LABEL


# The label of the check item which global_menu_thunderbird adds to the Tools menu with THUNDERBIRD_CHECK_ITEM.
CHECK_ITEM_LABEL = "Session Test Check"

# Adds an unchecked check item to the Tools menu.
THUNDERBIRD_CHECK_ITEM = """
const item = document.createXULElement("menuitem");
item.id = "sessionTestCheckItem";
item.setAttribute("label", "%s");
item.setAttribute("type", "checkbox");
document.getElementById("taskPopup").appendChild(item);
""" % CHECK_ITEM_LABEL


# The label of the item which global_menu_thunderbird adds to the Tools menu with THUNDERBIRD_SHORTCUT_ITEM.
SHORTCUT_ITEM_LABEL = "Session Test Shortcut"

# Adds a key element with the shortcut Ctrl+Alt+Y to the main window, and an item which names it to the Tools menu.
THUNDERBIRD_SHORTCUT_ITEM = """
const keyset = document.createXULElement("keyset");
const key = document.createXULElement("key");
key.id = "sessionTestKey";
key.setAttribute("key", "Y");
key.setAttribute("modifiers", "accel,alt");
keyset.appendChild(key);
document.documentElement.appendChild(keyset);
const item = document.createXULElement("menuitem");
item.id = "sessionTestShortcutItem";
item.setAttribute("label", "%s");
item.setAttribute("key", "sessionTestKey");
document.getElementById("taskPopup").appendChild(item);
""" % SHORTCUT_ITEM_LABEL


# Adds an empty text field to the main window, at the end of its status bar, for the Cut and Copy items of the Edit menu.
THUNDERBIRD_TEXT_FIELD = """
const field = document.createElementNS("http://www.w3.org/1999/xhtml", "input");
field.id = "sessionTestField";
(document.getElementById("status-bar") ?? document.getElementById("messengerBody")).appendChild(field);
"""


# The preferences of the Thunderbird profile of global_menu_thunderbird: Local Folders, the account which holds the
# folders on the computer, so that the Folder menu lists folders, and no window which offers to set up an account.
THUNDERBIRD_PREFS = """
user_pref("mail.provider.suppress_dialog_on_startup", true);
user_pref("mail.accountmanager.accounts", "account1");
user_pref("mail.accountmanager.localfoldersserver", "server1");
user_pref("mail.account.account1.server", "server1");
user_pref("mail.server.server1.type", "none");
user_pref("mail.server.server1.hostname", "Local Folders");
user_pref("mail.server.server1.userName", "nobody");
user_pref("mail.server.server1.name", "Local Folders");
user_pref("mail.server.server1.directory-rel", "[ProfD]Mail/Local Folders");
"""


@test
def global_menu_thunderbird(session, checks, out_dir):
    """Thunderbird exports its menu with the preferences of thunderbird/policies.json, with the access keys of its
    menus as mnemonics (global-menu-mnemonics.patch of patches/thunderbird/), and the icons of its menu items, like the
    ones of the folders in Go > Folder, which a menu has only once it is first shown (global-menu-icons.patch), drawn
    for the dark menus of the top bar, so that the icon of Trash, in the text color of the menu, is light. Items without
    an icon of their own, like the plain items of the Go menu, have none, and the checked items of View > Layout, like
    Classic View, show only the check or radio mark of the top bar, without the check mark which Thunderbird's own menus
    draw as their icon. The menu bar toolbar stays collapsed
    (collapse-menubar-toolbar-with-global-menu.patch): two taps of Alt, which open and close the menu of the
    application's name, do not show the menu bar in the window, nor does a menu which the global menu opens, and View >
    Toolbars does not list the menu bar. A message opened from a file, in a window of its own, does not show the menu
    bar toolbar either. The top bar names the application Thunderbird, as its desktop file does with
    desktop-name.patch, and not Thunderbird Mail. Thunderbird exports a quit action (quit-action.patch), and Quit in the
    menu of the application's name quits it with both windows. Marionette reads the state of the windows.

    Thunderbird exports a disabled item as disabled (global-menu-disabled-items.patch), such as the submenus Attachments
    of the Message menu and Postpone Task of Events and Tasks without a selected message or task, so the Message menu
    shows its submenus. It exports a submenu which it has not filled yet, such as Move To and Copy To of the Message
    menu, without a placeholder item (global-menu-no-placeholder-items.patch), and updates the exported items in place
    when its menus change (global-menu-incremental-model.patch and global-menu-reuse-items.patch), so the items of File,
    Edit, View, Tools and Help keep their IDs while Go, View and their submenus open.

    An item of the Tools menu without a label of its own, whose command element has a label and is disabled, as
    add-ons like Nostalgy++ add them, shows that label and is disabled when Tools first opens, and is enabled when Tools
    opens again after its command was enabled, where a click runs the command (global-menu-command-items.patch). The
    Edit menu shows Cut and Copy disabled while an empty text field has the focus, and enabled once its text is
    selected, so Thunderbird updates its edit commands also for the Edit menu which the top bar opens.

    The marks of the check and radio items follow their elements also when nothing else of the menus changes
    (global-menu-item-marks.patch): with Unified Folders shown too, a click on All Folders in View > Folders hides all
    folders and removes its check mark, and the next one brings both back. A click on Wide View in View > Layout moves
    the radio mark to it, and another click on it leaves the mark there. A check item of the Tools menu which a script
    checks shows its mark, and a click removes it. The shortcut of an item of the Tools menu follows its key element,
    which is outside of the menu bar, when the modifiers of the element change, and the item has none once it names no
    key element."""
    profile = pathlib.Path.home() / "thunderbird-profile"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "user.js").write_text(THUNDERBIRD_PREFS)
    # Each empty file in the directory of Local Folders is a folder.
    folders = profile / "Mail/Local Folders"
    folders.mkdir(parents=True, exist_ok=True)
    for name in ("Inbox", "Sent", "Trash"):
        (folders / name).touch()
    thunderbird = f"thunderbird --profile {profile}"
    marionette = {}
    state = {}
    # The menu which Thunderbird exports, read at the start and after Go, View and their submenus opened.
    exported = {}
    disabled = [("Message", "Attachments"), ("Events and Tasks", "Postpone Task")]
    unfilled = [("Message", "Move To"), ("Message", "Copy To")]
    message_submenus = ["Forward As", "Attachments", "Tag", "Mark", "Move To", "Copy To"]
    static = ("File", "Edit", "View", "Tools", "Help")

    def read_exported(name):
        return lambda window: exported.update({name: exported_snapshot(session)})

    def open_message(window):
        click_path(session, ["Message"])

        def submenus(found):
            return [item["label"] for item in found["items"] or [] if isinstance(item, dict)]
        found = wait_menu(session, lambda s: s["open"] == "Message" and set(message_submenus) <= set(submenus(s)), 5)
        state["message_submenus"] = submenus(found)
        close_menus(session)

    def menubar(uri="chrome://messenger/content/messenger.xhtml"):
        if "client" not in marionette:
            marionette["client"] = Marionette()
        marionette["client"].use_window(uri)
        return marionette["client"].run(THUNDERBIRD_MENUBAR)

    def hidden(found):
        return bool(found) and found["collapsed"] and not found["visible"] and found["activated"] == 0

    def main_window(script):
        if "client" not in marionette:
            marionette["client"] = Marionette()
        marionette["client"].use_window("chrome://messenger/content/messenger.xhtml")
        return marionette["client"].run(script)

    def tools_item(found):
        return next((item for item in found["items"] or [] if isinstance(item, str) and
                     item_label(item) == COMMAND_ITEM_LABEL), None)

    def command_item(window):
        # An item of the Tools menu without a label of its own, whose command element has the label and is disabled, as
        # add-ons like Nostalgy++ add them. The window's menus give the item the label and the disabled state of its
        # command when they open, see nsXULPopupManager::UpdateMenuItems().
        main_window(THUNDERBIRD_COMMAND_ITEM)
        click_path(session, ["Tools"])
        state["command_item"] = tools_item(wait_menu(session, tools_item, 5))
        close_menus(session)

    def edit_items(found):
        return {item_label(item): item.endswith(" (disabled)") for item in found["items"] or [] if isinstance(item, str)}

    def cut_copy(window):
        # A text field in the main window, which has the focus: Cut and Copy are disabled while it is empty, and enabled
        # once its text is selected. Thunderbird updates its edit commands when the Edit menu opens, see
        # InitEditMessagesMenu().
        main_window(THUNDERBIRD_TEXT_FIELD)
        for key, script, enabled in (("empty", "", False), ("selected", "field.value = 'abc'; field.select();", True)):
            main_window(f"const field = document.getElementById('sessionTestField'); field.focus(); {script}")
            click_path(session, ["Edit"])
            state[f"edit_{key}"] = edit_items(wait_menu(session, lambda s, enabled=enabled: s["open"] == "Edit" and all(
                edit_items(s).get(label) is (not enabled) for label in ("Cut", "Copy")), 5))
            close_menus(session)

    def cut_copy_follow():
        return all(state.get("edit_empty", {}).get(label) is True and state.get("edit_selected", {}).get(label) is False
                   for label in ("Cut", "Copy"))

    def enabled_command_item(window):
        # Once its command is enabled, the item is enabled the next time Tools opens, and a click runs the command.
        main_window('document.getElementById("sessionTestCommand").removeAttribute("disabled");')
        click_path(session, ["Tools"])
        state["enabled_command_item"] = tools_item(
            wait_menu(session, lambda s: tools_item(s) == COMMAND_ITEM_LABEL, 5))
        if state["enabled_command_item"] == COMMAND_ITEM_LABEL:
            session.call("clickGlobalMenuItem", COMMAND_ITEM_LABEL)
        close_menus(session)
        state["command_runs"] = wait_for(lambda: main_window("return window.sessionTestCommandRuns ?? 0;"), 5) or 0

    def marks(ids):
        # The marks of the elements with the given IDs in the main window, by the label given for each.
        found = main_window(f"return {json.dumps(list(ids.values()))}.map("
                            "id => document.getElementById(id).hasAttribute('checked'));")
        return dict(zip(ids, found))

    def click_toggles(key, menus, ids, steps):
        # Clicks an item of the menu at the path menus for each of steps, (label, checked), with checked the labels of
        # the items which have a mark afterwards.
        for label, checked in steps:
            click_path(session, [*menus, label])
            close_menus(session)
            expected = {item: item in checked for item in ids}
            state.setdefault(key, []).append((expected, toggle_marks(session, menus, expected, lambda: marks(ids))))

    def folder_views(window):
        # A new profile shows All Folders alone, and its item is disabled then. Once Unified Folders is shown too, the
        # clicks on All Folders change nothing but its mark in the menus.
        click_toggles("folder_views", ["View", "Folders"],
                      {"All Folders": "menu_allFolders", "Unified Folders": "menu_smartFolders"},
                      [("Unified Folders", ("All Folders", "Unified Folders")), ("All Folders", ("Unified Folders",)),
                       ("All Folders", ("All Folders", "Unified Folders"))])

    def layouts(window):
        click_toggles("layouts", ["View", "Layout"],
                      {"Classic View": "messagePaneClassic", "Wide View": "messagePaneWide",
                       "Vertical View": "messagePaneVertical"},
                      [("Wide View", ("Wide View",)), ("Wide View", ("Wide View",))])

    def check_item(window):
        ids = {CHECK_ITEM_LABEL: "sessionTestCheckItem"}
        for script, checked in ((THUNDERBIRD_CHECK_ITEM, False),
                                ('document.getElementById("sessionTestCheckItem").setAttribute("checked", "true");', True)):
            main_window(script)
            expected = {CHECK_ITEM_LABEL: checked}
            state.setdefault("check_item", []).append(
                (expected, toggle_marks(session, ["Tools"], expected, lambda: marks(ids))))
        click_toggles("check_item", ["Tools"], ids, [(CHECK_ITEM_LABEL, ())])

    def shortcut_item(window):
        state["shortcuts"] = []
        for script, expected in (
                (THUNDERBIRD_SHORTCUT_ITEM, {"control", "alt", "y"}),
                ('document.getElementById("sessionTestKey").setAttribute("modifiers", "accel,shift");', {"control", "shift", "y"}),
                ('document.getElementById("sessionTestShortcutItem").removeAttribute("key");', set())):
            main_window(script)
            state["shortcuts"].append((expected, wait_shortcut(session, ("Tools", SHORTCUT_ITEM_LABEL), expected)))

    def shortcuts_follow():
        return bool(state.get("shortcuts")) and all(expected == found for expected, found in state["shortcuts"])

    def tap_alt_twice(window):
        menubar()
        session.call("movePointerAway")
        app = menu_state(session)["titles"][0]
        session.press("Alt_L")
        wait_menu(session, lambda s: s["open"] == app, 5)
        session.press("Alt_L")
        wait_menu(session, lambda s: s["open"] is None, 5)
        time.sleep(1)
        state["alt"] = menubar()

    def open_file(window):
        click_path(session, ["File"])
        time.sleep(1)
        close_menus(session)
        time.sleep(1)
        state["file"] = menubar()

    def open_submenu(items, label):
        return next((item for item in items or [] if item["label"] == label and "items" in item), None)

    def local_folders(found):
        folder = open_submenu(found["layout"], "Folder") or {}
        return (open_submenu(folder.get("items"), "Local Folders") or {}).get("items", [])

    def icons(window):
        click_path(session, ["Go"])
        found = wait_menu(session, lambda s: s["open"] == "Go", 5)
        plain = {item for item in found["items"] or [] if isinstance(item, str) and item != "---"}
        state["plain"] = [item["label"] for item in found["layout"] or [] if item["label"] in plain and item["icon"]]
        close_menus(session)
        click_path(session, ["Go", "Folder", "Local Folders"])
        found = wait_menu(session, lambda s: any(item["icon"] for item in local_folders(s)), 10)
        state["folders"] = local_folders(found)
        state["go"] = found["layout"]
        state["trash"] = ink_lightness(wait_for(lambda: menu_item_icon(session, "Trash"), 5))
        close_menus(session)

    def folder_icons():
        folders = state.get("folders") or []
        return any(item["label"] == "Trash" and item["icon"] for item in folders) and (state.get("trash") or 0) > 0.5

    def checked_icons(window):
        click_path(session, ["View", "Layout"])
        wait_menu(session, lambda s: open_submenu(s["layout"], "Layout"), 5)

        def checked(found):
            items = (open_submenu(found["items"], "Layout") or {}).get("items", [])
            labels = {item[4:] for item in items if isinstance(item, str) and item.startswith("[x] ")}
            layout = (open_submenu(found["layout"], "Layout") or {}).get("items", [])
            return sorted(labels), [item["label"] for item in layout if item["label"] in labels and item["icon"]]

        # Thunderbird exports the icons of a menu once it first showed the menu, so they have some seconds to arrive.
        found = wait_menu(session, lambda s: checked(s)[1], 5)
        state["checked"], state["checked_icons"] = checked(found)
        close_menus(session)

    def toolbars(window):
        click_path(session, ["View", "Toolbars"])
        submenu = open_submenu(wait_menu(session, lambda s: open_submenu(s["layout"], "Toolbars"), 5)["layout"],
                               "Toolbars") or {}
        state["toolbars"] = [item["label"] for item in submenu.get("items", [])]
        close_menus(session)

    def message_window(window):
        message = pathlib.Path.home() / "message.eml"
        message.write_text("From: Sender <sender@example.com>\r\nTo: Recipient <recipient@example.com>\r\n"
                           "Subject: Message in a window\r\nDate: Sat, 28 Nov 2026 12:00:00 +0100\r\n"
                           "Content-Type: text/plain\r\n\r\nThe body.\r\n")
        session.call("spawnCommandLine", f"{thunderbird} {message}")
        opened = shown_window(session, None, lambda w: "Message in a window" in (w["title"] or ""), 30)
        time.sleep(2)
        state["message"] = menubar("chrome://messenger/content/messageWindow.xhtml") if opened else None

    def exports_quit():
        return session.eval("imports.gi.Shell.AppSystem.get_default().lookup_app('thunderbird.desktop')"
                            "?.action_group?.has_action('app.quit') ?? false")

    def quit_thunderbird(window):
        count = len(session.windows("thunderbird.desktop"))
        click_path(session, [menu_state(session)["titles"][0], "Quit" if count == 1 else f"Quit {count} Windows"])

    try:
        return electron_or_browser(
            session, checks, "Thunderbird", f"env MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1 {thunderbird} --marionette",
            "Thunderbird", ["File", "Edit", "View", "Go", "Message", "Events and Tasks", "Tools", "Help"], "f",
            [(lambda window: None, "the top bar names the application Thunderbird, without a description",
              lambda window: menu_state(session)["titles"][0] == "Thunderbird"),
             (read_exported("start"), "exports Attachments of the Message menu and Postpone Task of Events and Tasks, "
              "without a selected message or task, as disabled submenus",
              lambda window: disabled_submenus(exported.get("start"), disabled)),
             (lambda window: None, "exports Move To and Copy To of the Message menu, which it fills only when they open, "
              "as submenus without a placeholder item",
              lambda window: submenus_without_placeholders(exported.get("start"), unfilled)),
             (open_message, f"the Message menu shows its submenus {', '.join(message_submenus)}, disabled without a "
              "selected message", lambda window: set(message_submenus) <= set(state.get("message_submenus") or [])),
             (tap_alt_twice, "two taps of Alt do not show the menu bar in the window",
              lambda window: hidden(state.get("alt"))),
             (open_file, "a menu which the global menu opens does not show the menu bar toolbar",
              lambda window: hidden(state.get("file"))),
             (icons, "Go > Folder > Local Folders shows the icons of the folders, light for the dark menus of the top "
              "bar, and the plain items of the Go menu have no icon",
              lambda window: folder_icons() and state.get("plain") == []),
             (checked_icons, "the checked items of View > Layout show only the check or radio mark of the top bar, "
              "without an icon", lambda window: bool(state.get("checked")) and state.get("checked_icons") == []),
             (toolbars, "View > Toolbars does not list the menu bar",
              lambda window: bool(state.get("toolbars")) and "Menu Bar" not in state["toolbars"]),
             (command_item, "an item of the Tools menu which has only a command element with a label shows that label, "
              "disabled as its command is, when Tools first opens (global-menu-command-items.patch)",
              lambda window: state.get("command_item") == f"{COMMAND_ITEM_LABEL} (disabled)"),
             (enabled_command_item, "once its command is enabled, the item is enabled when Tools opens again, and a "
              "click runs its command", lambda window: state.get("enabled_command_item") == COMMAND_ITEM_LABEL and
              state.get("command_runs") == 1),
             (cut_copy, "with an empty text field focused, Edit shows Cut and Copy disabled, and once the text of the "
              "field is selected, enabled", lambda window: cut_copy_follow()),
             (read_exported("end"), "the items of File, Edit, View, Tools and Help keep their IDs while Go, View and "
              "their submenus open", lambda window: kept_ids(exported.get("start"), exported.get("end"), static)),
             (folder_views, "with Unified Folders shown too, clicks on All Folders in View > Folders remove its check mark "
              "and bring it back (global-menu-item-marks.patch)", lambda window: toggled(state.get("folder_views"))),
             (layouts, "a click on Wide View in View > Layout moves the radio mark to it, and another click leaves it there",
              lambda window: toggled(state.get("layouts"))),
             (check_item, "a check item of the Tools menu shows the mark which a script sets, and a click removes it",
              lambda window: toggled(state.get("check_item"))),
             (shortcut_item, "exports the shortcut of an item of the Tools menu as its key element changes, and none once "
              "the item names no key element", lambda window: shortcuts_follow()),
             (message_window, "a message opened from a file in a window of its own does not show the menu bar toolbar",
              lambda window: hidden(state.get("message"))),
             (lambda window: None, "GNOME Shell finds the quit action of Thunderbird (quit-action.patch)",
              lambda window: wait_for(exports_quit, 10)),
             (quit_thunderbird, "Quit in the menu of the application's name quits Thunderbird with both windows",
              lambda window: wait_for(lambda: not session.windows("thunderbird.desktop") and
                                      not processes(r"^/usr/lib/thunderbird/thunderbird( |$)"), 30))])
    finally:
        for key in ("alt", "file", "message"):
            if key in state and not hidden(state[key]):
                checks.check(f"the menu bar toolbar was {state[key]} after {key}", False)
        if "folders" in state and not (folder_icons() and state.get("plain") == []):
            checks.check(f"Local Folders had the items {state['folders']}, the icon of Trash the mean luminance "
                         f"{state.get('trash')}, and the plain items of the Go menu with an icon were "
                         f"{state.get('plain')}; the Go menu was {state.get('go')}", False)
        if "checked" in state and not (state["checked"] and state.get("checked_icons") == []):
            checks.check(f"View > Layout had the checked items {state['checked']}, of which {state.get('checked_icons')} "
                         "had an icon", False)
        if "toolbars" in state and "Menu Bar" in state["toolbars"]:
            checks.check(f"View > Toolbars listed {state['toolbars']}", False)
        for key in ("edit_empty", "edit_selected"):
            if key in state and not cut_copy_follow():
                checks.check(f"Edit showed the items, True for disabled, {state[key]} with the text field {key}", False)
        if "command_item" in state and state["command_item"] != f"{COMMAND_ITEM_LABEL} (disabled)":
            checks.check(f"Tools showed the item of the command as {state['command_item']}", False)
        if "enabled_command_item" in state and not (state["enabled_command_item"] == COMMAND_ITEM_LABEL and
                                                     state.get("command_runs") == 1):
            checks.check(f"Tools showed the item of the enabled command as {state['enabled_command_item']}, and the "
                         f"command ran {state.get('command_runs')} times", False)
        if "shortcuts" in state and not shortcuts_follow():
            checks.check(f"the expected shortcuts and the exported ones were {state['shortcuts']}", False)
        for key in ("folder_views", "layouts", "check_item"):
            if key in state and not toggled(state[key]):
                checks.check(f"the expected marks and the ones found after each step of {key} were {state[key]}", False)
        start = exported.get("start")
        if start and not disabled_submenus(start, disabled):
            checks.check(f"Thunderbird exported the submenus {[snapshot_properties(start).get(p) for p in disabled]}", False)
        if start and not submenus_without_placeholders(start, unfilled):
            checks.check(f"Thunderbird exported the placeholder items {placeholder_items(start)} and the submenus "
                         f"{[snapshot_properties(start).get(p) for p in unfilled]}", False)
        if "message_submenus" in state and not set(message_submenus) <= set(state["message_submenus"]):
            checks.check(f"the Message menu showed the submenus {state['message_submenus']}", False)
        if "end" in exported and not kept_ids(start, exported["end"], static):
            checks.check(f"the items which both menus had and the items with a new ID were "
                         f"{changed_ids(start, exported['end'], static)}", False)


@test
def global_menu_libreoffice(session, checks, out_dir):
    """LibreOffice Writer exports its menu bar through gtk_shell1 with a GMenuModel, and New Window in its Window menu
    opens a window."""
    # The dialogs of a first start would move the focus away from the document's window, as a new profile has them.
    version = re.search(r"LibreOffice (\d+\.\d+)", subprocess.run(["soffice", "--version"], capture_output=True,
                                                                  text=True).stdout)
    profile = pathlib.Path.home() / ".config/libreoffice/4/user"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        '<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse">'
        '<value>false</value></prop></item>\n'
        '<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="ShowTipOfTheDay" oor:op="fuse">'
        '<value>false</value></prop></item>\n'
        '<item oor:path="/org.openoffice.Setup/Product"><prop oor:name="ooSetupLastVersion" oor:op="fuse">'
        f'<value>{version.group(1) if version else ""}</value></prop></item>\n'
        '</oor:items>\n')
    # With a new profile, LibreOffice restarts itself at its first start, and can then show a splash screen which uses the activation
    # token, so the window of the document would have no focus. --nologo turns the splash screen off.
    # See: https://bugs.documentfoundation.org/show_bug.cgi?id=175058
    return electron_or_browser(session, checks, "LibreOffice", "env SAL_USE_VCLPLUGIN=gtk3 soffice --writer --norestore --nologo",
                               "LibreOffice Writer", None, "f", [(["Window", "New Window"], "opens a second window",
                                                                  more_windows(session))])


def quit_browser(session, checks, app, name, process, saved, dock=False, count=7):
    """Opens count windows of a browser, each on a workspace of its own and with a page, checks that the browser exports
    a quit action, chooses Quit in the menu of the application's name in the top bar, or with dock in the menu of its
    icon in the Ubuntu Dock, and checks that the next start restores every window to its workspace. process is a
    regular expression for the command line of the browser's processes, and saved() returns whether the browser saved
    its session for the next start. The default count is more than the 5 windows which Firefox restores of those closed
    one by one until it quits."""
    home = pathlib.Path.home()
    pages = home / "pages"
    opened = [(i + 1, f"page-{i + 1}") for i in range(count)]
    write_pages(pages, [page for _, page in opened])
    server = serve(pages)
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{app}']")
    if not dock:
        install_global_menu(session)
    url = f"localhost:{WEB_PORT}"
    try:
        session.login()
        for workspace, page in opened:
            session.call("activateWorkspace", workspace)
            known = {w["id"] for w in session.windows(app)}
            session.call("clickDockIcon", app)
            if not shown_window(session, app, lambda w: w["id"] not in known, 60):
                checks.check(f"{name}: a window opened on workspace {workspace + 1}", False)
                return {}
            time.sleep(2)
            session.press("l", "Control_L")
            time.sleep(0.5)
            session.type_text(f"{url}/{page}.html\n")
            wait_for(lambda: find(session.windows(app), titled(page)), 30)
        # Both browsers save their sessions within a few seconds of a change.
        time.sleep(5)
        exports = wait_for(lambda: session.eval(f"imports.gi.Shell.AppSystem.get_default().lookup_app('{app}')"
                                                "?.action_group?.has_action('app.quit') ?? false"), 10)
        checks.check(f"{name}: GNOME Shell finds the quit action of the browser", bool(exports))
        before = session.windows(app)
        if dock:
            # The dock shows only the windows of the current workspace with its isolate-workspaces, and also with
            # current-workspace-only of GNOME Shell's application switcher, both of which the configured desktop
            # sets, and with which the click above on a workspace without a window of the browser opened a new one.
            session.gsettings("org.gnome.shell.extensions.dash-to-dock", "isolate-workspaces", "false")
            session.gsettings("org.gnome.shell.app-switcher", "current-workspace-only", "false")
            wait_for(lambda: session.call("dockWindowCount", app) == count, 10)
            started = time.time()
            label = session.call("quitFromDock", app)
            checks.check(f"{name}: the menu of the icon in the dock offers to quit all its windows",
                         label == f"Quit {count} Windows", label)
            where = "in the menu of its icon in the dock"
        else:
            title = menu_state(session)["titles"][0]
            started = time.time()
            click_path(session, [title, f"Quit {count} Windows"])
            where = "in the menu of the application's name"
        gone = wait_for(lambda: not session.windows(app) and not processes(process), 30)
        checks.check(f"{name}: Quit {count} Windows {where} quits it", gone,
                     str([window_summary(w) for w in session.windows(app)]))
        checks.check(f"{name}: the session is saved for the next start", saved())
        crashes = [line for line in session.journal(started) if re.search(r"(SIGTRAP|SIGSEGV|core dumped|Crashpad)", line)]
        checks.check(f"{name}: nothing crashed", not crashes, str(crashes[:5]))

        session.call("activateWorkspace", count + 2)
        session.call("clickDockIcon", app)
        wait_for(lambda: session.windows(app), 60)
        time.sleep(8)
        after = session.windows(app)
        for workspace, page in opened:
            window = find(after, titled(page))
            checks.check(f"{name}: the next start restores the window with {page} to its workspace",
                         window and window["workspace"] == workspace, str([window_summary(w) for w in after]))
        session.logout()
        return {"before": before, "after": after}
    finally:
        server.terminate()


@test
def global_menu_quit_firefox(session, checks, out_dir):
    """Quit in the menu of Firefox's name quits Firefox so that its next start restores all its windows: GNOME Shell
    activates the quit action which Firefox exports with patches/firefox/quit-action.patch. Closing the windows one by
    one makes Firefox restore at most browser.sessionstore.max_windows_undo of them, 5 by default."""
    return quit_browser(session, checks, FIREFOX, "Firefox", r"^/usr/lib/firefox/firefox( |$)", firefox_session_saved)


@test
def dock_quit_firefox(session, checks, out_dir):
    """Quit in the menu of Firefox's icon in the Ubuntu Dock, while the dock shows all of Firefox's windows, quits
    Firefox so that its next start restores all its windows: the dock asks Firefox to quit, with
    patches/gnome-shell-ubuntu-extensions/dock-quit-requests-app-quit.patch, and GNOME Shell activates the quit action
    of patches/firefox/quit-action.patch. The dock otherwise closes the windows one by one, of which Firefox restores at
    most browser.sessionstore.max_windows_undo, 5 by default."""
    return quit_browser(session, checks, FIREFOX, "Firefox", r"^/usr/lib/firefox/firefox( |$)", firefox_session_saved,
                        dock=True)


@test
def global_menu_quit_firefox_warning(session, checks, out_dir):
    """With "Confirm before closing multiple tabs" of Firefox's settings, browser.tabs.warnOnClose, Quit in the menu of
    Firefox's name first shows Firefox's warning about closing its windows, which the quit action of
    patches/firefox/quit-action.patch lets Firefox show. Cancelling the warning with Escape keeps Firefox running with all
    its windows, and confirming it with Return quits Firefox so that its next start restores them."""
    process = r"^/usr/lib/firefox/firefox( |$)"
    pages = pathlib.Path.home() / "pages"
    write_pages(pages, ["page-1", "page-2"])
    server = serve(pages)
    try:
        return quit_firefox_warning(session, checks, process)
    finally:
        server.terminate()


def quit_firefox_warning(session, checks, process):
    """The steps of global_menu_quit_firefox_warning, while its web server runs."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{FIREFOX}']")
    install_global_menu(session)
    session.login()

    def quit_item():
        count = len(session.windows(FIREFOX))
        return "Quit" if count == 1 else f"Quit {count} Windows"

    def gone():
        return wait_for(lambda: not session.windows(FIREFOX) and not processes(process), 30)

    # The first start creates the profile, which then receives the preference.
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", FIREFOX)
    shown_window(session, FIREFOX, lambda w: True, 60)
    time.sleep(5)
    click_path(session, ["Firefox", quit_item()])
    checks.check("with one tab, Quit quits at once", bool(gone()))
    home = pathlib.Path.home()
    profiles = [p.parent for p in [*home.glob(".config/mozilla/firefox/*/prefs.js"), *home.glob(".mozilla/firefox/*/prefs.js")]]
    checks.check("Firefox created a profile", bool(profiles), str(profiles))
    for profile in profiles:
        (profile / "user.js").write_text('user_pref("browser.tabs.warnOnClose", true);\n')

    # The start restores the window of the first start and opens a new one for the launch, two tabs in all.
    session.call("clickDockIcon", FIREFOX)
    before = wait_for(lambda: (lambda ws: ws if len(ws) >= 2 else None)(session.windows(FIREFOX)), 60) or []
    checks.check("the next start opens two windows", len(before) == 2, str([window_summary(w) for w in before]))
    if len(before) != 2:
        return {"before": before}
    for window, page in zip(before, ["page-1", "page-2"]):
        def shown(window=window, page=page):
            return find(session.windows(FIREFOX), lambda w: w["id"] == window["id"] and titled(page)(w))

        # The keys reach the window only once it has the focus, which it receives a moment after its activation, so the
        # address of a page which did not load is typed once more.
        for _attempt in range(2):
            session.call("activateWindow", window["id"])
            wait_for(lambda window=window: find(session.windows(FIREFOX),
                                                lambda w: w["id"] == window["id"] and w["focused"]), 10)
            time.sleep(1)
            session.press("l", "Control_L")
            time.sleep(0.5)
            session.type_text(f"localhost:{WEB_PORT}/{page}.html\n")
            if wait_for(shown, 15):
                break
        checks.check(f"a window shows {page}", bool(shown()), str([window_summary(w) for w in session.windows(FIREFOX)]))
    # Firefox saves its session within a few seconds of a change.
    time.sleep(5)
    before = session.windows(FIREFOX)

    click_path(session, ["Firefox", quit_item()])
    time.sleep(3)
    checks.check("Quit shows the warning, and Firefox keeps running with all its windows",
                 len(session.windows(FIREFOX)) == len(before) and bool(processes(process)),
                 str([window_summary(w) for w in session.windows(FIREFOX)]))
    session.press("Escape")
    time.sleep(3)
    checks.check("cancelling the warning keeps Firefox running with all its windows",
                 len(session.windows(FIREFOX)) == len(before) and bool(processes(process)),
                 str([window_summary(w) for w in session.windows(FIREFOX)]))

    click_path(session, ["Firefox", quit_item()])
    time.sleep(3)
    session.press("Return")
    checks.check("confirming the warning quits Firefox", bool(gone()),
                 str([window_summary(w) for w in session.windows(FIREFOX)]))
    checks.check("the session is saved for the next start", firefox_session_saved())

    session.call("activateWorkspace", 3)
    session.call("clickDockIcon", FIREFOX)
    after = wait_for(lambda: (lambda ws: ws if len(ws) > len(before) else None)(session.windows(FIREFOX)), 60) or \
        session.windows(FIREFOX)
    time.sleep(5)
    after = session.windows(FIREFOX)
    for page in ("page-1", "page-2"):
        checks.check(f"the next start restores the window with {page}", bool(find(after, titled(page))),
                     str([window_summary(w) for w in after]))
    session.logout()
    return {"before": before, "after": after}


# A page which asks before it is left once text was typed into it, and shows the length of the text in its title.
UNSAVED_PAGE = """<!DOCTYPE html><title>unsaved</title><textarea autofocus></textarea><script>
const field = document.querySelector("textarea");
field.addEventListener("input", () => { document.title = `unsaved ${field.value.length}`; });
addEventListener("beforeunload", event => { if (field.value) event.preventDefault(); });
</script>
"""


@test
def global_menu_quit_firefox_unsaved(session, checks, out_dir):
    """With three windows, each on a workspace of its own, the second of which has a page with text typed into it, Quit
    in the menu of Firefox's name shows the page's question whether to leave it before any window closes, as the quit
    action of patches/firefox/quit-action.patch quits Firefox as a whole. Staying on the page keeps all three windows
    and the text. GNOME Shell otherwise closes the windows one by one, and only the window of that page stays. Leaving
    the page the next time quits Firefox so that its next start restores all three windows."""
    pages = pathlib.Path.home() / "pages"
    write_pages(pages, ["page-1", "page-3"])
    (pages / "unsaved.html").write_text(UNSAVED_PAGE)
    server = serve(pages)
    try:
        return quit_firefox_unsaved(session, checks, r"^/usr/lib/firefox/firefox( |$)")
    finally:
        server.terminate()


def quit_firefox_unsaved(session, checks, process):
    """The steps of global_menu_quit_firefox_unsaved, while its web server runs."""
    opened = [(1, "page-1"), (2, "unsaved"), (3, "page-3")]
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{FIREFOX}']")
    install_global_menu(session)
    session.login()

    def summaries():
        return str([window_summary(w) for w in session.windows(FIREFOX)])

    def shown(title):
        return find(session.windows(FIREFOX), titled(title))

    def activate_unsaved():
        window = shown("unsaved")
        session.call("activateWindow", window["id"])
        wait_for(lambda: (shown("unsaved") or {}).get("focused"), 10)
        time.sleep(1)

    for workspace, page in opened:
        session.call("activateWorkspace", workspace)
        known = {w["id"] for w in session.windows(FIREFOX)}
        session.call("clickDockIcon", FIREFOX)
        if not shown_window(session, FIREFOX, lambda w, known=known: w["id"] not in known, 60):
            checks.check(f"a window opened on workspace {workspace + 1}", False, summaries())
            return {}
        time.sleep(2)
        session.press("l", "Control_L")
        time.sleep(0.5)
        session.type_text(f"localhost:{WEB_PORT}/{page}.html\n")
        checks.check(f"a window shows {page}", bool(wait_for(lambda page=page: shown(page), 30)), summaries())
        if page == "unsaved":
            time.sleep(1)
            session.type_text("abc")
            checks.check("the page has the typed text", bool(wait_for(lambda: shown("unsaved 3"), 10)), summaries())
    # Firefox saves its session within a few seconds of a change.
    time.sleep(5)
    before = session.windows(FIREFOX)

    click_path(session, ["Firefox", "Quit 3 Windows"])
    time.sleep(5)
    checks.check("Quit keeps all three windows open while the page asks", len(session.windows(FIREFOX)) == 3, summaries())
    if not shown("unsaved"):
        return {"before": before}
    activate_unsaved()
    session.press("Escape")
    time.sleep(3)
    session.type_text("d")
    checks.check("staying on the page keeps its text, and more can be typed", bool(wait_for(lambda: shown("unsaved 4"), 10)),
                 summaries())
    checks.check("staying on the page keeps all three windows", len(session.windows(FIREFOX)) == 3 and
                 all(shown(page) for _, page in opened), summaries())

    count = len(session.windows(FIREFOX))
    click_path(session, ["Firefox", "Quit" if count == 1 else f"Quit {count} Windows"])
    time.sleep(5)
    if shown("unsaved"):
        activate_unsaved()
        session.press("Return")
    gone = wait_for(lambda: not session.windows(FIREFOX) and not processes(process), 30)
    checks.check("leaving the page quits Firefox", bool(gone), summaries())
    checks.check("the session is saved for the next start", firefox_session_saved())

    session.call("activateWorkspace", 5)
    session.call("clickDockIcon", FIREFOX)
    wait_for(lambda: all(shown(page) for _, page in opened), 60)
    time.sleep(3)
    after = session.windows(FIREFOX)
    for workspace, page in opened:
        window = find(after, titled(page))
        checks.check(f"the next start restores the window with {page} to its workspace",
                     bool(window) and window["workspace"] == workspace, str([window_summary(w) for w in after]))
    session.logout()
    return {"before": before, "after": after}


@test
def dock_quit_isolated(session, checks, out_dir):
    """With the windows of other workspaces hidden from Ubuntu Dock, which the configured desktop sets, Quit in the menu
    of Ptyxis's icon in the dock closes only the windows of the current workspace while Ptyxis has windows on another
    one, and Ptyxis keeps running with those. Once the windows of the current workspace are all of Ptyxis's windows,
    Quit ends Ptyxis so that its next start restores them: the dock asks Ptyxis to quit, with
    patches/gnome-shell-ubuntu-extensions/dock-quit-requests-app-quit.patch, and GNOME Shell activates the quit action
    of patches/ptyxis/quit-action.patch. Ptyxis leaves a window out of its session once it is closed, the last one too,
    so the windows closed one by one would leave nothing to restore."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}']")
    session.login()
    for workspace in (1, 2):
        session.call("activateWorkspace", workspace)
        known = {w["id"] for w in session.windows(PTYXIS)}
        session.call("clickDockIcon", PTYXIS)
        first = shown_window(session, PTYXIS, lambda w: w["id"] not in known)
        session.call("openNewWindow", PTYXIS)
        shown_window(session, PTYXIS, lambda w: w["id"] not in known and w["id"] != (first or {}).get("id"))
    before = session.windows(PTYXIS)
    placed = sorted(w["workspace"] for w in before)
    checks.check("two windows opened on each of two workspaces", placed == [1, 1, 2, 2],
                 str([window_summary(w) for w in before]))
    if placed != [1, 1, 2, 2]:
        return {"before": before}
    # Ptyxis saves its session 3 seconds after a change.
    time.sleep(5)

    session.call("activateWorkspace", 1)
    time.sleep(1)
    label = session.call("quitFromDock", PTYXIS)
    checks.check("on the first workspace, the menu of the icon in the dock offers to quit its 2 windows",
                 label == "Quit 2 Windows", label)
    closed = wait_for(lambda: (lambda ws: ws if sorted(w["workspace"] for w in ws) == [2, 2] else None)(
        session.windows(PTYXIS)), 15)
    checks.check("Quit closes the windows of the first workspace and leaves those of the second", bool(closed),
                 str([window_summary(w) for w in session.windows(PTYXIS)]))
    time.sleep(3)
    checks.check("Ptyxis keeps running with the windows of the second workspace", bool(processes_of("ptyxis")))
    time.sleep(2)

    session.call("activateWorkspace", 2)
    time.sleep(1)
    label = session.call("quitFromDock", PTYXIS)
    checks.check("on the second workspace, with all of Ptyxis's windows, the menu of the icon in the dock offers to quit "
                 "its 2 windows", label == "Quit 2 Windows", label)
    gone = wait_for(lambda: not session.windows(PTYXIS) and not processes_of("ptyxis"), 15)
    checks.check("Quit ends Ptyxis", bool(gone), str([window_summary(w) for w in session.windows(PTYXIS)]))

    session.call("activateWorkspace", 3)
    session.call("clickDockIcon", PTYXIS)
    new = shown_window(session, PTYXIS, lambda w: w["workspace"] == 3, 30)
    checks.check("the next start opens a new window on the current workspace", bool(new),
                 str([window_summary(w) for w in session.windows(PTYXIS)]))
    time.sleep(2)
    after = session.windows(PTYXIS)
    checks.check("the next start restores the two windows of the second workspace, and none of the first",
                 sorted(w["workspace"] for w in after) == [2, 2, 3], str([window_summary(w) for w in after]))
    session.logout()
    return {"before": before, "after": after}


def launch_from_overview(session, app, text):
    """Launches an application from the overview, by typing text into its search and pressing Return, and returns
    whether the application was the first result."""
    session.eval("Main.overview.show(); true")
    wait_for(lambda: session.eval("Main.overview._shown && !Main.overview._animationInProgress"), 10)
    session.type_text(text)
    found = wait_for(lambda: session.eval(
        "Main.overview._overview.controls._searchController._searchResults._defaultResult?.app?.get_id() ?? null") == app, 10)
    session.press("Return")
    return bool(found)


@test
def overview_launch_focus(session, checks, out_dir):
    """With focus-new-windows set to strict, with which mutter focuses a new window only when the user did nothing else
    since its launch, Ptyxis launched from the overview receives the focus, on an empty workspace and on one where
    another window had the focus. Desktop Icons NG must not activate a window when the overview closes, as mutter counts
    that as activity of the user (patches/gnome-shell-ubuntu-extensions/ding-leave-focus-to-launches.patch). Closed
    without a launch, the overview leaves the focus where it was, and so does a switch to another workspace and back."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{TEXT_EDITOR}']")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()

    def focused():
        return find(session.windows(), lambda w: w["focused"])

    def launch(where):
        known = {w["id"] for w in session.windows(PTYXIS)}
        checks.check(f"{where}, the search of the overview finds Ptyxis first", launch_from_overview(session, PTYXIS, "ptyxis"))
        new = shown_window(session, PTYXIS, lambda w: w["id"] not in known)
        checks.check(f"{where}, Ptyxis launched from the overview receives the focus", bool(new and new["focused"]),
                     f"{window_summary(new)}, focused {window_summary(focused())}")

    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", TEXT_EDITOR)
    editor = shown_window(session, TEXT_EDITOR, lambda w: True, 10)
    checks.check("Text Editor has a window on workspace 2", bool(editor), str(window_summary(editor)))
    if not editor:
        return {}

    session.eval("Main.overview.show(); true")
    wait_for(lambda: session.eval("Main.overview._shown && !Main.overview._animationInProgress"), 10)
    session.eval("Main.overview.hide(); true")
    time.sleep(2)
    checks.check("the overview closed without a launch leaves the focus with the window",
                 (focused() or {}).get("id") == editor["id"], str(window_summary(focused())))
    session.call("activateWorkspace", 2)
    time.sleep(1)
    session.call("activateWorkspace", 1)
    time.sleep(1)
    checks.check("switching to an empty workspace and back returns the focus to the window",
                 (focused() or {}).get("id") == editor["id"], str(window_summary(focused())))

    launch("while a window of Text Editor has the focus")
    session.call("activateWorkspace", 2)
    time.sleep(1)
    launch("on an empty workspace")
    session.logout()
    return {}


def desktop_focused(session):
    """Returns whether a desktop window of Desktop Icons NG has the keyboard focus."""
    return any(w["focused"] for w in session.call("desktopWindows"))


@test
def login_desktop_focus(session, checks, out_dir):
    """After logging in without any window, the overview, which GNOME Shell shows while it starts, is closed, and the
    desktop has the keyboard focus, so that its keys work: Down and Return open the file on it. This holds with Ubuntu's
    extensions alone, and with Just Perfection and V-Shell with this repository's settings, where V-Shell closes the
    overview."""
    desktop = pathlib.Path.home() / "Desktop"
    desktop.mkdir(exist_ok=True)
    (desktop / "on-desktop.txt").write_text("on the desktop\n")
    session.gsettings("org.gnome.shell.extensions.ding", "show-trash", "false")
    session.gsettings("org.gnome.shell.extensions.ding", "show-home", "false")

    for what in ("with Ubuntu's extensions", "with Just Perfection and V-Shell"):
        if what == "with Just Perfection and V-Shell":
            install_top_bar_extensions(session)
        session.login()
        # The extensions change the overview and the focus for a moment after they are enabled.
        time.sleep(5)
        state = session.eval("({overview: Main.overview.visible, modals: Main.modalCount, "
                             "focus: global.display.focus_window?.title ?? null})")
        checks.check(f"{what}, the overview is closed after logging in", state["overview"] is False and state["modals"] == 0, str(state))
        checks.check(f"{what}, the desktop has the keyboard focus after logging in", desktop_focused(session), str(state))
        session.press("Down")
        time.sleep(1)
        session.press("Return")
        opened = wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: "on-desktop.txt" in (w["title"] or "")), 20)
        checks.check(f"{what}, Down and Return on the desktop open the file on it", bool(opened),
                     str([window_summary(w) for w in session.windows()]))
        if opened:
            close_window(session, TEXT_EDITOR, opened)
        session.logout()
    return {}


@test
def launch_focus_window_closed(session, checks, out_dir):
    """With focus-new-windows set to strict, an application clicked in Ubuntu Dock receives the focus also when another
    window closes while it starts, as the splash screen of LibreOffice does. Text Editor starts 4 seconds after the
    click, and meanwhile one of two windows of Ptyxis closes, the one without the focus. Desktop Icons NG must not
    activate the other one then (patches/gnome-shell-ubuntu-extensions/ding-leave-focus-to-launches.patch)."""
    home = pathlib.Path.home()
    (home / "slow.txt").write_text("slow\n")
    write_desktop_file(home / ".local/share/applications", "slow-start", "Slow start",
                       f"sleep 4; exec gnome-text-editor {home}/slow.txt", "StartupNotify=true\n")
    session.gsettings("org.gnome.shell", "favorite-apps", "['slow-start.desktop']")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)
    windows = []
    for _ in range(2):
        session.call("openNewWindow", PTYXIS)
        window = wait_for(lambda: find(session.windows(PTYXIS), lambda w: w["width"] > 0 and w["id"] not in [o["id"] for o in windows]), 20)
        if window:
            windows.append(window)
    checks.check("Ptyxis has two windows", len(windows) == 2, str([window_summary(w) for w in session.windows()]))
    if len(windows) != 2:
        return {}
    closing, focused = windows
    session.call("activateWindow", focused["id"])
    wait_for(lambda: find(session.windows(PTYXIS), lambda w: w["id"] == focused["id"] and w["focused"]), 10)
    time.sleep(1)

    session.call("clickDockIcon", "slow-start.desktop")
    time.sleep(1)
    checks.check("a window closes while the application starts", close_window(session, PTYXIS, closing) and not session.windows(TEXT_EDITOR),
                 str([window_summary(w) for w in session.windows()]))
    opened = shown_window(session, TEXT_EDITOR, lambda w: True)
    checks.check("the window of the application receives the focus", bool(opened and opened["focused"]),
                 str([window_summary(w) for w in session.windows()]))
    session.logout()
    return {}


def command_window(session, checks, title, *command):
    """Opens a window of apps/commandwindow.py, which runs command with an activation token when Return is pressed, and
    focuses it, as the test starts it without an event of the user."""
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/commandwindow.py {title} {' '.join(command)}")
    window = wait_for(lambda: find(session.windows(), lambda w: w["title"] == title and w["width"] > 0), 20)
    if window:
        session.call("activateWindow", window["id"])
        wait_for(lambda: find(session.windows(), lambda w: w["id"] == window["id"] and w["focused"]), 10)
        time.sleep(0.5)
    focused = find(session.windows(), lambda w: w["focused"])
    checks.check(f"the window {title} has the focus", bool(window and focused) and focused["id"] == window["id"], str(window_summary(focused)))


@test
def text_editor_focus(session, checks, out_dir):
    """With focus-new-windows set to strict, the windows of Text Editor receive the focus when it is clicked in Ubuntu
    Dock while it does not run, for a file from a command line while it runs, also one which is open already, and for New
    Window in its menu, with patches/gtk4/application-keep-startup-id.patch and
    patches/gtk4/toplevel-focus-from-menu.patch. The command line runs from apps/commandwindow.py, with an activation
    token as a launcher passes one."""
    home = pathlib.Path.home()
    (home / "one.txt").write_text("one\n")
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{TEXT_EDITOR}']")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)

    def focused():
        return find(session.windows(), lambda w: w["focused"])

    session.call("clickDockIcon", TEXT_EDITOR)
    first = shown_window(session, TEXT_EDITOR, lambda w: True)
    checks.check("clicked in the dock while it does not run, Text Editor receives the focus", bool(first and first["focused"]),
                 str(window_summary(first)))

    for title, what in (("command-1", "a file from a command line, while Text Editor runs,"), ("command-2", "a file which is open already")):
        command_window(session, checks, title, "gnome-text-editor", str(home / "one.txt"))
        session.press("Return")
        opened = shown_window(session, TEXT_EDITOR, lambda w: "one.txt" in (w["title"] or ""))
        checks.check(f"{what} receives the focus", bool(opened and opened["focused"]), f"{window_summary(opened)}, focused {window_summary(focused())}")

    known = {w["id"] for w in session.windows(TEXT_EDITOR)}
    # F10 opens the menu, whose first items choose the colors and the zoom, each group of them one step for Down.
    session.press("F10")
    time.sleep(1)
    for key in ("Down", "Down", "Return"):
        session.press(key)
        time.sleep(0.3)
    new = shown_window(session, TEXT_EDITOR, lambda w: w["id"] not in known)
    checks.check("New Window in the menu opens a window, which receives the focus", bool(new and new["focused"]),
                 str([window_summary(w) for w in session.windows(TEXT_EDITOR)]))
    session.logout()
    return {}


@test
def gtk_activation_token(session, checks, out_dir):
    """A GTK 4 application which activates itself, apps/activationapp.py, presents its window with the focus: for a key
    pressed in another window of it, after it was started with an activation token, after a request with a token, and
    after one whose token no window used, and while it handles a request with a token. This needs
    patches/gtk4/application-keep-startup-id.patch and patches/gtk4/application-clear-startup-id.patch. With GTK alone
    the application sends the token it was started with each time, and with only the first patch that of the last
    request, and mutter ignores a token which was used already or has expired."""
    app_id = "com.example.Activation"
    session.login()
    session.call("activateWorkspace", 1)

    def window(title):
        return find(session.windows(), lambda w: w["title"] == title and w["width"] > 0)

    def check_second_focused(what):
        wait_for(lambda: window("activation-second")["focused"], 5)
        checks.check(f"{what}, its window receives the focus", window("activation-second")["focused"],
                     f"focused {window_summary(find(session.windows(), lambda w: w['focused']))}")

    def activate_itself(what):
        """Presses Return in the first window, for which the application presents the second one."""
        first = window("activation-first")
        session.call("activateWindow", first["id"])
        wait_for(lambda: window("activation-first")["focused"], 10)
        time.sleep(0.5)
        session.press("Return")
        check_second_focused(f"when the application activates itself for a key press {what}")

    command_window(session, checks, "command-1", "python3", f"{APPS_DIR}/activationapp.py")
    session.press("Return")
    opened = wait_for(lambda: window("activation-first") and window("activation-second"), 20)
    checks.check("the application opens its windows", bool(opened), str([window_summary(w) for w in session.windows()]))
    if not opened:
        return {}
    time.sleep(1)
    activate_itself("after it was started with a token")

    command_window(session, checks, "command-2", "gapplication", "action", app_id, "activate-itself")
    session.press("Return")
    check_second_focused("when the application activates itself for a request with a token")
    activate_itself("after a request with a token")

    command_window(session, checks, "command-3", "gapplication", "action", app_id, "nothing")
    session.press("Return")
    # mutter accepts a token for 15 seconds.
    time.sleep(17)
    activate_itself("after a request whose token no window used")
    session.logout()
    return {}


@test
def xdg_open_focus(session, checks, out_dir):
    """With focus-new-windows set to strict, Text Editor receives the focus for a file opened with xdg-open, while it does
    not run, while it runs, and when the file is open already, with patches/glib2.0/gio-pass-activation-token.patch, as
    xdg-open runs gio open. Text Editor launched with gio launch while it does not run opens a window, with
    patches/glib2.0/gio-launch-wait-for-reply.patch, and receives the focus."""
    home = pathlib.Path.home()
    for name in ("one.txt", "two.txt"):
        (home / name).write_text("text\n")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)
    subprocess.run(["gio", "mime", "text/plain", TEXT_EDITOR], check=True, capture_output=True)

    def opened(number, what, command, title):
        command_window(session, checks, f"command-{number}", *command)
        session.press("Return")
        window = shown_window(session, TEXT_EDITOR, lambda w: title in (w["title"] or ""), 10)
        checks.check(f"{what} receives the focus", bool(window and window["focused"]),
                     f"{window_summary(window)}, focused {window_summary(find(session.windows(), lambda w: w['focused']))}")

    opened(1, "a file opened with xdg-open while Text Editor does not run", ("xdg-open", str(home / "one.txt")), "one.txt")
    opened(2, "a file opened with xdg-open while Text Editor runs", ("xdg-open", str(home / "two.txt")), "two.txt")
    opened(3, "a file opened with xdg-open which is open already", ("xdg-open", str(home / "one.txt")), "one.txt")

    subprocess.run(["gapplication", "action", TEXT_EDITOR.removesuffix(".desktop"), "quit"], check=True, capture_output=True)
    stopped = wait_for(lambda: subprocess.run(["busctl", "--user", "status", TEXT_EDITOR.removesuffix(".desktop")],
                                              capture_output=True).returncode != 0, 20)
    checks.check("Text Editor quit", bool(stopped))
    opened(4, "Text Editor launched with gio launch while it does not run", ("gio", "launch", f"/usr/share/applications/{TEXT_EDITOR}"), "")
    session.logout()
    return {}


@test
def ptyxis_xdg_open_focus(session, checks, out_dir):
    """With focus-new-windows set to strict, Text Editor receives the focus for a file opened with xdg-open in Ptyxis while
    it does not run, while it runs, and when the file is open already, also for a program which runs xdg-open longer than 15
    seconds after Return, for which mutter accepts a token. gio open, which xdg-open runs, requests an activation token from
    the terminal, with patches/ptyxis/activation-token-source.patch and patches/glib2.0/gio-request-activation-token.patch.
    The focus of the terminal counts, and not the last key press or click in it, so Text Editor receives the focus also when
    the user returned to the tab with clicks and moved the pointer away. It receives no focus when the user moved to another
    window, also of Ptyxis, or another tab before xdg-open runs, or pressed a key or clicked after the request, and a
    program which does not know the secret of the tab receives no token. Ptyxis is configured with configure-ptyxis.sh, as
    on the desktop."""
    home = pathlib.Path.home()
    for name in ("one.txt", "two.txt", "three.txt", "four.txt", "five.txt", "six.txt", "seven.txt", "eight.txt", "nine.txt", "ten.txt"):
        (home / name).write_text("text\n")
    # Requests a token as gio open does, and opens the file it is given with the token 3 seconds later.
    (home / "late.sh").write_text("""rm -f late-token
IFS=, read -r name path secret <<< "$ACTIVATION_TOKEN_SOURCE"
request() { gdbus call --session --dest "$name" --object-path "$path" --method org.gnome.ActivationTokenSource.RequestToken "$1" | cut -d "'" -f 2; }
request wrong > wrong-token
token=$(request "$secret")
echo "$token" > late-token
sleep 3
XDG_ACTIVATION_TOKEN=$token xdg-open "$1"
""")
    # Opens the file it is given once the test allows it.
    (home / "wait.sh").write_text("""until test -e go; do sleep 0.1; done
rm go
xdg-open "$1"
""")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)
    subprocess.run(["gio", "mime", "text/plain", TEXT_EDITOR], check=True, capture_output=True)

    def focused():
        return find(session.windows(), lambda w: w["focused"]) or {}

    def focus(window):
        session.call("activateWindow", window["id"])
        wait_for(lambda: focused().get("id") == window["id"], 10)
        time.sleep(0.5)

    session.call("openNewWindow", PTYXIS)
    terminal = wait_for(lambda: find(session.windows(PTYXIS), lambda w: w["width"] > 0), 20)
    if terminal:
        focus(terminal)
    checks.check("a window of Ptyxis has the focus", bool(terminal) and focused().get("id") == terminal["id"], str(window_summary(focused())))
    if not terminal:
        return {}
    # Ptyxis creates its default profile, which configure-ptyxis.sh configures, when it starts for the first time.
    configured = subprocess.run([str(REPO_DIR / "configure-ptyxis.sh"), "--apply"], capture_output=True, text=True)
    checks.check("configure-ptyxis.sh configures Ptyxis", configured.returncode == 0, configured.stderr[-300:])
    again = subprocess.run([str(REPO_DIR / "configure-ptyxis.sh")], capture_output=True, text=True)
    checks.check("a second run of configure-ptyxis.sh changes nothing", "already configured, nothing to change" in again.stdout, again.stdout[-300:])
    # The shell can start later than the window.
    time.sleep(2)

    session.type_text("printenv XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID > tokens; printenv ACTIVATION_TOKEN_SOURCE > source\n")
    wait_for(lambda: (home / "source").exists() and (home / "source").read_text(), 10)
    time.sleep(0.5)
    tokens, source = ((home / name).read_text() if (home / name).exists() else None for name in ("tokens", "source"))
    checks.check("the shell knows where to request a token and has none itself", tokens == "" and bool(source) and source.count(",") == 2, f"{tokens!r}, {source!r}")

    def opens(what, command, title, meanwhile=None, expected=True):
        """Runs a command in the terminal and checks whether the window of Text Editor with title receives the focus, or else
        opens while the focus stays where it is."""
        focus(terminal)
        session.type_text(f"{command}\n")
        if meanwhile:
            # The terminal receives the last keys after a moment, and only while it has the focus.
            time.sleep(0.5)
            meanwhile()
        previous = focused()
        window = wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: title in (w["title"] or "") and w["width"] > 0 and (w["focused"] or not expected)), 30)
        time.sleep(0.5 if expected else 2)
        now = focused()
        checks.check(f"{what} {'receives' if expected else 'does not receive'} the focus",
                     bool(window) and (now.get("id") == window["id"] if expected else now.get("id") == previous.get("id")),
                     f"focused {window_summary(now)}, windows {[(w['title'], w['focused']) for w in session.windows()]}")

    opens("a file opened with xdg-open while Text Editor does not run", "xdg-open one.txt", "one.txt")
    opens("a file opened with xdg-open while Text Editor runs", "xdg-open two.txt", "two.txt")
    opens("a file opened with xdg-open which is open already", "xdg-open one.txt", "one.txt")
    opens("a file which a program opens 17 seconds after Return", "bash -c 'sleep 17; xdg-open two.txt'", "two.txt")

    def requested():
        """Waits until late.sh has its token."""
        wait_for(lambda: (home / "late-token").exists() and (home / "late-token").read_text().strip(), 10)

    opens("a file opened with a token which was requested 3 seconds before", "bash late.sh three.txt", "three.txt", requested)
    checks.check("a program which does not know the secret of the tab receives no token",
                 (home / "wrong-token").exists() and (home / "wrong-token").read_text().strip() == "",
                 (home / "wrong-token").read_text() if (home / "wrong-token").exists() else "no reply")
    (home / "late-token").unlink(missing_ok=True)

    def after_request(act):
        """Lets the user act once late.sh has its token, before it opens the file."""
        def run():
            requested()
            act()
        return run

    opens("a file opened with a token after whose request a key was pressed", "bash late.sh four.txt", "four.txt",
          after_request(lambda: session.press("a")), expected=False)
    # The key is at the prompt, before the next command.
    session.press("BackSpace")
    (home / "late-token").unlink(missing_ok=True)
    opens("a file opened with a token after whose request the user clicked in the terminal", "bash late.sh five.txt", "five.txt",
          after_request(lambda: session.call("clickWindow", terminal["id"])), expected=False)

    def before_request(act):
        """Lets the user act before wait.sh runs xdg-open."""
        def run():
            act()
            time.sleep(0.5)
            (home / "go").touch()
        return run

    def leave_with_pointer():
        """Moves the pointer below the terminal."""
        window = find(session.windows(PTYXIS), lambda w: w["id"] == terminal["id"])
        session.call("movePointer", window["x"] + window["width"] / 2, window["y"] + window["height"] + 60)
        time.sleep(0.5)
        checks.check("the terminal keeps the focus when the pointer leaves it", focused().get("id") == terminal["id"], str(window_summary(focused())))

    def click_and_leave():
        session.call("clickWindow", terminal["id"])
        leave_with_pointer()

    opens("a file opened with xdg-open after a click into the terminal which has the focus, with the pointer moved away", "bash wait.sh six.txt", "six.txt",
          before_request(click_and_leave))

    session.call("spawnCommandLine", f"python3 {APPS_DIR}/sizedwindow.py gtk4 other 600 400")
    other = wait_for(lambda: find(session.windows(), lambda w: w["title"] == "other" and w["width"] > 0), 20)

    def wander_and_return():
        """Uses another tab and another window, returns to the terminal with a click, clicks into it once more, and moves the
        pointer away."""
        session.press("t", "Control_L")
        time.sleep(1)
        session.press("1", "Alt_L")
        time.sleep(0.5)
        focus(other)
        for _ in range(2):
            session.call("clickWindow", terminal["id"])
            time.sleep(0.7)
        leave_with_pointer()

    opens("a file opened with xdg-open after the user returned from another tab and window with clicks", "bash wait.sh seven.txt", "seven.txt",
          before_request(wander_and_return))
    opens("a file opened with xdg-open after the user moved to another window", "bash wait.sh eight.txt", "eight.txt",
          before_request(lambda: focus(other)), expected=False)
    opens("a file opened with xdg-open after the user moved to another tab", "bash wait.sh nine.txt", "nine.txt",
          before_request(lambda: session.press("t", "Control_L")), expected=False)

    def open_window():
        """Opens another window of the terminal and focuses it."""
        known = {w["id"] for w in session.windows(PTYXIS)}
        session.press("n", "Control_L")
        opened = wait_for(lambda: find(session.windows(PTYXIS), lambda w: w["id"] not in known and w["width"] > 0), 10)
        if opened:
            focus(opened)
        checks.check("another window of the terminal has the focus", bool(opened) and focused().get("id") == opened["id"], str(window_summary(focused())))

    # The first tab is the active one of the window again.
    focus(terminal)
    session.press("1", "Alt_L")
    time.sleep(0.5)
    opens("a file opened with xdg-open after the user moved to another window of the terminal", "bash wait.sh ten.txt", "ten.txt",
          before_request(open_window), expected=False)
    session.logout()
    return {}


def password_dialog(session):
    """Returns the texts of the password dialog of GNOME Shell while it is open, or None."""
    return session.eval("""(() => {
        const texts = [];
        const visit = actor => {
            if (!actor.visible)
                return;
            if (typeof actor.text === 'string' && actor.text !== '')
                texts.push(actor.text);
            actor.get_children().forEach(visit);
        };
        Main.layoutManager.modalDialogGroup.get_children().forEach(visit);
        return Main.modalCount > 0 && texts.length > 0 ? texts : null;
    })()""")


def primary_password(session, checks, app, name, reason, answer_after=0):
    """Checks the password dialog of the program with the primary password "secret", which starts when its icon is clicked
    in Ubuntu Dock, see firefox_primary_password. name is the name of the program in its dialog and its windows, and reason
    the text of the dialog, which says what the password is needed for. The right password is entered at least answer_after
    seconds after the click."""
    def windows():
        return [window_summary(w) for w in session.windows()]

    session.call("activateWorkspace", 1)
    clicked = time.monotonic()
    session.call("clickDockIcon", app)
    dialog = wait_for(lambda: password_dialog(session), 30)
    checks.check("the password dialog of GNOME Shell asks for the primary password", bool(dialog) and f"Password Required - {name}" in dialog, str(dialog))
    checks.check("the dialog says what the password is needed for", bool(dialog) and reason in dialog, str(dialog))
    checks.check("no window asks for it", not any("Password Required" in (w["title"] or "") for w in session.windows()), str(windows()))
    if not dialog:
        return
    time.sleep(0.5)
    session.type_text("wrong\n")
    wait_for(lambda: any("did not enter the correct" in text for text in password_dialog(session) or []), 10)
    dialog = password_dialog(session)
    checks.check("after a wrong password, the dialog asks again and says so",
                 bool(dialog) and reason in dialog and any("did not enter the correct" in text for text in dialog), str(dialog))
    time.sleep(max(0.5, answer_after - (time.monotonic() - clicked)))
    answered = time.monotonic()
    session.type_text("secret\n")
    # A window has the focus also while the dialog is open.
    checks.check("after the right password, the dialog closes", bool(wait_for(lambda: password_dialog(session) is None, 10)),
                 f"{password_dialog(session)} after {time.monotonic() - answered:.1f} seconds")
    time.sleep(1)
    main = shown_window(session, app, lambda w: name in (w["title"] or ""))
    checks.check("after the password, the window has the focus and no dialog is open", password_dialog(session) is None and bool(main and main["focused"]),
                 f"answered {answered - clicked:.1f} seconds after the click: {password_dialog(session)}, {windows()}")


def profile_with_primary_password(path):
    """Creates a profile whose key database has the primary password "secret"."""
    path.mkdir()
    password = path / "password.txt"
    password.write_text("secret\n")
    subprocess.run(["certutil", "-N", "-d", f"sql:{path}", "-f", str(password)], check=True, capture_output=True)
    password.unlink()


def launch_with_arguments(app, arguments):
    """Gives the program of a desktop file, launched from the dock, further arguments."""
    applications = pathlib.Path.home() / ".local/share/applications"
    applications.mkdir(parents=True, exist_ok=True)
    text = pathlib.Path("/usr/share/applications", app).read_text()
    (applications / app).write_text(re.sub(r"^(Exec=\S+)", rf"\1 {arguments}", text, flags=re.MULTILINE))


# Saves a login for the page with a login form of firefox_primary_password, and sets the primary password "secret".
FIREFOX_SAVE_LOGIN = """
    const resolve = arguments[arguments.length - 1];
    (async () => {
        const origin = "http://localhost:%d";
        const login = Cc["@mozilla.org/login-manager/loginInfo;1"].createInstance(Ci.nsILoginInfo);
        login.init(origin, origin, null, "user", "saved", "user", "password");
        await Services.logins.addLoginAsync(login);
        const token = Cc["@mozilla.org/security/internalkeytoken;1"].createInstance(Ci.nsIPKCS11Token);
        await token.changePassword("", "secret");
        return token.hasPassword;
    })().then(resolve, error => resolve(String(error)));
""" % WEB_PORT


@test
def firefox_primary_password(session, checks, out_dir):
    """Firefox asks for the primary password with the password dialog of GNOME Shell, which also asks for the passphrases
    of SSH and GPG keys and which no window can cover, with
    patches/firefox/primary-password-desktop-dialog.patch. After a wrong password the dialog asks again, and after the
    right one the window of Firefox has the focus, also with focus-new-windows set to strict. Firefox asks as it opens a
    page with a login form for which it has a saved login."""
    home = pathlib.Path.home()
    profile = home / "firefox-profile"
    profile.mkdir()
    pages = home / "pages"
    pages.mkdir()
    (pages / "login.html").write_text('<!DOCTYPE html><title>login</title><form method="post" action="/">'
                                      '<input name="user"><input name="password" type="password"></form>\n')
    server = serve(pages)
    launch_with_arguments(FIREFOX, f"--profile {profile} http://localhost:{WEB_PORT}/login.html")
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{FIREFOX}']")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    try:
        session.login()
        session.call("spawnCommandLine", f"env MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1 firefox --headless --marionette --profile {profile} about:blank")
        marionette = Marionette()
        saved = marionette.command("WebDriver:ExecuteAsyncScript", {"script": FIREFOX_SAVE_LOGIN, "args": []})["value"]
        checks.check("Firefox saves a login and has a primary password", saved is True, str(saved))
        marionette.command("Marionette:Quit", {"flags": ["eAttemptQuit"]})
        running = r"^/usr/lib/firefox/firefox( |$)"
        checks.check("Firefox quit", bool(wait_for(lambda: not processes(running), 30)), str(processes(running)))
        primary_password(session, checks, FIREFOX, "Mozilla Firefox",
                         f"Please enter your Primary Password to use the password saved for localhost:{WEB_PORT}.")
        session.logout()
    finally:
        server.terminate()
    return {}


@test
def thunderbird_primary_password(session, checks, out_dir):
    """Thunderbird asks for the primary password with the password dialog of GNOME Shell, as firefox_primary_password
    checks for Firefox, with patches/thunderbird/primary-password-desktop-dialog.patch. Thunderbird asks before it opens a
    window, and with a prompt in a window of its own, neither a second prompt nor its main window received the focus with
    focus-new-windows set to strict. mutter forgets a launch after 15 seconds, but does not count the time while the dialog
    is open, with patches/mutter/launch-timeout-pauses-while-grabbed.patch, so the window has the focus also when the
    password is entered later."""
    app = "thunderbird.desktop"
    profile = pathlib.Path.home() / "thunderbird-profile"
    profile_with_primary_password(profile)
    (profile / "prefs.js").write_text(THUNDERBIRD_PREFS)
    launch_with_arguments(app, f"--profile {profile}")
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{app}']")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    primary_password(session, checks, app, "Mozilla Thunderbird",
                     "Please enter your Primary Password. It is needed at startup to use the passwords saved for your accounts.", answer_after=20)
    session.logout()
    return {}


def quit_question(session, checks, app, other, open_window, receives_keys, confirm):
    """Checks how a program with a quit action asks before it quits when Quit is clicked in the menu of its icon in Ubuntu
    Dock, see dock_quit_question. other is the program whose window has the focus first, open_window opens a window of the
    program and returns it, receives_keys types into the focused window and returns whether the text arrived there, and
    confirm is the key which, with Alt, answers the question with yes."""
    name = pathlib.Path(app).stem.rsplit(".", 1)[-1]

    def focused(window):
        return wait_for(lambda: find(session.windows(), lambda w: w["id"] == window["id"] and w["focused"]), 5)

    def state():
        return str([window_summary(w) for w in session.windows()])

    first, second = open_window(), open_window()
    if not first or not second:
        checks.check(f"{name}: two windows opened", False, state())
        return
    # The two windows opened in the same place, so the second one is moved off the first one.
    session.eval(f"(() => {{ global.get_window_actors().map(a => a.meta_window).find(w => w.get_id() === {second['id']})"
                 ".move_frame(true, 1100, 100); return true; })()")
    session.call("activateWindow", first["id"])
    focused(first)
    known = {w["id"] for w in session.windows()}
    session.call("openNewWindow", other)
    background = wait_for(lambda: find(session.windows(other), lambda w: w["id"] not in known and w["focused"]), 20)
    checks.check(f"{name}: a window of another program has the focus", bool(background), state())

    session.call("clickQuitInDock", app)
    checks.check(f"{name}: Quit brings the window which was used last to the front, and it asks", bool(focused(first)), state())
    time.sleep(1)
    checks.check(f"{name}: the window which asks does not receive typed keys", not receives_keys(), state())

    session.call("activateWindow", second["id"])
    focused(second)
    session.call("clickQuitInDock", app)
    checks.check(f"{name}: Quit while another window is used asks in that one", bool(focused(second)), state())
    time.sleep(1)
    checks.check(f"{name}: the window which asks now does not receive typed keys", not receives_keys(), state())
    session.call("activateWindow", first["id"])
    focused(first)
    checks.check(f"{name}: the first window does not ask anymore", receives_keys(), state())

    session.call("activateWindow", second["id"])
    focused(second)
    session.press("Escape")
    time.sleep(1)
    checks.check(f"{name}: canceled, the program keeps running and the window receives typed keys",
                 receives_keys() and bool(find(session.windows(app), lambda w: w["id"] == first["id"])), state())
    session.call("clickQuitInDock", app)
    time.sleep(1.5)
    session.press(confirm, "Alt_L")
    checks.check(f"{name}: confirmed, it quits", bool(wait_for(lambda: not session.windows(app), 10)), state())


@test
def dock_quit_question(session, checks, out_dir):
    """Calculator asks before it quits with several windows, Text Editor with unsaved documents, and Ptyxis while programs
    run. When Quit is clicked in the menu of the icon in Ubuntu Dock while another program has the focus, the window which
    asks is brought to the front, and when Quit is clicked again from another window, only that one asks. This needs
    patches/gnome-shell/quit-action-token.patch, patches/gnome-calculator/quit-asks-once-in-front.patch,
    patches/gnome-text-editor/quit-asks-once-in-front.patch and patches/ptyxis/quit-action.patch."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{CALCULATOR}', '{TEXT_EDITOR}', '{PTYXIS}']")
    session.login()
    session.call("activateWorkspace", 1)

    def opens(app, typed):
        def open_window():
            known = {w["id"] for w in session.windows()}
            session.call("openNewWindow", app)
            window = wait_for(lambda: find(session.windows(app), lambda w: w["id"] not in known and w["focused"] and w["width"] > 0), 20)
            time.sleep(1)
            session.type_text(typed)
            return window
        return open_window

    typed = itertools.count(4711)

    def receives_keys(*modifiers):
        """Whether a number typed into the focused window is there when all its text is copied. The modifiers are those of
        the shortcuts for selecting all and copying. No Return is typed, which would press a button of the question."""
        number = str(next(typed))
        session.call("clearClipboard")
        session.type_text(number)
        time.sleep(0.5)
        session.press("a", *modifiers)
        session.press("c", *modifiers)
        return number in (wait_for(lambda: session.call("clipboardText"), 3) or "")

    quit_question(session, checks, CALCULATOR, PTYXIS, opens(CALCULATOR, "1"), lambda: receives_keys("Control_L"), "a")
    quit_question(session, checks, TEXT_EDITOR, PTYXIS, opens(TEXT_EDITOR, "unsaved"), lambda: receives_keys("Control_L"), "d")
    for window in session.windows(PTYXIS):
        close_window(session, PTYXIS, window)
    # The program which runs is in a window of its own, so that the other two have a shell which shows what is typed.
    opens(PTYXIS, "sleep 600\n")()
    quit_question(session, checks, PTYXIS, CALCULATOR, opens(PTYXIS, ""), lambda: receives_keys("Control_L", "Shift_L"), "q")
    session.logout()
    return {}


@test
def calculator_focus(session, checks, out_dir):
    """With focus-new-windows set to strict, Calculator receives the focus when it is clicked in Ubuntu Dock while it does
    not run, and while it runs, from the workspace of its window and from another one, and a window launched on another
    workspace opens there, with patches/gnome-shell/new-window-action-token.patch. Calculator has an action for a new
    window, but not in its desktop entry, so GNOME Shell activates that action. After GNOME Shell activated an action of Text
    Editor which opens no window, as a button of a notification can do, while Text Editor did not run, it does not show
    Text Editor as starting, with patches/gnome-shell/action-token-without-application.patch."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{CALCULATOR}', '{PTYXIS}']")
    # The configured click action focuses a window which is on the workspace, and here each click is to open one.
    session.gsettings("org.gnome.shell.extensions.dash-to-dock", "click-action", "'launch'")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()

    def focused():
        return find(session.windows(), lambda w: w["focused"])

    def click(what, workspace):
        known = {w["id"] for w in session.windows(CALCULATOR)}
        session.call("clickDockIcon", CALCULATOR)
        new = shown_window(session, CALCULATOR, lambda w: w["id"] not in known, 10)
        checks.check(f"clicked in the dock {what}, Calculator opens a window on the current workspace, which receives the focus",
                     bool(new and new["focused"] and new["workspace"] == workspace), f"{window_summary(new)}, focused {window_summary(focused())}")

    def clicked(app, call):
        """Calls a method of the application in GNOME Shell when a button of the test is clicked. The activation token
        GNOME Shell requests then has the time of an event of the user, as it has when the user drags an icon in the
        overview or clicks a notification. Mutter refuses a token without one, and lets it expire within a second."""
        session.eval(f"""(() => {{
            const {{Shell, St}} = imports.gi;
            const button = new St.Button({{x: 900, y: 500, width: 100, height: 100}});
            button.connect('clicked', () => {{
                Shell.AppSystem.get_default().lookup_app('{app}').{call};
                button.destroy();
            }});
            Main.layoutManager.addTopChrome(button);
            return true;
        }})()""")
        session.call("clickAt", 950, 550)

    session.call("activateWorkspace", 1)
    click("while it does not run", 1)
    for workspace, what in ((1, "while it runs"), (2, "while it runs on another workspace")):
        session.call("activateWorkspace", workspace)
        known = {w["id"] for w in session.windows(PTYXIS)}
        session.call("openNewWindow", PTYXIS)
        other = shown_window(session, PTYXIS, lambda w: w["id"] not in known)
        checks.check(f"another window has the focus on workspace {workspace + 1}", bool(other) and (focused() or {}).get("id") == other["id"],
                     str(window_summary(focused())))
        click(what, workspace)

    known = {w["id"] for w in session.windows(CALCULATOR)}
    clicked(CALCULATOR, "open_new_window(3)")
    wait_for(lambda: find(session.windows(CALCULATOR), lambda w: w["id"] not in known and w["workspace"] == 3), 10)
    launched = find(session.windows(CALCULATOR), lambda w: w["id"] not in known)
    checks.check("a window of Calculator launched on workspace 4 from workspace 3 opens there", bool(launched and launched["workspace"] == 3),
                 str(window_summary(launched)))

    # GNOME Shell shows an application which did not run as starting for the 15 seconds in which no window uses the token.
    clicked(TEXT_EDITOR, "activate_action('clear-history', null, 0, -1, null).catch(e => console.error(e))")
    time.sleep(3)
    state = session.eval(f"imports.gi.Shell.AppSystem.get_default().lookup_app('{TEXT_EDITOR}').state")
    checks.check("after an action which opens no window, GNOME Shell shows Text Editor, which did not run, as stopped and not as starting",
                 state == 0 and not session.windows(TEXT_EDITOR), f"state {state}, windows {[window_summary(w) for w in session.windows(TEXT_EDITOR)]}")
    session.logout()
    return {}


@test
def focus_after_close(session, checks, out_dir):
    """When the focused one of two windows closes, the other one receives the focus. Once the last window of the
    workspace is minimized or closed, the desktop has it."""
    session.login()
    session.call("activateWorkspace", 1)
    windows = []
    for _ in range(2):
        known = {w["id"] for w in session.windows(PTYXIS)}
        session.call("openNewWindow", PTYXIS)
        windows.append(shown_window(session, PTYXIS, lambda w: w["id"] not in known))
    checks.check("Ptyxis has two windows, the second one focused", all(windows) and windows[1]["focused"],
                 str([window_summary(w) for w in windows]))
    if not all(windows):
        return {}
    first, second = windows

    def first_focused():
        return find(session.windows(PTYXIS), lambda w: w["id"] == first["id"] and w["focused"])

    def settled(predicate):
        """Whether predicate becomes true, and still is a second later."""
        reached = wait_for(predicate, 10)
        time.sleep(1)
        return bool(reached and predicate())

    def state():
        return f"{[window_summary(w) for w in session.windows()]}, desktop focused {desktop_focused(session)}"

    close_window(session, PTYXIS, second)
    checks.check("after the focused window closed, the other one has the focus", settled(first_focused), state())
    session.eval(f"(() => {{ global.get_window_actors().map(a => a.meta_window).find(w => w.get_id() === {first['id']}).minimize(); return true; }})()")
    checks.check("after the last window was minimized, the desktop has the focus", settled(lambda: desktop_focused(session)), state())
    session.call("activateWindow", first["id"])
    checks.check("activated again, the window has the focus", settled(first_focused), state())
    close_window(session, PTYXIS, first)
    checks.check("after the last window closed, the desktop has the focus", settled(lambda: desktop_focused(session)), state())
    session.logout()
    return {}


@test
def run_dialog_focus(session, checks, out_dir):
    """The window of a program started with the Alt+F2 dialog receives the focus while another window had it, with
    focus-new-windows set to strict and with patches/gnome-shell/spawn-commands-in-scope.patch, which requests an activation
    token for the command. GNOME Shell itself requests none."""
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)
    session.call("openNewWindow", PTYXIS)
    terminal = shown_window(session, PTYXIS, lambda w: True)
    checks.check("a window has the focus", bool(terminal and terminal["focused"]), str(window_summary(terminal)))
    session.press("F2", "Alt_L")
    checks.check("Alt+F2 opens the dialog", bool(wait_for(lambda: session.eval("Main.modalCount") == 1, 10)))
    time.sleep(0.5)
    session.type_text("gnome-text-editor --standalone --new-window")
    # The entry can receive the text after the key presses, and Return runs the text it has.
    time.sleep(0.5)
    session.press("Return")
    window = shown_window(session, None, lambda w: "Text Editor" in (w["title"] or ""))
    checks.check("the window of the program started in the dialog receives the focus", bool(window and window["focused"]),
                 str([window_summary(w) for w in session.windows()]))
    session.logout()
    return {}


@test
def shortcut_release_focus(session, checks, out_dir):
    """With focus-new-windows set to strict, a window which Text Editor, Ptyxis, Firefox or Chromium opens for a shortcut
    receives the focus in whichever order and however soon the keys of the shortcut are released, with
    patches/mutter/key-serials-until-next-press.patch. When the programs open the window, they show mutter the serial of a key
    event, GTK the one of the last event, also of a release, and Firefox and Chromium the one of the last press. mutter
    otherwise forgets it when another key of the shortcut is released. None of these windows demands attention before it
    receives the focus, with patches/mutter/attention-after-activation.patch."""
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)

    for name, app, keys in (("Text Editor", TEXT_EDITOR, ["Control_L", "n"]), ("Ptyxis", PTYXIS, ["Control_L", "Shift_L", "n"]),
                            ("Firefox", FIREFOX, ["Control_L", "n"]), ("Chromium", CHROMIUM, ["Control_L", "n"])):
        session.call("openNewWindow", app)
        first = wait_for(lambda: find(session.windows(app), lambda w: w["width"] > 0), 40)
        checks.check(f"{name} opens a window", bool(first))
        if not first:
            continue
        time.sleep(3)
        for order, released in (("the last key first", keys[::-1]), ("the first key first", keys)):
            unfocused, attention = [], []
            for apart in (0, 15, 40, 80):
                session.call("activateWindow", first["id"])
                wait_for(lambda: find(session.windows(app), lambda w: w["id"] == first["id"] and w["focused"]), 10)
                time.sleep(0.4)
                known = {w["id"] for w in session.windows(app)}
                session.call("pressShortcut", keys, released, 30, apart)
                opened = wait_for(lambda: find(session.windows(app), lambda w: w["id"] not in known and w["width"] > 0), 15)
                if not opened or not wait_for(lambda: find(session.windows(app), lambda w: w["id"] == opened["id"] and w["focused"]), 2):
                    unfocused.append(f"{apart} ms apart: {window_summary(opened)}")
                attention += [event for event in session.call("windowEvents")
                              if event["event"] == "attention" and opened and event["window"] == opened["id"]]
            checks.check(f"{name}: each window opened with {' '.join(keys)} receives the focus when the keys are released with {order}",
                         not unfocused, str(unfocused))
            checks.check(f"{name}: none of these windows demands attention before", not attention, str(attention))
    session.logout()
    return {}


@test
def shortcut_focus(session, checks, out_dir):
    """The windows which keyboard shortcuts of GNOME open receive the focus while another window had it, with
    focus-new-windows set to strict and with patches/gnome-settings-daemon/shortcuts-pass-activation-token.patch: the window
    of a command of a custom shortcut, and the one of the shortcut for the home folder, which Files opens after it is
    activated over D-Bus. GNOME Shell sends an activation token with each shortcut, which gsd-media-keys ignores
    otherwise."""
    schema = "org.gnome.settings-daemon.plugins.media-keys"
    path = f"/{schema.replace('.', '/')}/custom-keybindings/custom0/"
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.gsettings(schema, "home", "['<Super>F11']")
    session.gsettings(schema, "custom-keybindings", f"['{path}']")
    for key, value in (("name", "Editor"), ("command", "gnome-text-editor --standalone --new-window"), ("binding", "<Super>F9")):
        session.gsettings(f"{schema}.custom-keybinding:{path}", key, f"'{value}'")
    session.login()
    session.call("activateWorkspace", 1)
    # gsd-media-keys asks GNOME Shell for the shortcuts a moment after the login.
    time.sleep(3)

    for key, title, what in (("F9", "Text Editor", "the command of a custom shortcut"), ("F11", "Home", "the shortcut for the home folder")):
        known = {w["id"] for w in session.windows()}
        session.call("openNewWindow", PTYXIS)
        terminal = shown_window(session, PTYXIS, lambda w: w["id"] not in known)
        checks.check(f"a window has the focus before {what}", bool(terminal and terminal["focused"]), str(window_summary(terminal)))
        session.press(key, "Super_L")
        window = shown_window(session, None, lambda w: title in (w["title"] or ""))
        checks.check(f"the window which {what} opens receives the focus", bool(window and window["focused"]),
                     str([window_summary(w) for w in session.windows()]))
    session.logout()
    return {}


@test
def web_search_focus(session, checks, out_dir):
    """The window of Firefox which "Search online" in the search of the overview opens receives the focus while another
    window had it, with focus-new-windows set to strict, both when Firefox starts and when it runs already. Web Search
    Provider requests the activation token after it looked up the default browser, when GNOME Shell no longer knows the time
    of the key press (patches/gnome-shell-ubuntu-extensions/web-search-keep-event-time.patch)."""
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)
    session.call("openNewWindow", TEXT_EDITOR)
    editor = shown_window(session, TEXT_EDITOR, lambda w: True)
    if not checks.check("Text Editor has a window", bool(editor), str(window_summary(editor))):
        return {}

    for state in ("starts", "runs already"):
        session.call("activateWindow", editor["id"])
        focused = wait_for(lambda: find(session.windows(), lambda w: w["focused"] and w["id"] == editor["id"]), 5)
        checks.check(f"the window of Text Editor has the focus before the search, when Firefox {state}", bool(focused))
        session.eval("Main.overview.show(); true")
        wait_for(lambda: session.eval("Main.overview._shown && !Main.overview._animationInProgress"), 10)
        session.type_text("qqwebsearch")
        # The provider of Firefox itself has the same ID, so the function which launches the browser tells them apart.
        found = wait_for(lambda: session.eval(
            "!!Main.overview._overview.controls._searchController._searchResults._defaultResult?.provider?._launchBrowser"), 10)
        checks.check(f"the first result is the web search, when Firefox {state}", bool(found))
        session.press("Return")
        window = wait_for(lambda: find(session.windows(FIREFOX), lambda w: w["focused"] and w["width"] > 0), 40)
        checks.check(f"the window of Firefox receives the focus, when Firefox {state}", bool(window),
                     str([window_summary(w) for w in session.windows()]))
        time.sleep(3)
    session.logout()
    return {}


@test
def search_result_focus(session, checks, out_dir):
    """A page of Settings chosen in the search of the overview opens with the focus while another window had it, with
    focus-new-windows set to strict, when Settings is closed, when its window is on the workspace, and when it is on another
    one, to which the workspace then switches. The overview closes each time. The search provider of an application receives
    no activation token, so GNOME Shell activates an application with a single main window before it opens the result
    (patches/gnome-shell/search-result-activates-single-window.patch). It does not activate other applications: a result of
    Calculator is copied, and opens no window."""
    settings = "org.gnome.Settings.desktop"
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()

    def focused():
        return find(session.windows(), lambda w: w["focused"])

    def click_result(app, text):
        """Clicks the first result of an application in the search of the overview, and returns whether it had one."""
        # GNOME Shell drops the results when it reads the installed applications again, as it does a while after the login,
        # until the text changes, so the search is repeated.
        for _ in range(4):
            session.eval("Main.overview.show(); true")
            wait_for(lambda: session.eval("Main.overview._shown && !Main.overview._animationInProgress"), 10)
            session.type_text(text)
            if session.call("clickSearchResult", app):
                return True
            session.eval("Main.overview.hide(); true")
            wait_for(lambda: not session.eval("Main.overview.visible"), 10)
        return False

    def open_editor():
        known = {w["id"] for w in session.windows(TEXT_EDITOR)}
        session.call("openNewWindow", TEXT_EDITOR)
        editor = shown_window(session, TEXT_EDITOR, lambda w: w["id"] not in known)
        return bool(editor and editor["focused"])

    def check_page(where, text, page):
        checks.check(f"{where}, the search finds the page {page}", click_result(settings, text))
        shown = wait_for(lambda: (focused() or {}).get("app") == settings, 15)
        last = wait_for(lambda: page in subprocess.run(["gsettings", "get", "org.gnome.Settings", "last-panel"],
                                                       capture_output=True, text=True).stdout, 5)
        checks.check(f"{where}, Settings shows the page {page} with the focus", bool(shown and last),
                     str([window_summary(w) for w in session.windows()]))
        # Long enough for the overview to open again.
        time.sleep(1)
        checks.check(f"{where}, the overview is closed", not session.eval("Main.overview.visible"))

    session.call("activateWorkspace", 1)
    checks.check("Text Editor has the focus before the first search", open_editor(), str(window_summary(focused())))
    windows = session.windows()
    session.call("clearClipboard")
    checks.check("the search finds a result of Calculator", click_result(CALCULATOR, "12*34"))
    copied = wait_for(lambda: "408" in (session.call("clipboardText") or ""), 10)
    time.sleep(3)
    checks.check("a result of Calculator is copied and opens no window", bool(copied) and len(session.windows()) == len(windows),
                 str([session.call("clipboardText"), [window_summary(w) for w in session.windows()]]))

    check_page("when Settings is closed", "keyboard", "keyboard")
    session.call("activateWindow", windows[0]["id"])
    check_page("when the window of Settings is on the workspace", "printers", "printers")
    session.call("activateWorkspace", 4)
    time.sleep(1)
    checks.check("Text Editor has the focus on another workspace", open_editor(), str(window_summary(focused())))
    check_page("when the window of Settings is on another workspace", "keyboard", "keyboard")
    checks.check("the workspace switches to the one of the window of Settings", session.call("workspaces")["active"] == 1,
                 str(session.call("workspaces")))
    checks.check("Settings has one window", len(session.windows(settings)) == 1,
                 str([window_summary(w) for w in session.windows()]))
    session.logout()
    return {}


@test
def splash_screen_focus(session, checks, out_dir):
    """A command which shows a splash screen first opens its window with the focus, with focus-new-windows set to strict, when
    the desktop had the focus: on an empty workspace, and on one with a window which does not have the focus. The end of the
    splash screen, which had no focus, must not make Desktop Icons NG activate a window, as mutter counts that as activity of
    the user after the launch (patches/gnome-shell-ubuntu-extensions/ding-leave-focus-to-launches.patch). The program is
    apps/splashapp.py."""
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()

    def check_start(where):
        checks.check(f"{where}, the desktop has the focus", bool(wait_for(lambda: desktop_focused(session), 10)),
                     str([window_summary(w) for w in session.windows()]))
        known = {w["id"] for w in session.windows()}
        session.call("spawnCommandLine", f"python3 {APPS_DIR}/splashapp.py")
        splash = wait_for(lambda: find(session.windows(), lambda w: w["title"] == "splash-screen" and w["width"] > 0), 20)
        checks.check(f"{where}, the splash screen opens without the focus", bool(splash and not splash["focused"]),
                     str(window_summary(splash)))
        window = shown_window(session, None, lambda w: w["title"] == "splash-document" and w["id"] not in known)
        checks.check(f"{where}, the window after the splash screen has the focus", bool(window and window["focused"]),
                     str([window_summary(w) for w in session.windows()]))

    session.call("activateWorkspace", 1)
    check_start("on an empty workspace")
    session.call("activateWorkspace", 3)
    session.call("openNewWindow", TEXT_EDITOR)
    editor = shown_window(session, TEXT_EDITOR, lambda w: True)
    checks.check("Text Editor has a window on another workspace", bool(editor), str(window_summary(editor)))
    session.call("activateDesktopWindow", session.call("desktopWindows")[0]["id"])
    check_start("on a workspace with a window")
    session.logout()
    return {}


@test
def slow_launch_focus(session, checks, out_dir):
    """With focus-new-windows set to strict, the window of a program launched from the dock has the focus also when it opens
    after more than 15 seconds, when mutter forgot the launch, with patches/mutter/strict-focus-while-unset.patch. GNOME
    Shell removes the focus from the other windows when it launches the program, so without the patch no window had it. When
    the user returned to another window meanwhile, that window keeps the focus."""
    app = "slow-program.desktop"
    applications = pathlib.Path.home() / ".local/share/applications"
    applications.mkdir(parents=True, exist_ok=True)
    (applications / app).write_text("[Desktop Entry]\nType=Application\nName=Slow Program\nIcon=folder\nStartupNotify=true\n"
                                    'Exec=sh -c "sleep 17; exec gnome-text-editor --standalone --new-window"\n')
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{app}']")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)

    def launch(meanwhile=lambda: None):
        """Launches the program and returns its window, once it is open for a second."""
        known = {w["id"] for w in session.windows()}
        session.call("clickDockIcon", app)
        time.sleep(1)
        meanwhile()
        window = wait_for(lambda: find(session.windows(), lambda w: w["id"] not in known and w["width"] > 0), 40)
        time.sleep(1)
        return window and find(session.windows(), lambda w: w["id"] == window["id"])

    session.call("openNewWindow", TEXT_EDITOR)
    first = wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["width"] > 0), 20)
    session.call("clickWindow", first["id"])
    checks.check("a window has the focus before the launch",
                 bool(wait_for(lambda: find(session.windows(), lambda w: w["id"] == first["id"] and w["focused"]), 10)),
                 str([window_summary(w) for w in session.windows()]))
    slow = launch()
    checks.check("the window which opens 17 seconds after the launch has the focus", bool(slow and slow["focused"]),
                 str([window_summary(w) for w in session.windows()]))
    if slow:
        close_window(session, slow["app"], slow)
    slow = launch(meanwhile=lambda: session.call("clickWindow", first["id"]))
    checks.check("a window used after the launch keeps the focus",
                 bool(slow and not slow["focused"] and find(session.windows(), lambda w: w["id"] == first["id"] and w["focused"])),
                 str([window_summary(w) for w in session.windows()]))
    session.logout()
    return {}


@test
def dock_launch_new_window(session, checks, out_dir):
    """With the click action of Ubuntu Dock set to skip, as the configured desktop has it, a click on the icon of Ptyxis or
    of Files in the dock focuses the window of it used last on the workspace, also while the overview is open, and opens a
    new one on a workspace without any. The icon among the search results of the overview opens a new window also on a
    workspace which has one, with patches/gnome-shell-ubuntu-extensions/dock-overview-opens-new-window.patch. The dock
    handles Files on its own, as it shows the windows of drives and of the trash apart from it. Activating the application as
    GNOME Shell does after a click on one of its notifications still shows its window."""
    schema = "org.gnome.shell.extensions.dash-to-dock"
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{PTYXIS}', '{FILES}']")
    session.login()
    action = subprocess.run(["gsettings", "get", schema, "click-action"], capture_output=True, text=True, check=True).stdout.strip()
    checks.check("the configured click action is skip", action == "'skip'", action)

    def launches(app, name, workspace):
        def state():
            return str([window_summary(w) for w in session.windows()])

        def after(launch):
            """Launches the application and returns its new windows and its focused one, once the overview is closed."""
            known = {w["id"] for w in session.windows(app)}
            launch()
            shown_window(session, app, lambda w: w["id"] not in known, 5)
            wait_for(lambda: not session.eval("Main.overview.visible"), 10)
            time.sleep(1)
            windows = session.windows(app)
            return [w for w in windows if w["id"] not in known], find(windows, lambda w: w["focused"])

        def opens(what, launch, where):
            new, focused = after(launch)
            checks.check(f"{name}: {what} opens a new window on the current workspace, which has the focus",
                         len(new) == 1 and focused == new[0] and new[0]["workspace"] == where and session.call("workspaces")["active"] == where, state())
            return new[0] if new else None

        def focuses(what, launch, window):
            new, focused = after(launch)
            checks.check(f"{name}: {what} focuses its window used last there, and opens none",
                         not new and bool(focused) and focused["id"] == window["id"], state())

        def search():
            checks.check(f"{name}: the search of the overview finds it first", launch_from_overview(session, app, name.lower()))

        def dock_in_overview():
            session.eval("Main.overview.show(); true")
            wait_for(lambda: session.eval("Main.overview._shown && !Main.overview._animationInProgress"), 10)
            session.call("clickDockIcon", app)

        def click():
            session.call("clickDockIcon", app)

        session.call("activateWorkspace", workspace)
        first = opens("a click in the dock while it does not run", click, workspace)
        opens("the search of the overview, with a window on the workspace,", search, workspace)
        if not first:
            return
        # The first window is used after the second one, and then another application.
        session.call("activateWindow", first["id"])
        wait_for(lambda: find(session.windows(app), lambda w: w["id"] == first["id"] and w["focused"]), 10)
        time.sleep(1)
        known = {w["id"] for w in session.windows(TEXT_EDITOR)}
        session.call("openNewWindow", TEXT_EDITOR)
        other = wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["id"] not in known and w["focused"]), 20)
        checks.check(f"{name}: another application has the focus", bool(other), state())
        focuses("a click in the dock", click, first)
        focuses("another click in the dock", click, first)
        session.call("activateWindow", other["id"] if other else first["id"])
        time.sleep(1)
        focuses("its icon in the dock, clicked in the overview,", dock_in_overview, first)
        opens("a click in the dock with the middle button", lambda: session.call("clickDockIcon", app, 2), workspace)
        session.call("activateWorkspace", workspace + 1)
        time.sleep(1)
        opens("a click in the dock on a workspace without its windows", click, workspace + 1)
        last = find(session.windows(app), lambda w: w["focused"])
        if last:
            focuses("activating it as a notification does", lambda: session.call("activateApp", app), last)

    launches(PTYXIS, "Ptyxis", 1)
    launches(FILES, "Files", 4)
    session.logout()
    return {}


@test
def restored_attention(session, checks, out_dir):
    """With focus-new-windows set to strict, none of the windows which Ptyxis and Firefox restore when they start demands
    attention, which GNOME Shell announces with a notification: not on the current workspace, not on another one once it is
    activated, and not the window opened for the launch. Each click on the icon in Ubuntu Dock then keeps the focus on that
    window, while the dock goes through the windows which demand attention first. This needs
    patches/mutter/attention-other-workspace.patch, patches/mutter/attention-restored-windows.patch and
    patches/mutter/attention-focused-window.patch."""
    apps = {"Ptyxis": PTYXIS, "Firefox": FIREFOX}
    session.gsettings("org.gnome.shell", "favorite-apps", str(list(apps.values())))
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    for name, app in apps.items():
        for workspace in (1, 4):
            session.call("activateWorkspace", workspace)
            for opens in ("clickDockIcon", "openNewWindow"):
                known = {w["id"] for w in session.windows(app)}
                session.call(opens, app)
                window = shown_window(session, app, lambda w: w["id"] not in known, 60)
                if not window or window["workspace"] != workspace:
                    checks.check(f"{name} opens a window on workspace {workspace + 1}", False, str(window_summary(window)))
                    return {}
                time.sleep(1)
    # Both applications save their session a few seconds after a change.
    time.sleep(5)
    session.logout()

    session.login()
    for name, app in apps.items():
        def attention():
            return [window_summary(w) for w in session.windows(app) if w["demandsAttention"]]

        session.call("activateWorkspace", 1)
        session.call("clickDockIcon", app)
        restored = wait_for(lambda: len(session.windows(app)) == 5, 60)
        time.sleep(4)
        windows = [window_summary(w) for w in session.windows(app)]
        checks.check(f"{name} restores two windows on each of two workspaces and opens one for the launch",
                     restored and sorted(w["workspace"] for w in windows) == [1, 1, 1, 4, 4], str(windows))
        checks.check(f"{name}: no window demands attention after the restore", not attention(), str(attention()))
        focused = []
        for _ in range(4):
            focused.append([w["id"] for w in session.windows() if w["focused"]])
            session.call("clickDockIcon", app)
            time.sleep(1)
        checks.check(f"{name}: each click in the dock keeps the focus on the same window",
                     focused[0] and all(ids == focused[0] for ids in focused), str(focused))
        session.call("activateWorkspace", 4)
        time.sleep(2)
        checks.check(f"{name}: no window demands attention on the other workspace", not attention(), str(attention()))
    return {}


@test
def cycle_windows_attention(session, checks, out_dir):
    """While windows of Text Editor on two other workspaces demand attention, Ctrl+Tab switches between its two windows on
    the current workspace, with patches/mutter/workspace-agnostic-urgent-windows.patch, as the configured desktop has
    workspace-agnostic-urgent-windows of org.gnome.mutter off. With the setting on, Ctrl+Tab goes to another workspace."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{TEXT_EDITOR}']")
    session.gsettings("org.gnome.desktop.wm.keybindings", "cycle-windows", "['<Primary>Tab']")
    session.login()
    opened = {}
    for workspace, opens in ((4, "clickDockIcon"), (7, "clickDockIcon"), (1, "clickDockIcon"), (1, "openNewWindow")):
        session.call("activateWorkspace", workspace)
        known = {w["id"] for w in session.windows(TEXT_EDITOR)}
        session.call(opens, TEXT_EDITOR)
        window = shown_window(session, TEXT_EDITOR, lambda w: w["id"] not in known)
        if not window or window["workspace"] != workspace:
            checks.check(f"Text Editor opens a window on workspace {workspace + 1}", False, str(window_summary(window)))
            return {}
        opened.setdefault(workspace, []).append(window["id"])
        time.sleep(1)
    marked = opened[4] + opened[7]
    for window in marked:
        session.call("setDemandsAttention", window)
    checks.check("a window on each of two other workspaces demands attention",
                 bool(wait_for(lambda: {w["id"] for w in session.windows(TEXT_EDITOR) if w["demandsAttention"]} == set(marked), 5)))

    def cycle():
        session.press("Tab", "Control_L")
        time.sleep(1)
        return [w["id"] for w in session.windows() if w["focused"]], session.call("workspaces")["active"]

    first, second = opened[1]
    cycled = [cycle() for _ in range(4)]
    checks.check("Ctrl+Tab switches between the two windows of the current workspace",
                 cycled == [([first], 1), ([second], 1)] * 2, f"{cycled}, opened: {opened}")
    session.gsettings("org.gnome.mutter", "workspace-agnostic-urgent-windows", "true")
    cycled = cycle()
    checks.check("with the setting on, Ctrl+Tab goes to a window on another workspace which demands attention",
                 cycled in (([opened[4][0]], 4), ([opened[7][0]], 7)), f"{cycled}, opened: {opened}")
    return {}


@test
def dock_click_attention(session, checks, out_dir):
    """While a window of Text Editor on another workspace demands attention, a click on its icon in Ubuntu Dock opens a new
    window on the current workspace, as the configured desktop has workspace-agnostic-urgent-windows off. A click on the
    notification that the window is ready goes to that window."""
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{TEXT_EDITOR}']")
    session.login()
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", TEXT_EDITOR)
    first = shown_window(session, TEXT_EDITOR, lambda w: True)
    if not checks.check("Text Editor has a window on workspace 2", bool(first and first["workspace"] == 1), str(window_summary(first))):
        return {}

    # The window demands attention before the switch to workspace 5, as the dock counts the application as running on a
    # workspace only from the next switch.
    session.call("activateWorkspace", 2)
    time.sleep(1)
    session.call("setDemandsAttention", first["id"])
    marked = wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["id"] == first["id"] and w["demandsAttention"]), 5)
    checks.check("the window demands attention", bool(marked))
    session.call("activateWorkspace", 4)
    # The dock updates its icons a moment after a switch.
    time.sleep(1)
    session.call("clickDockIcon", TEXT_EDITOR)
    new = shown_window(session, TEXT_EDITOR, lambda w: w["id"] != first["id"])
    checks.check("a click in the dock on workspace 5 opens a new window there, with the focus",
                 bool(new and new["workspace"] == 4 and new["focused"]), str([window_summary(w) for w in session.windows()]))
    checks.check("the click leaves the workspace as it is", session.call("workspaces")["active"] == 4, str(session.call("workspaces")))

    session.eval("Main.panel.statusArea.dateMenu.menu.open(); true")
    place = wait_for(lambda: session.eval("""(() => {
        const find = actor => {
            if (actor.constructor.name === 'NotificationMessage' && actor.mapped && actor.notification.body?.includes('is ready'))
                return actor;
            for (const child of actor.get_children()) {
                const found = find(child);
                if (found)
                    return found;
            }
            return null;
        };
        const message = find(Main.panel.statusArea.dateMenu.menu.actor);
        const place = message ? [...message.get_transformed_position(), ...message.get_transformed_size()] : [NaN];
        return place.every(Number.isFinite) ? place : null;
    })()"""), 5)
    if checks.check("the window has a notification that it is ready", bool(place)):
        # The menu opens with an animation.
        time.sleep(1)
        session.call("clickAt", place[0] + place[2] / 2, place[1] + place[3] / 2)
        focused = wait_for(lambda: find(session.windows(TEXT_EDITOR), lambda w: w["id"] == first["id"] and w["focused"]), 10)
        checks.check("a click on the notification goes to the window", bool(focused) and session.call("workspaces")["active"] == 1,
                     str([window_summary(w) for w in session.windows()]))
    session.logout()
    return {}


@test
def dock_launch_single_window(session, checks, out_dir):
    """A click on Signal's icon in Ubuntu Dock focuses the one window Signal has, on the current workspace and from another
    one, with the keys which configure-gnome-desktop.sh adds to its desktop entry. Without them, a click on another workspace
    starts Signal again, and the window does not receive the focus."""
    app = f"{SIGNAL}.desktop"
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{app}', '{PTYXIS}']")
    session.login()
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", app)
    first = shown_window(session, app, lambda w: True, 60)
    checks.check("a click in the dock starts Signal", bool(first), str(window_summary(first)))
    if not first:
        return {}

    for workspace, where in ((1, "on its workspace"), (2, "from another workspace")):
        session.call("activateWorkspace", workspace)
        known = {w["id"] for w in session.windows(PTYXIS)}
        session.call("openNewWindow", PTYXIS)
        other = shown_window(session, PTYXIS, lambda w: w["id"] not in known)
        checks.check(f"{where}, another window has the focus", bool(other and other["focused"]), str(window_summary(other)))
        session.call("clickDockIcon", app)
        focused = wait_for(lambda: find(session.windows(app), lambda w: w["focused"]), 10)
        windows = session.windows(app)
        checks.check(f"{where}, a click in the dock focuses the window of Signal", bool(focused) and len(windows) == 1,
                     str([window_summary(w) for w in windows]))
        checks.check(f"{where}, the window of Signal stays on its workspace, which is shown",
                     [w["workspace"] for w in windows] == [1] and session.call("workspaces")["active"] == 1,
                     str([window_summary(w) for w in windows]))
    session.logout()
    return {}


# Unfolds the account Local Folders in the folder pane of the main window of Thunderbird, and returns the middle of its folder
# Inbox, from the corner of the window, or null.
THUNDERBIRD_INBOX = """
const pane = document.getElementById("tabmail").currentAbout3Pane;
const rows = [...pane.document.querySelectorAll("#folderTree li")];
const account = rows.find(row => row.uri?.endsWith("/nobody@Local%20Folders"));
if (account?.classList.contains("collapsed"))
  pane.folderTree.expandRow(account);
const rect = rows.find(row => row.uri?.endsWith("/Inbox"))?.querySelector(".name").getBoundingClientRect();
return rect?.width ? [pane.mozInnerScreenX - window.mozInnerScreenX + rect.x + rect.width / 2,
                      pane.mozInnerScreenY - window.mozInnerScreenY + rect.y + rect.height / 2] : null;
"""


@test
def thunderbird_single_window(session, checks, out_dir):
    """GNOME offers no New Window for Thunderbird, which opens no other window when it is launched again, with
    patches/thunderbird/single-main-window.patch, and a click in the dock from another workspace focuses the window Thunderbird
    has. Open in New Window in the menu of a folder still opens a second window, which receives the focus. Marionette tells
    where the folder is."""
    app = "thunderbird.desktop"
    profile = pathlib.Path.home() / "thunderbird-profile"
    folders = profile / "Mail/Local Folders"
    folders.mkdir(parents=True)
    (profile / "user.js").write_text(THUNDERBIRD_PREFS)
    # Each empty file in the directory of Local Folders is a folder.
    for name in ("Inbox", "Sent", "Trash"):
        (folders / name).touch()
    launch_with_arguments(app, f"--marionette --profile {profile}")
    subprocess.run(["systemctl", "--user", "set-environment", "MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1"], check=True)
    session.gsettings("org.gnome.shell", "favorite-apps", f"['{app}']")
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.login()
    session.call("activateWorkspace", 1)
    session.call("clickDockIcon", app)
    first = shown_window(session, app, lambda w: True, 60)
    checks.check("a click in the dock starts Thunderbird", bool(first and first["focused"]), str(window_summary(first)))
    if not first:
        return {}
    offered = session.eval(f"imports.gi.Shell.AppSystem.get_default().lookup_app('{app}').can_open_new_window()")
    checks.check("GNOME offers no New Window for Thunderbird", offered is False, str(offered))

    session.call("activateWorkspace", 2)
    session.call("openNewWindow", PTYXIS)
    other = shown_window(session, PTYXIS, lambda w: True)
    checks.check("a window on another workspace has the focus", bool(other and other["focused"]), str(window_summary(other)))
    session.call("clickDockIcon", app)
    wait_for(lambda: find(session.windows(app), lambda w: w["focused"]), 10)
    time.sleep(2)
    windows = session.windows(app)
    checks.check("a click in the dock from there focuses the one window of Thunderbird",
                 [(w["id"], w["focused"], w["workspace"]) for w in windows] == [(first["id"], True, 1)], str([window_summary(w) for w in windows]))

    marionette = Marionette()
    marionette.use_window("chrome://messenger/content/messenger.xhtml")
    inbox = wait_for(lambda: marionette.run(THUNDERBIRD_INBOX), 15)
    checks.check("the window shows the folder Inbox", bool(inbox), str(inbox))
    if not inbox:
        return {}
    session.call("rightClick", windows[0]["x"] + inbox[0], windows[0]["y"] + inbox[1])
    time.sleep(1)
    # The access key of Open in New Window.
    session.press("o")
    second = wait_for(lambda: find(session.windows(app), lambda w: w["id"] != first["id"] and w["width"] > 0 and w["focused"]), 20)
    checks.check("Open in New Window in the menu of the folder opens a second window, which has the focus", bool(second),
                 str([window_summary(w) for w in session.windows(app)]))
    session.logout()
    return {}


# Applications which use the activation token of their launch, while their desktop entries do not say so.
STARTUP_NOTIFY_APPS = ["gnome-language-selector.desktop", "org.gnome.Extensions.desktop", "org.remmina.Remmina.desktop",
                       "update-manager.desktop"]


@test
def dock_launch_startup_notify(session, checks, out_dir):
    """Each of STARTUP_NOTIFY_APPS, clicked in Ubuntu Dock, opens its window with the focus while another window had it, with
    focus-new-windows set to strict and with the keys which configure-gnome-desktop.sh adds to its desktop entry. The launch
    is complete then, and GNOME does not show the busy pointer any longer, as it does for 15 seconds after the launch of an
    application which does not use its token. A click on another workspace focuses the same window."""
    session.gsettings("org.gnome.desktop.wm.preferences", "focus-new-windows", "'strict'")
    session.gsettings("org.gnome.shell", "favorite-apps", str(STARTUP_NOTIFY_APPS))
    session.login()

    def open_terminal():
        known = {w["id"] for w in session.windows(PTYXIS)}
        session.call("openNewWindow", PTYXIS)
        terminal = shown_window(session, PTYXIS, lambda w: w["id"] not in known)
        return bool(terminal and terminal["focused"])

    def pending(app):
        """Returns whether the launch of an application is not complete."""
        return session.eval("imports.gi.Shell.WindowTracker.get_default().get_startup_sequences().some(sequence => "
                            f"sequence.get_application_id()?.endsWith('/{app}') && !sequence.get_completed())")

    for index, app in enumerate(STARTUP_NOTIFY_APPS):
        # Two workspaces for each application, so that no window of the one before is there.
        own, other = 2 * index, 2 * index + 1
        session.call("activateWorkspace", own)
        checks.check(f"{app}: a terminal has the focus before the launch", open_terminal())
        session.call("clickDockIcon", app)
        window = wait_for(lambda: find(session.windows(app), lambda w: w["focused"] and w["width"] > 0), 40)
        checks.check(f"{app}: its window has the focus", bool(window), str([window_summary(w) for w in session.windows()]))
        checks.check(f"{app}: the launch is complete", bool(wait_for(lambda: not pending(app), 5)))
        if not window:
            continue
        # Long enough for the application to finish starting.
        time.sleep(3)
        session.call("activateWorkspace", other)
        time.sleep(1)
        checks.check(f"{app}: a terminal has the focus on another workspace", open_terminal())
        session.call("clickDockIcon", app)
        focused = wait_for(lambda: find(session.windows(app), lambda w: w["focused"]), 15)
        checks.check(f"{app}: a click on another workspace focuses the same window",
                     bool(focused) and focused["id"] == window["id"] and session.call("workspaces")["active"] == own,
                     str([window_summary(w) for w in session.windows()]))
    session.logout()
    return {}


# The state of an inactive extension, ExtensionState.INACTIVE in GNOME Shell's misc/extensionUtils.js.
EXTENSION_INACTIVE = 2


def extension_state(session, uuid):
    """Returns the state of an extension as GNOME Shell has it, see ExtensionState in its misc/extensionUtils.js, or
    None for an unknown extension."""
    return session.eval(f"Main.extensionManager.lookup('{uuid}')?.state ?? null")


def registrar_owner(session):
    """Returns the owner of com.canonical.AppMenu.Registrar, or None."""
    try:
        reply = session.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                                      GLib.Variant("(s)", ("com.canonical.AppMenu.Registrar",)), GLib.VariantType("(s)"),
                                      Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error:
        return None
    return reply.unpack()[0]


@test
def global_menu_lock(session, checks, out_dir):
    """Locking the screen hides the global menu, and GTK windows keep their menu bars hidden meanwhile, since the
    extension stays enabled on the lock screen, so that the windows do not change their layouts twice. After unlocking,
    the global menu is right after the Activities button again, which GNOME Shell adds to the end of the left box of the
    top bar again at each change of the session mode. Disabling the
    extension gives the menu bars back to GTK windows, the top bar GNOME Shell's layout, where the left box ends at the
    middle of the work area, and global-menu-registrar gives up its name."""
    install_global_menu(session)
    log = out_dir / "menuapp-gtk4.log"
    session.login()
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/menuapp.py gtk4 {log}")
    shown_window(session, None, lambda w: w["title"] == "menu-test-gtk4", 30)
    check_menu_titles(session, checks, "gtk4", ["File", "Edit", "View"])

    def hidden_events():
        return [e["value"] for e in read_events(log) if e["event"] == "menubar-hidden"]

    session.call("lock")
    checks.check("the screen is locked", wait_for(lambda: session.call("locked"), 5))
    state = wait_menu(session, lambda s: not s["shown"])
    checks.check("the global menu is hidden while the screen is locked", not state["shown"], str(state))
    session.call("unlock")
    state = wait_menu(session, lambda s: s["shown"] and s["titles"][1:] == ["File", "Edit", "View"])
    checks.check("the global menu returns after unlocking", state["shown"] and state["titles"][1:] == ["File", "Edit", "View"],
                 str(state))
    left = session.call("topBar")["left"]["items"]
    checks.check("after unlocking, the global menu is right after the Activities button",
                 left[:2] == ["activities", "globalMenu"], str(left))
    checks.check("the window kept its menu bar hidden through the lock",
                 bool(hidden_events()) and all(hidden_events()), str(hidden_events()))

    session.gsettings("org.gnome.shell", "enabled-extensions",
                      json.dumps([TEST_EXTENSION, *TOP_BAR_EXTENSIONS]).replace('"', "'"))
    checks.check("disabling the extension shows the window's menu bar again",
                 wait_for(lambda: hidden_events()[-1:] == [False], 10), str(hidden_events()))
    # An actor wider than the top bar's free width in the left box shows how much of the top bar the left box has.
    session.eval("(() => { global._spacer = new imports.gi.St.Widget({width: 1500}); "
                 "Main.panel._leftBox.add_child(global._spacer); return 1; })()")
    time.sleep(1)
    bar = session.call("topBar")
    session.eval("(() => { global._spacer.destroy(); return 1; })()")
    checks.check("disabling the extension gives the top bar GNOME Shell's layout, where the left box ends at the middle "
                 "of the work area, short of the status area", 0 < bar["left"]["x"] + bar["left"]["width"] < bar["right"]["x"],
                 str(bar))
    checks.check("disabling the extension makes global-menu-registrar give up its name",
                 wait_for(lambda: registrar_owner(session) is None, 10), str(registrar_owner(session)))
    session.logout()
    return {"menubar_hidden": hidden_events()}


EXTRA_MENUS = [f"Extra {letter}" for letter in "GHIJKLMNOPQRSUWXYZ"]


@test
def global_menu_overflow(session, checks, out_dir):
    """A window with more menus than fit into the top bar, the test window of apps/menuapp.py with 18 further menus.
    The menus have the width of the top bar up to the status area, which keeps its full width, as the clock is in the
    status area with Just Perfection, where GNOME Shell would end them at the middle of the work area. The menus which fit keep their full width, and
    the others are submenus of the overflow button. Alt with the mnemonic of such a menu opens its submenu there, and its
    item acts when clicked. When the top bar has less space, as with an actor of 300 pixels added before the menus or an
    indicator of 300 pixels added to the status area, more menus move into the overflow button, and back when it is
    gone."""
    install_global_menu(session)
    log = out_dir / "menuapp-gtk4.log"
    session.login()
    session.call("spawnCommandLine", f"env MENUAPP_EXTRA_MENUS={len(EXTRA_MENUS)} python3 {APPS_DIR}/menuapp.py gtk4 {log}")
    window = shown_window(session, None, lambda w: w["title"] == "menu-test-gtk4", 30)
    checks.check("the window opened", bool(window), str(window_summary(window)))

    titles = ["File", "Edit", "View", *EXTRA_MENUS]
    # Right after the buttons are created, the menus which fit are counted only at the next layout of the top bar.
    state = wait_menu(session, lambda s: s["titles"][1:] == titles and 0 < len(s["overflowed"]) < len(titles), 30)
    overflowed = state["overflowed"]
    checks.check("the menus which do not fit are the last ones, in the overflow button",
                 bool(overflowed) and len(overflowed) < len(titles) and overflowed == titles[len(titles) - len(overflowed):],
                 str(state))
    bar = session.call("topBar")
    left_end = bar["left"]["x"] + bar["left"]["width"]
    checks.check("the menus have the width of the top bar up to the status area, and the status area its natural width",
                 left_end == bar["right"]["x"] and bar["right"]["width"] == bar["right"]["naturalWidth"] and
                 bar["right"]["x"] + bar["right"]["width"] == bar["width"], str(bar))
    check_menu_keys(session, checks, "overflow", titles, "f")

    last = overflowed[-1]
    letter = last[-1]
    session.press(letter.lower(), "Alt_L")
    state = wait_menu(session, lambda s: menu_open(s, last) and s["focus"] == f"Item {letter}")
    checks.check(f"Alt+{letter} opens {last} in the overflow button with the keyboard focus on its item",
                 menu_open(state, last) and state["focus"] == f"Item {letter}", str(state))
    # The overflow button stays open, and the keyboard focus moves into the submenu of the other menu.
    previous = overflowed[-2]
    session.press(previous[-1].lower())
    state = wait_menu(session, lambda s: menu_open(s, previous) and s["focus"] == f"Item {previous[-1]}")
    checks.check(f"then {previous[-1]}, which no item of {last} has, opens {previous} with the keyboard focus on its item",
                 menu_open(state, previous) and state["focus"] == f"Item {previous[-1]}", str(state))
    session.press(letter.lower(), "Alt_L")
    state = wait_menu(session, lambda s: menu_open(s, last) and s["focus"] == f"Item {letter}")
    checks.check(f"then Alt+{letter} opens {last} again with the keyboard focus on its item",
                 menu_open(state, last) and state["focus"] == f"Item {letter}", str(state))
    close_menus(session)

    def activated():
        return [e["value"] for e in read_events(log) if e["event"] == "activate"]

    click_path(session, [last, f"Item {letter}"])
    checks.check(f"clicking {last}, Item {letter} in the overflow button activates the item",
                 wait_for(lambda: f"Item _{letter}" in activated(), 5), str(activated()))

    session.eval("(() => { global._spacer = new imports.gi.St.Widget({width: 300}); "
                 "Main.panel._leftBox.insert_child_at_index(global._spacer, 0); return 1; })()")
    narrower = wait_menu(session, lambda s: len(s["overflowed"]) > len(overflowed))
    checks.check("with less space in the top bar, more menus move into the overflow button",
                 len(narrower["overflowed"]) > len(overflowed), f"{narrower['overflowed']}, was {overflowed}")
    session.eval("(() => { global._spacer.destroy(); return 1; })()")
    wider = wait_menu(session, lambda s: s["overflowed"] == overflowed)
    checks.check("with the space back, the same menus fit again", wider["overflowed"] == overflowed,
                 f"{wider['overflowed']}, was {overflowed}")

    session.call("addStatusIndicator", 300)
    with_indicator = wait_menu(session, lambda s: len(s["overflowed"]) > len(overflowed))
    bar = session.call("topBar")
    checks.check("with an indicator added to the status area, more menus move into the overflow button, and the status "
                 "area keeps its natural width", len(with_indicator["overflowed"]) > len(overflowed) and
                 bar["right"]["width"] == bar["right"]["naturalWidth"] and
                 bar["left"]["x"] + bar["left"]["width"] <= bar["right"]["x"],
                 f"{with_indicator['overflowed']}, was {overflowed}, {bar}")
    session.call("removeStatusIndicator")
    without_indicator = wait_menu(session, lambda s: s["overflowed"] == overflowed)
    checks.check("with the indicator removed, the same menus fit again", without_indicator["overflowed"] == overflowed,
                 f"{without_indicator['overflowed']}, was {overflowed}")
    session.logout()
    return {"overflowed": overflowed, "narrower": narrower["overflowed"], "with_indicator": with_indicator["overflowed"]}


# Follows with weak references, which do not keep an object, every window created and, each time the menus of the global
# menu change, its buttons with their menus.
FOLLOW_OBJECTS = """(() => {
    const bar = Main.extensionManager.lookup('global-menu@mitar.tnode.com').stateObj._menuBar;
    const seen = new WeakSet();
    const followed = {buttons: [], menus: [], windows: []};
    const follow = (kind, object) => {
        if (!seen.has(object))
            followed[kind].push(new WeakRef(object));
        seen.add(object);
    };
    global.display.connect('window-created', (_display, window) => follow('windows', window));
    bar.connect('changed', () => {
        for (const button of bar._buttons) {
            follow('buttons', button);
            follow('menus', button.menu);
        }
    });
    global.followedObjects = followed;
    return true;
})()"""

# The number of the objects FOLLOW_OBJECTS followed, and of those GNOME Shell still has after a garbage collection.
KEPT_OBJECTS = """(() => {
    imports.system.gc();
    return Object.fromEntries(Object.entries(global.followedObjects).map(([kind, references]) =>
        [kind, {followed: references.length, kept: references.filter(reference => reference.deref()).length}]));
})()"""


@test
def global_menu_memory(session, checks, out_dir):
    """GNOME Shell releases the buttons of the global menu, their menus and the windows once they are gone. The GTK 4
    window of apps/menuapp.py opens, has its File menu opened and closes, several times. A handler connected with
    GNOME Shell's connectObject() keeps the object it is connected to until it is disconnected, which GNOME Shell does
    by itself only when that object, or the one the handler is for, is an actor which is destroyed. A menu, a window and
    the menu bar are not actors. GNOME Shell itself keeps the last window which closed. tiling-assistant, which
    configure-gnome-desktop.sh disables, keeps every window with such a handler and is disabled here too."""
    install_global_menu(session)
    session.gsettings("org.gnome.shell", "disabled-extensions", "['tiling-assistant@ubuntu.com']")
    log = out_dir / "menuapp-gtk4.log"
    session.login()
    session.eval(FOLLOW_OBJECTS)
    titles = ["File", "Edit", "View"]
    rounds, shown = 8, 0
    for _ in range(rounds):
        session.call("spawnCommandLine", f"python3 {APPS_DIR}/menuapp.py gtk4 {log}")
        window = shown_window(session, None, lambda w: w["title"] == "menu-test-gtk4", 30)
        state = wait_menu(session, lambda s: s["titles"][1:] == titles, 30)
        if not window or state["titles"][1:] != titles:
            break
        click_path(session, ["File"])
        close_menus(session)
        session.eval(f"(() => {{ global.display.list_all_windows().find(w => w.get_id() === {window['id']})"
                     ".delete(global.get_current_time()); return true; })()")
        state = wait_menu(session, lambda s: not s["titles"][1:])
        if session.windows() or state["titles"][1:]:
            break
        shown += 1
    checks.check(f"{rounds} times, a window opened with its menus in the top bar, which were gone once it closed",
                 shown == rounds, str([shown, state, session.windows()]))

    # A garbage collection can leave objects which the next one frees.
    limits = {"buttons": 0, "menus": 0, "windows": 1}
    kept = {}

    def released():
        kept.update(session.eval(KEPT_OBJECTS))
        return all(kept[kind]["kept"] <= limit for kind, limit in limits.items())

    wait_for(released, 20, 0.5)
    for kind, limit in limits.items():
        least = rounds if kind == "windows" else rounds * len(titles)
        checks.check(f"GNOME Shell keeps at most {limit} of the {kind} which are gone",
                     kept[kind]["followed"] >= least and kept[kind]["kept"] <= limit, str(kept[kind]))
    session.logout()
    return {"kept": kept}


@test
def global_menu_dynamic(session, checks, out_dir):
    """A menu or a submenu which the application changes when it is told that it opened is drawn with its new items only,
    and not with the old ones first, as it stays invisible for a moment after it opened. This holds for items which the
    application replaces and for a label which it changes. A change which comes later is shown when it comes, and an
    application which does not answer does not keep its menu from being drawn. The menu is open while it is invisible, so
    a key pressed right after the one which opens it acts on the menu and not on the window, and when the pointer moves on
    to other menus meanwhile, only the last one is drawn. The application is told once that a menu opened, and once that
    it closed. The menus are those of apps/dynamicmenuapp.py. They stay invisible for longer than on the desktop, so that
    the application has changed them by then also on a slow computer."""
    delay = 0.6
    install_global_menu(session)
    session.login()
    session.call("setGlobalMenuDrawDelay", int(delay * 1000))
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/dynamicmenuapp.py")

    def app(method):
        return session.bus.call_sync("local.DynamicMenuApp", "/local/DynamicMenuApp", "local.DynamicMenuApp", method, None,
                                     None, Gio.DBusCallFlags.NONE, 10000, None).unpack()

    def labels(items):
        return [[item["label"], labels(item["items"])] if "items" in item else item["label"] for item in items]

    def drawn(*actions):
        """Performs actions, waiting after each until what it opened is drawn, and returns the items of the open menu each
        time they changed on the screen."""
        session.call("recordGlobalMenu", True)
        for action in actions:
            action()
            time.sleep(delay + 1)
        return [labels(items) for items in session.call("recordGlobalMenu", False) if items is not None]

    window = shown_window(session, None, lambda w: w["title"] == "dynamic-menu-window", 30)
    titles = ["Rows", "Marks", "Nested", "Later", "Silent"]
    state = wait_menu(session, lambda s: s["titles"][1:] == titles, 20)
    if not checks.check("the window opened, and the top bar shows its menus", bool(window) and state["titles"][1:] == titles,
                        str([window_summary(window), state])):
        return {}

    states = drawn(lambda: session.call("clickGlobalMenu", "Rows"))
    checks.check("a menu whose item is replaced when it opens is drawn with the new item only", states == [["Row 1", "Keep"]],
                 str(states))
    close_menus(session)
    events = app("Events")[0]
    checks.check("the application is told once that the menu opened and once that it closed",
                 [e for e in events if e.endswith(" Rows")] == ["opened Rows", "closed Rows"], str(events))

    states = drawn(lambda: session.call("clickGlobalMenu", "Marks"))
    checks.check("a menu whose item changes its label when it opens is drawn with the new label only", states == [["Mark 1"]],
                 str(states))
    close_menus(session)

    states = drawn(lambda: session.call("clickGlobalMenu", "Nested"), lambda: session.call("clickGlobalMenuItem", "Sub"))
    checks.check("a submenu whose item is replaced when it opens is drawn with the new item only",
                 states == [["Sub"], [["Sub", ["Sub row 1", "Sub keep"]]]], str(states))
    close_menus(session)

    states = drawn(lambda: session.call("clickGlobalMenu", "Later"), lambda: app("ChangeLater"))
    checks.check("a change which comes after the menu was drawn is shown", states == [["Later 0"], ["Later 1"]], str(states))
    close_menus(session)

    states = drawn(lambda: session.call("clickGlobalMenu", "Silent"))
    checks.check("a menu is drawn also when the application does not answer", states == [["Silent item"]], str(states))
    close_menus(session)

    # Both keys are pressed before the menu is drawn.
    session.call("activateWindow", window["id"])
    time.sleep(1)
    session.press("r", "Alt_L")
    session.press("k")
    clicked = wait_for(lambda: "clicked Keep" in app("Events")[0], 5)
    checks.check("a key pressed right after the one which opens a menu chooses an item of the menu",
                 bool(clicked) and app("Text")[0] == "", str([app("Events")[0][-6:], app("Text")[0]]))
    close_menus(session)

    session.call("setGlobalMenuDrawDelay", 2000)
    session.call("recordGlobalMenu", True)
    session.call("clickGlobalMenu", "Later")
    for title in ("Marks", "Rows"):
        session.call("hoverTopBar", title)
    state = wait_menu(session, lambda s: s["open"] == "Rows")
    time.sleep(3)
    states = [labels(items) for items in session.call("recordGlobalMenu", False) if items is not None]
    checks.check("when the pointer moves over menus which are not drawn yet, only the last one is drawn",
                 state["open"] == "Rows" and len(states) == 1 and states[0][1:] == ["Keep"], str([state["open"], states]))
    close_menus(session)
    events = wait_for(lambda: (lambda e: e if sum(x.startswith("opened") for x in e) == sum(x.startswith("closed") for x in e)
                               else None)(app("Events")[0]), 5)
    checks.check("the application is told that each menu which opened closed", bool(events), str(app("Events")[0]))
    session.logout()
    return {}


@test
def global_menu_registrar(session, checks, out_dir):
    """A window whose menu was registered with global-menu-registrar only after the window was shown keeps its menu in
    the top bar while the application registers the menu of a further window which it did not open yet, and once that
    window is open, each of the two has its own menu. Electron registers a window before mutter shows it, but Visual
    Studio Code ends the registration of its first window shortly after it starts and makes it again while the window is
    shown. The windows are those of apps/registrarapp.py, which registers a menu when the test asks for it, so the order
    does not depend on the speed of the computer."""
    install_global_menu(session)
    session.login()
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/registrarapp.py")

    def app(method, number):
        session.bus.call_sync("local.RegistrarApp", "/local/RegistrarApp", "local.RegistrarApp", method,
                              GLib.Variant("(u)", (number,)), None, Gio.DBusCallFlags.NONE, 10000, None)

    def usable_menus():
        """Returns the numbers of the menus which the global menu can use, as the application answered for them."""
        return session.eval(f"Main.extensionManager.lookup('{GLOBAL_MENU}').stateObj._registrar._registrations"
                            ".filter(r => r.verified).map(r => r.windowId)")

    def check_menu(description, window, number):
        """Checks that a window has the focus and the top bar shows the menu with the given number."""
        def shown(state):
            return (state["menuKey"] or "").endswith(f"/menu/{number}") and state["titles"][1:] == [f"Menu {number}"]
        state = wait_menu(session, shown)
        focus = find(session.windows(), lambda w: w["focused"])
        checks.check(description, shown(state) and bool(focus) and focus["id"] == window["id"],
                     str([state, window_summary(focus), usable_menus()]))

    first = shown_window(session, None, lambda w: w["title"] == "registrar-window-1", 30)
    state = menu_state(session)
    checks.check("the first window opened, focused, without a menu in the top bar",
                 bool(first) and first["focused"] and state["shown"] and not state["titles"][1:],
                 str([window_summary(first), state]))
    if not first:
        return {}

    app("RegisterMenu", 1)
    check_menu("the top bar shows the menu of the first window, registered after the window was shown", first, 1)

    # The global menu chooses the menu of the focused window again at the moment it can use a further menu.
    app("RegisterMenu", 2)
    checks.check("the global menu can use the menu of a second window, which is not open yet",
                 bool(wait_for(lambda: usable_menus() == [1, 2], 10)), str(usable_menus()))
    check_menu("the top bar still shows the menu of the first window", first, 1)

    app("OpenWindow", 2)
    second = wait_for(lambda: find(session.windows(),
                                   lambda w: w["title"] == "registrar-window-2" and w["width"] > 0), 30)
    checks.check("the second window opened", bool(second), str(session.windows()))
    if not second:
        return {}
    session.call("activateWindow", second["id"])
    check_menu("the top bar shows the menu of the second window once it has the focus", second, 2)
    session.call("activateWindow", first["id"])
    check_menu("the top bar shows the menu of the first window again once it has the focus again", first, 1)
    session.logout()
    return {}


@test
def fixed_size_window_centered(session, checks, out_dir):
    """With center-new-windows off, as configure-gnome-desktop.sh sets it, a window which can be resized opens in the
    first free spot, and a window of a fixed size without a parent opens in the middle of the work area, as Claude
    Desktop's Quick Entry should (patches/mutter/center-fixed-size-windows.patch). The windows are GTK 3, which declares
    the fixed size before the window's first commit, as Electron does."""
    session.login()
    setting = subprocess.run(["gsettings", "get", "org.gnome.mutter", "center-new-windows"], capture_output=True,
                             text=True).stdout.strip()
    checks.check("center-new-windows is off", setting == "false", setting)
    work_area = session.eval("""(() => {
        const area = Main.layoutManager.getWorkAreaForMonitor(Main.layoutManager.primaryIndex);
        return {x: area.x, y: area.y, width: area.width, height: area.height};
    })()""")

    def centered(window):
        x = work_area["x"] + (work_area["width"] - window["width"]) // 2
        y = work_area["y"] + (work_area["height"] - window["height"]) // 2
        return abs(window["x"] - x) <= 1 and abs(window["y"] - y) <= 1

    windows = {}
    for title, fixed in (("resizable-window", ""), ("fixed-size-window", " fixed")):
        session.call("spawnCommandLine", f"python3 {APPS_DIR}/sizedwindow.py gtk3 {title} 400 300{fixed}")
        windows[title] = shown_window(session, None, lambda w, title=title: w["title"] == title, 30)
        checks.check(f"the window {title} opened", bool(windows[title]), str(window_summary(windows[title])))
    resizable, fixed = windows["resizable-window"], windows["fixed-size-window"]
    checks.check("the window which can be resized is not in the middle of the work area",
                 bool(resizable) and not centered(resizable), str([work_area, window_summary(resizable)]))
    checks.check("the window of a fixed size is in the middle of the work area", bool(fixed) and centered(fixed),
                 str([work_area, window_summary(fixed)]))
    session.logout()
    return {}


@test
def looking_glass_focus(session, checks, out_dir):
    """Creating Looking Glass leaves the keyboard with the focused window. Just Perfection creates it a second after it
    is enabled, at every login, and Looking Glass, created hidden, selects its first page then, which moved the key focus
    to its hidden notebook without patches/gnome-shell/looking-glass-focus-while-hidden.patch, so the keys typed afterwards
    reached no window. Opened, Looking Glass has the key focus in its entry, and once it is closed the window has the
    keyboard again. The window is the GTK 4 window of apps/menuapp.py, which logs the text of its text field."""
    log = out_dir / "menuapp-gtk4.log"
    session.login()
    session.call("spawnCommandLine", f"python3 {APPS_DIR}/menuapp.py gtk4 {log}")
    window = shown_window(session, None, lambda w: w["title"] == "menu-test-gtk4", 30)
    checks.check("the window opened, focused", bool(window and window["focused"]), str(window_summary(window)))
    if not window:
        return {}

    def text():
        return next((e["value"] for e in reversed(read_events(log)) if e["event"] == "text"), "")

    def key_focus():
        return session.eval("(() => { const focus = global.stage.get_key_focus(); "
                            "const entry = Main.lookingGlass?._entry; "
                            "return focus && entry && [entry, entry.clutter_text].includes(focus) ? 'entry' : "
                            "focus?.constructor.name ?? null; })()")

    session.type_text("a")
    checks.check("a typed into the window reaches its text field", wait_for(lambda: text() == "a", 5), repr(text()))
    session.eval("(() => { Main.createLookingGlass(); return true; })()")
    created = key_focus()
    session.type_text("b")
    checks.check("creating Looking Glass leaves the key focus with the window, where b reaches the text field",
                 created is None and wait_for(lambda: text() == "ab", 5), repr([created, text()]))

    session.eval("(() => { Main.lookingGlass.open(); return true; })()")
    opened = wait_for(lambda: key_focus() == "entry", 5)
    checks.check("opened, Looking Glass has the key focus in its entry", bool(opened), repr(key_focus()))
    session.eval("(() => { Main.lookingGlass.close(); return true; })()")
    time.sleep(1)
    closed = key_focus()
    expected = text() + "c"
    session.type_text("c")
    checks.check("once Looking Glass is closed, c reaches the text field of the window",
                 closed is None and wait_for(lambda: text() == expected, 5), repr([closed, text()]))
    session.logout()
    return {"events": read_events(log)}



def main():
    name, out_dir = sys.argv[1], pathlib.Path(sys.argv[2])
    if name not in TESTS:
        print(f"unknown test {name}, known are {', '.join(TESTS)}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    checks = Checks(name, out_dir)
    session = Session(out_dir)
    skipped = session.apply_desktop_settings()
    (out_dir / "settings-skipped.txt").write_text("".join(f"{key}\n" for key in skipped))
    session.enable_extensions(TEST_EXTENSION)
    extra = {}
    try:
        extra = TESTS[name](session, checks, out_dir) or {}
    except Exception as error:  # noqa: BLE001 - any failure of the test is reported as one
        checks.check("test ran to its end", False, f"{type(error).__name__}: {error}")
    # Neither the session nor logging out of it may leave a unit failed, as at-spi-dbus-bus.service did at a logout.
    failed = session.failed_units()
    checks.check("no unit of the user's service manager failed", not failed, str(failed))
    return checks.finish(**extra)


if __name__ == "__main__":
    sys.exit(main())
