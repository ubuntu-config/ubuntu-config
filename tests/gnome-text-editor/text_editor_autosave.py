"""Test that Text Editor autosaves its session a few seconds after every change. See README.

Usage: text_editor_autosave.py TEXT_EDITOR OUT_DIR

TEXT_EDITOR is the gnome-text-editor binary to run, with the GTK it is to use already on LD_LIBRARY_PATH, and with
GSettings set up by run-text-editor-autosave.sh to read a keyfile from the XDG config home. Each scenario starts Text
Editor with XDG homes of its own under OUT_DIR/SCENARIO, waits for it to save its session, opens two files one after
the other in the running instance, waits each time for the session saved with that file, and quits it. The scenario
slow-draft-save reads a large text from standard input instead, see run_slow_draft_scenario. Text Editor's output goes
to OUT_DIR/SCENARIO/text-editor.log. The exit status is 0 when every check passed.
"""

import os
import re
import subprocess
import sys
import time

from gi.repository import Gio, GLib

APP_ID = "org.gnome.TextEditor"

# The time Text Editor has to save after the auto-save delay has passed.
SLACK = 5

# GLib fires timeouts of whole seconds up to a quarter of a second early, to group them with other timeouts.
EARLY = 0.5

# The time the first run of windows-restored-by-gtk has to load its file and autosave the session with it.
RUN_1_TIMEOUT = 30

# Each scenario has the auto-save-delay written to the keyfile before Text Editor starts, None for none, and the
# delay set while the save after opening the first file is pending, None to leave it.
SCENARIOS = [
    {"name": "default-delay", "start_delay": None, "pending_delay": None},
    # Text Editor binds auto-save-delay while it starts, before it enables auto-save, so a delay other than the
    # default changes the session before auto-save is enabled.
    {"name": "delay-set-before-start", "start_delay": 5, "pending_delay": None},
    # Changing the delay removes the pending auto-save, and has to schedule a new one with the new delay. The keyfile
    # exists from the start, so that Text Editor's settings backend notices the change.
    {"name": "delay-changed-while-pending", "start_delay": 3, "pending_delay": 4},
]

DEFAULT_DELAY = 3

XK_DOWN = 0xff54
XK_RIGHT = 0xff53
XK_PAGE_UP = 0xff55
XK_RETURN = 0xff0d
XK_F4 = 0xffc1
XK_F8 = 0xffc5
XK_F10 = 0xffc7
XK_SHIFT_L = 0xffe1
XK_CONTROL_L = 0xffe3
XK_ALT_L = 0xffe9
XK_2 = 0x0032
XK_W = 0x0077

# The size of the text slow-draft-save reads from standard input. Text Editor writes a draft at a few megabytes a
# second, and at more than ten on a fast machine, so writing this one lasts several seconds. Text Editor then uses
# about 600 MB of memory.
SLOW_DRAFT_MEGABYTES = 96

# The size of the file the scenarios of LOAD_SCENARIOS open. Text Editor loads a few megabytes a second, so loading
# it lasts for several seconds also on a fast machine.
LOAD_MEGABYTES = 32

failures = []


def check(condition, message):
    print(("ok:   " if condition else "FAIL: ") + message)
    if not condition:
        failures.append(message)


def scenario_env(base):
    env = dict(os.environ)
    for name in ("data", "config", "state", "cache"):
        path = os.path.join(base, "xdg", name)
        os.makedirs(path, exist_ok=True)
        env["XDG_%s_HOME" % name.upper()] = path
    return env


def write_settings(env, delay):
    settings_dir = os.path.join(env["XDG_CONFIG_HOME"], "glib-2.0", "settings")
    os.makedirs(settings_dir, exist_ok=True)
    with open(os.path.join(settings_dir, "keyfile"), "w") as f:
        f.write("[org/gnome/TextEditor]\nauto-save-delay=uint32 %d\n" % delay)


def state_path(env):
    return os.path.join(env["XDG_DATA_HOME"], APP_ID, "session.gvariant")


def saved_uris(path):
    """The URIs of the pages in Text Editor's session state at path."""
    with open(path, "rb") as f:
        data = f.read()
    state = GLib.Variant.new_from_bytes(GLib.VariantType("a{sv}"), GLib.Bytes.new(data), False).unpack()
    return [p.get("uri") for w in state.get("windows", []) for p in w.get("pages", [])]


def wait_for_save(env, after_ns, timeout, uri=None):
    """Waits until the session state is written later than after_ns, with uri among its pages when given.

    Returns the seconds from after_ns to that write, or None when there was none within timeout seconds.
    """
    path = state_path(env)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            mtime_ns = os.stat(path).st_mtime_ns
            if mtime_ns > after_ns and (uri is None or uri in saved_uris(path)):
                return (mtime_ns - after_ns) / 1e9
        except (FileNotFoundError, GLib.Error):
            pass
        time.sleep(0.2)
    return None


def describe(after, timeout):
    return "after %.1f s" % after if after is not None else "not within %d s" % timeout


def wait_for_name(timeout=30):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    deadline = time.time() + timeout
    while time.time() < deadline:
        reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                              GLib.Variant("(s)", (APP_ID,)), GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, -1, None)
        if reply.unpack()[0]:
            return True
        time.sleep(0.2)
    return False


def quit_text_editor(proc):
    # app.quit saves the session of Text Editor and quits.
    subprocess.run(["gdbus", "call", "--session", "--dest", APP_ID, "--object-path", "/org/gnome/TextEditor",
                    "--method", "org.gtk.Actions.Activate", "quit", "[]", "{}"],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        check(False, "Text Editor quit within 30 seconds")


def make_file(base, name):
    path = os.path.join(base, name)
    with open(path, "w") as f:
        f.write("The file %s.\n" % name)
    return path, GLib.filename_to_uri(path, None)


def run_scenario(text_editor, out, scenario):
    name = scenario["name"]
    base = os.path.join(out, name)
    env = scenario_env(base)
    delay = DEFAULT_DELAY
    if scenario["start_delay"] is not None:
        write_settings(env, scenario["start_delay"])
        delay = scenario["start_delay"]
    first, first_uri = make_file(base, "first.txt")
    second, second_uri = make_file(base, "second.txt")

    with open(os.path.join(base, "text-editor.log"), "w") as log:
        started_ns = time.time_ns()
        proc = subprocess.Popen([text_editor], stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return

        after = wait_for_save(env, started_ns, delay + SLACK)
        check(after is not None, "%s: the session was autosaved after the start (%s)" % (name, describe(after, delay + SLACK)))

        # A file opened in the running instance is a change of the session like any edit.
        opened_ns = time.time_ns()
        subprocess.run([text_editor, first], stdout=log, stderr=subprocess.STDOUT, env=env, check=True)
        if scenario["pending_delay"] is None:
            after = wait_for_save(env, opened_ns, delay + SLACK, first_uri)
            check(after is not None, "%s: the session was autosaved with the first file (%s)" % (
                name, describe(after, delay + SLACK)))
        else:
            # One second after the change, the save it scheduled is still pending.
            time.sleep(1)
            delay = scenario["pending_delay"]
            changed_ns = time.time_ns()
            subprocess.run(["gsettings", "set", "org.gnome.TextEditor", "auto-save-delay", str(delay)], env=env, check=True)
            after = wait_for_save(env, changed_ns, delay + SLACK, first_uri)
            check(after is not None, "%s: the session was autosaved with the first file after the delay changed (%s)" % (
                name, describe(after, delay + SLACK)))
            # A save sooner than the new delay is the one scheduled before, when Text Editor missed the change.
            if after is not None:
                check(after >= delay - EARLY, "%s: that save followed the new delay of %d s" % (name, delay))

        opened_ns = time.time_ns()
        subprocess.run([text_editor, second], stdout=log, stderr=subprocess.STDOUT, env=env, check=True)
        after = wait_for_save(env, opened_ns, delay + SLACK, second_uri)
        check(after is not None, "%s: the session was autosaved with the second file (%s)" % (
            name, describe(after, delay + SLACK)))

        quit_text_editor(proc)
    check(proc.returncode == 0, "%s: Text Editor exited with status %s" % (name, proc.returncode))
    saved = saved_uris(state_path(env)) if os.path.exists(state_path(env)) else []
    check(first_uri in saved and second_uri in saved, "%s: quitting saved the session with both files" % name)


def draft_sizes(env):
    """The sizes of the draft files, by their draft IDs."""
    drafts = os.path.join(env["XDG_DATA_HOME"], APP_ID, "drafts")
    sizes = {}
    for name in os.listdir(drafts) if os.path.isdir(drafts) else []:
        try:
            sizes[name] = os.stat(os.path.join(drafts, name)).st_size
        except FileNotFoundError:
            pass
    return sizes


def saved_draft_ids(path):
    """The draft IDs in the list of drafts of Text Editor's session state at path."""
    with open(path, "rb") as f:
        data = f.read()
    state = GLib.Variant.new_from_bytes(GLib.VariantType("a{sv}"), GLib.Bytes.new(data), False).unpack()
    return [d.get("draft-id") for d in state.get("drafts", [])]


def wait_for(condition, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def run_slow_draft_scenario(text_editor, out):
    """Checks that the state saved last is the newest one also when an earlier save writes a large draft.

    A save captures the session state when it is requested, and writes it only after it wrote its drafts. Writing a
    draft for the first time adds it to the session's list of drafts, after that save captured the state, and
    requests another save, whose state has the draft in the list. While the first save still writes the large draft,
    the second one has no draft to write, so it would write its state first, and the first save would then write its
    older state, without the draft in the list, over it. The list of drafts is checked rather than the pages, since a
    page which is still loading is left out of the state, and a file loads for seconds while a large document is shown.
    """
    name = "slow-draft-save"
    base = os.path.join(out, name)
    env = scenario_env(base)
    delay = 1
    write_settings(env, delay)
    size = SLOW_DRAFT_MEGABYTES * 1000 * 1000
    text = os.path.join(base, "standard-input.txt")
    with open(text, "w") as f:
        f.write(("x" * 99 + "\n") * (size // 100))

    def writing_draft():
        return [draft_id for draft_id, s in draft_sizes(env).items() if 0 < s < size]

    with open(os.path.join(base, "text-editor.log"), "w") as log:
        started_ns = time.time_ns()
        proc = subprocess.Popen([text_editor], stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return
        check(wait_for_save(env, started_ns, delay + SLACK) is not None, "%s: the session was autosaved after the start" % name)

        with open(text) as stdin:
            subprocess.run([text_editor, "-"], stdin=stdin, stdout=log, stderr=subprocess.STDOUT, env=env, check=True)
        writing = wait_for(writing_draft, 120)
        check(writing, "%s: Text Editor started writing the draft of standard input" % name)
        if writing:
            draft_id = writing_draft()[0]
            # When writing the draft lasts no longer than the delay, the scenario does not test anything.
            time.sleep(delay + 1)
            check(draft_id in writing_draft(), "%s: writing the draft lasted longer than the auto-save delay" % name)
            check(wait_for(lambda: draft_sizes(env).get(draft_id) == size, 120), "%s: the whole draft was written" % name)
            time.sleep(delay + SLACK)
            listed = saved_draft_ids(state_path(env)) if os.path.exists(state_path(env)) else []
            check(draft_id in listed, "%s: the session saved last lists the draft" % name)

        # Quitting would ask what to do with the unsaved draft, which nobody answers here.
        proc.terminate()
        proc.wait()


def saved_selections(path, uri):
    """The selections saved for the pages of uri in Text Editor's session state at path, as [(line, offset), ...]."""
    with open(path, "rb") as f:
        data = f.read()
    state = GLib.Variant.new_from_bytes(GLib.VariantType("a{sv}"), GLib.Bytes.new(data), False).unpack()
    return [p.get("selection") for w in state.get("windows", []) for p in w.get("pages", []) if p.get("uri") == uri]


def press_keys(chords):
    """Presses key combinations one after the other, through mutter's remote desktop API, in the focused window.

    Each chord is a tuple of keysyms, pressed in their order and released in the reverse one, so a modifier comes
    first, as in (XK_CONTROL_L, XK_PAGE_UP).
    """
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    desktop = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, "org.gnome.Mutter.RemoteDesktop",
                                     "/org/gnome/Mutter/RemoteDesktop", "org.gnome.Mutter.RemoteDesktop", None)
    session_path = desktop.call_sync("CreateSession", None, Gio.DBusCallFlags.NONE, -1, None).unpack()[0]
    session = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, "org.gnome.Mutter.RemoteDesktop", session_path,
                                     "org.gnome.Mutter.RemoteDesktop.Session", None)
    session.call_sync("Start", None, Gio.DBusCallFlags.NONE, -1, None)
    for chord in chords:
        for keysym, pressed in [(k, True) for k in chord] + [(k, False) for k in reversed(chord)]:
            session.call_sync("NotifyKeyboardKeysym", GLib.Variant("(ub)", (keysym, pressed)), Gio.DBusCallFlags.NONE, -1,
                              None)
            time.sleep(0.05)
        time.sleep(0.2)
    session.call_sync("Stop", None, Gio.DBusCallFlags.NONE, -1, None)


def run_cursor_scenario(text_editor, out):
    """Checks that moving the cursor is autosaved, since the session state has the selection of every page.

    The cursor is moved with the Down key, which mutter's remote desktop API sends to the focused Text Editor window.
    The save is recognized by its content, a selection which is no longer at the start of the file, so that a save
    requested before the key was pressed does not count.
    """
    name = "cursor-moved"
    base = os.path.join(out, name)
    env = scenario_env(base)
    delay = DEFAULT_DELAY
    path, uri = make_file(base, "lines.txt")
    with open(path, "w") as f:
        f.write("one\ntwo\nthree\n")
    start = [(0, 0), (0, 0)]

    with open(os.path.join(base, "text-editor.log"), "w") as log:
        started_ns = time.time_ns()
        proc = subprocess.Popen([text_editor, path], stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return
        after = wait_for_save(env, started_ns, delay + SLACK, uri)
        check(after is not None and saved_selections(state_path(env), uri) == [start],
              "%s: the session was autosaved with the cursor at the start of the file" % name)

        time.sleep(1)
        pressed_ns = time.time_ns()
        press_keys([(XK_DOWN,), (XK_DOWN,)])

        def moved():
            try:
                return (os.stat(state_path(env)).st_mtime_ns > pressed_ns and
                        saved_selections(state_path(env), uri) not in ([], [start]))
            except (FileNotFoundError, GLib.Error):
                return False

        saved = wait_for(moved, delay + SLACK)
        check(saved, "%s: the session was autosaved with the moved cursor (%s)" % (
            name, saved_selections(state_path(env), uri) if saved else "not within %d s" % (delay + SLACK)))
        quit_text_editor(proc)
    check(proc.returncode == 0, "%s: Text Editor exited with status %s" % (name, proc.returncode))


def first_window(path):
    """The first window of Text Editor's session state at path, as its size, whether it is maximized, the URIs of its
    pages in their order and the URI of its selected page, or None when there is no window or no state.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
        state = GLib.Variant.new_from_bytes(GLib.VariantType("a{sv}"), GLib.Bytes.new(data), False).unpack()
    except (FileNotFoundError, GLib.Error):
        return None
    windows = state.get("windows", [])
    if not windows:
        return None
    pages = windows[0].get("pages", [])
    return {
        "size": windows[0].get("size"),
        "maximized": windows[0].get("maximized"),
        "pages": [p.get("uri") for p in pages],
        "selected": next((p.get("uri") for p in pages if p.get("is-active")), None),
    }


# Each window scenario has the key combinations which change the window, a description of the change and whether the
# saved window shows it, given the window saved before the keys. The keys go to the focused Text Editor window,
# Ctrl+Page Up and Ctrl+Shift+Page Up to its tab view, Alt+F10 (toggle-maximized) and Alt+F8 (begin-resize) to
# mutter's window keybindings.
WINDOW_SCENARIOS = [
    ("tab-selected", [(XK_CONTROL_L, XK_PAGE_UP)], "the first page selected",
     lambda before, after: after["selected"] == before["pages"][0]),
    ("tab-moved", [(XK_CONTROL_L, XK_SHIFT_L, XK_PAGE_UP)], "the selected page moved in front of the other one",
     lambda before, after: after["pages"] == list(reversed(before["pages"]))),
    ("window-maximized", [(XK_ALT_L, XK_F10)], "the window maximized",
     lambda before, after: after["maximized"] is True),
    ("window-resized", [(XK_ALT_L, XK_F8)] + [(XK_RIGHT,)] * 5 + [(XK_RETURN,)], "the window resized",
     lambda before, after: after["size"] != before["size"]),
]


def run_window_scenario(text_editor, out, name, chords, description, changed):
    """Checks that a change of a window, which the session state has, is autosaved.

    Text Editor opens two files in one window, both given on its command line, since a file opened later from the
    command line opens in a window of its own. Alt+2 selects the second one, and the keys then change the window. The
    save is recognized by its content, so that a save requested before the keys were pressed does not count. The state
    saved when Text Editor quits has to show the change as well, which shows that the keys had an effect at all.
    """
    base = os.path.join(out, name)
    env = scenario_env(base)
    delay = DEFAULT_DELAY
    first, first_uri = make_file(base, "first.txt")
    second, second_uri = make_file(base, "second.txt")
    path = state_path(env)

    with open(os.path.join(base, "text-editor.log"), "w") as log:
        proc = subprocess.Popen([text_editor, first, second], stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return

        def both_saved(selected=None):
            window = first_window(path)
            return (window is not None and window["pages"] == [first_uri, second_uri] and
                    (selected is None or window["selected"] == selected))

        ready = wait_for(both_saved, delay + SLACK)
        if ready:
            press_keys([(XK_ALT_L, XK_2)])
            ready = wait_for(lambda: both_saved(second_uri), delay + SLACK)
        check(ready, "%s: the session was autosaved with both files in one window, the second one selected" % name)
        if ready:
            before = first_window(path)
            check(before["maximized"] is False, "%s: the window was saved as not maximized" % name)
            time.sleep(1)
            pressed_ns = time.time_ns()
            press_keys(chords)

            def saved_changed():
                window = first_window(path)
                try:
                    return os.stat(path).st_mtime_ns > pressed_ns and window is not None and changed(before, window)
                except FileNotFoundError:
                    return False

            saved = wait_for(saved_changed, delay + SLACK)
            check(saved, "%s: the session was autosaved with %s (%s)" % (
                name, description, first_window(path) if saved else "not within %d s" % (delay + SLACK)))
        quit_text_editor(proc)
    check(proc.returncode == 0, "%s: Text Editor exited with status %s" % (name, proc.returncode))
    if ready:
        after = first_window(path)
        check(after is not None and changed(before, after),
              "%s: quitting saved the session with %s, so the keys had an effect" % (name, description))


def run_restored_windows_scenario(text_editor, out):
    """Checks that Text Editor autosaves after GTK restored its windows.

    With patches/gnome-text-editor/restore-window-placement.patch and the save/restore API of patches/gtk4/, GTK
    restores the windows of the last run before Text Editor enables auto-save, and Text Editor creates a window for
    each of them, which changes the session while auto-save is still disabled. The first run opens a file, waits for
    the session autosaved with it and quits, so that GTK saves its window state, and the second run restores it.
    Without GTK's window state there is nothing to restore, as with Ubuntu's GTK or a Text Editor without the patch,
    and the scenario ends after the first run.
    """
    name = "windows-restored-by-gtk"
    base = os.path.join(out, name)
    env = scenario_env(base)
    delay = DEFAULT_DELAY
    first, first_uri = make_file(base, "first.txt")
    second, second_uri = make_file(base, "second.txt")

    with open(os.path.join(base, "text-editor-run1.log"), "w") as log:
        started_ns = time.time_ns()
        proc = subprocess.Popen([text_editor, first], stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: run 1: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return
        # Text Editor leaves a page out of the session state while its file still loads, so quitting earlier would
        # save the window without the file, and run 2 would restore no page into it. The timeout is generous, because
        # this wait only makes sure that run 1 loaded the file, and does not check how soon.
        after = wait_for_save(env, started_ns, RUN_1_TIMEOUT, first_uri)
        check(after is not None, "%s: run 1: the session was autosaved with the first file (%s)" % (
            name, describe(after, RUN_1_TIMEOUT)))
        quit_text_editor(proc)
    if after is None:
        return
    saved = saved_uris(state_path(env)) if os.path.exists(state_path(env)) else []
    check(first_uri in saved, "%s: run 1: quitting saved the session with the first file" % name)
    gtk_state = os.path.join(env["XDG_STATE_HOME"], "%s@fallback.state" % APP_ID)
    if not os.path.exists(gtk_state):
        print("skip: %s: GTK saved no window state, so it restores no window" % name)
        return

    with open(os.path.join(base, "text-editor-run2.log"), "w") as log:
        started_ns = time.time_ns()
        proc = subprocess.Popen([text_editor], stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: run 2: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return
        after = wait_for_save(env, started_ns, delay + SLACK, first_uri)
        check(after is not None, "%s: run 2: the session was autosaved after GTK restored the window (%s)" % (
            name, describe(after, delay + SLACK)))
        opened_ns = time.time_ns()
        subprocess.run([text_editor, second], stdout=log, stderr=subprocess.STDOUT, env=env, check=True)
        after = wait_for_save(env, opened_ns, delay + SLACK, second_uri)
        check(after is not None, "%s: run 2: the session was autosaved with the second file (%s)" % (
            name, describe(after, delay + SLACK)))
        quit_text_editor(proc)
    check(proc.returncode == 0, "%s: run 2: Text Editor exited with status %s" % (name, proc.returncode))


def window_count():
    """The number of windows of Text Editor, which GtkApplication exports on the session bus each under a path of its
    own below /org/gnome/TextEditor/window.
    """
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    try:
        reply = bus.call_sync(APP_ID, "/org/gnome/TextEditor/window", "org.freedesktop.DBus.Introspectable", "Introspect",
                              None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, -1, None)
    except GLib.Error:
        return 0
    return len(Gio.DBusNodeInfo.new_for_xml(reply.unpack()[0]).nodes)


def saved_windows(path):
    """The windows of Text Editor's session state at path, each as the URIs of its pages, None for a draft, or None
    when there is no state.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
        state = GLib.Variant.new_from_bytes(GLib.VariantType("a{sv}"), GLib.Bytes.new(data), False).unpack()
    except (FileNotFoundError, GLib.Error):
        return None
    return [[p.get("uri") for p in w.get("pages", [])] for w in state.get("windows", [])]


def saved_after(path, after_ns, windows):
    """Whether Text Editor's session state at path was written later than after_ns, with the given windows."""
    try:
        return os.stat(path).st_mtime_ns > after_ns and saved_windows(path) == windows
    except FileNotFoundError:
        return False


def run_last_tab_scenario(text_editor, out):
    """Checks that closing the last tab of a window closes the window, and that Text Editor quits with its last one.

    Text Editor opens one file at its start, and a second one from its command line while it runs, which opens in a
    window of its own, with the focus. Ctrl+W closes the tab of the second file, and with last-tab-closes-window.patch
    its window as well, after which mutter gives the focus to the window of the first file. Ctrl+W there closes the last
    window, and Text Editor quits. The windows are counted on the session bus, and the session saved after each close
    has to have the windows left.
    """
    name = "last-tab-closes-window"
    base = os.path.join(out, name)
    env = scenario_env(base)
    delay = DEFAULT_DELAY
    first, first_uri = make_file(base, "first.txt")
    second, second_uri = make_file(base, "second.txt")
    path = state_path(env)

    with open(os.path.join(base, "text-editor.log"), "w") as log:
        started_ns = time.time_ns()
        proc = subprocess.Popen([text_editor, first], stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return
        check(wait_for(lambda: saved_after(path, started_ns, [[first_uri]]), delay + SLACK),
              "%s: the session was autosaved with the first file" % name)

        opened_ns = time.time_ns()
        subprocess.run([text_editor, second], stdout=log, stderr=subprocess.STDOUT, env=env, check=True)
        opened = wait_for(lambda: saved_after(path, opened_ns, [[first_uri], [second_uri]]), delay + SLACK)
        check(opened and window_count() == 2, "%s: the second file opened in a window of its own (%d windows, saved %s)" % (
            name, window_count(), saved_windows(path)))
        if opened:
            # The new window is presented once mutter showed the other one, which can last up to a second.
            time.sleep(1)
            closed_ns = time.time_ns()
            press_keys([(XK_CONTROL_L, XK_W)])
            check(wait_for(lambda: window_count() == 1, 10) and proc.poll() is None,
                  "%s: closing the tab of the second file closed its window and Text Editor kept running (%d windows)" % (
                      name, window_count()))
            check(wait_for(lambda: saved_after(path, closed_ns, [[first_uri]]), delay + SLACK),
                  "%s: the session was autosaved with the window of the first file only (saved %s)" % (
                      name, saved_windows(path)))

            time.sleep(1)
            press_keys([(XK_CONTROL_L, XK_W)])
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            check(proc.returncode == 0, "%s: closing the tab of the first file closed the last window, and Text Editor "
                  "exited with status %s" % (name, proc.returncode))
            check(saved_windows(path) == [], "%s: quitting saved the session without the closed window (saved %s)" % (
                name, saved_windows(path)))
        if proc.poll() is None:
            quit_text_editor(proc)


def run_standard_input_scenario(text_editor, out):
    """Checks that text read from standard input, which replaces the empty draft of a window, keeps the window open.

    Text Editor starts with gnome-text-editor -, opens a window with an empty draft, and half a second later reads
    standard input into a page which replaces the draft. It removes the draft before it adds that page, so the window
    has no pages for a moment, after which last-tab-closes-window.patch must not close it.
    """
    name = "standard-input-keeps-window"
    base = os.path.join(out, name)
    env = scenario_env(base)
    delay = DEFAULT_DELAY
    path = state_path(env)
    text = os.path.join(base, "standard-input.txt")
    with open(text, "w") as f:
        f.write("Text from standard input.\n")

    with open(os.path.join(base, "text-editor.log"), "w") as log, open(text) as stdin:
        started_ns = time.time_ns()
        proc = subprocess.Popen([text_editor, "-"], stdin=stdin, stdout=log, stderr=subprocess.STDOUT, env=env)
        if not wait_for_name():
            check(False, "%s: Text Editor registered on the session bus" % name)
            proc.kill()
            proc.wait()
            return
        check(wait_for(lambda: saved_after(path, started_ns, [[None]]), delay + SLACK),
              "%s: the session was autosaved with the draft of standard input in one window (saved %s)" % (
                  name, saved_windows(path)))
        time.sleep(1)
        check(proc.poll() is None and window_count() == 1, "%s: the window stayed open (%d windows)" % (name, window_count()))

        # Quitting would ask what to do with the unsaved draft, which nobody answers here.
        proc.terminate()
        proc.wait()


def read_position(pid, path):
    """The position up to which process pid has read the file at path, or None while it has the file not open."""
    for fd in os.listdir("/proc/%d/fd" % pid):
        try:
            if os.readlink("/proc/%d/fd/%s" % (pid, fd)) == path:
                with open("/proc/%d/fdinfo/%s" % (pid, fd)) as f:
                    return int(f.readline().split()[1])
        except (OSError, ValueError, IndexError):
            pass
    return None


# Each scenario which ends Text Editor while a large file still loads, by its name, how it ends it, as a description
# and as the keys pressed in its window, or None for the quit action.
LOAD_SCENARIOS = [
    ("quit-during-load", "the quit action", None),
    ("close-window-during-load", "Alt+F4, which closes the window", (XK_ALT_L, XK_F4)),
    ("close-tab-during-load", "Ctrl+W, which closes the tab and with it the window", (XK_CONTROL_L, XK_W)),
]


def run_load_scenario(text_editor, out, name, description, chord):
    """Checks that Text Editor ends while a large file still loads, without asking to save changes, and keeps no draft
    for the file.

    GtkSourceView's file loader inserts the text of the file into the buffer, which counts as modified until the load
    ends, so without loading-documents-have-no-changes.patch the quit action and closing the window ask whether to save
    the changes of the file, and Text Editor keeps running until the question is answered, while closing the tab keeps a
    draft for the file in the session, which lists the file among the recent documents with unsaved changes. The quit
    action is sent, or the keys pressed, once the window has the keyboard focus, which its Wayland events show, and
    while Text Editor has read part of the file, but not all of it. Closing the
    only window quits Text Editor, see last-window-leaves-session.patch, which saves the session without the window.
    Text Editor writes a file to its recent files only once it loaded the file, so a recent file shows that the load
    ended before Text Editor ended, and the scenario then checked nothing.
    """
    base = os.path.join(out, name)
    env = scenario_env(base)
    path = os.path.join(base, "large.txt")
    with open(path, "w") as f:
        line = "x" * 99 + "\n"
        f.write(line * (LOAD_MEGABYTES * 10000))
    uri = GLib.filename_to_uri(path, None)

    # A keyboard of mutter's remote desktop API, which mutter adds to its seat with the first key pressed, before the
    # window opens, so that mutter gives the window the keyboard focus when it maps it.
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    desktop = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, "org.gnome.Mutter.RemoteDesktop",
                                     "/org/gnome/Mutter/RemoteDesktop", "org.gnome.Mutter.RemoteDesktop", None)
    session_path = desktop.call_sync("CreateSession", None, Gio.DBusCallFlags.NONE, -1, None).unpack()[0]
    keyboard = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, "org.gnome.Mutter.RemoteDesktop",
                                      session_path, "org.gnome.Mutter.RemoteDesktop.Session", None)
    keyboard.call_sync("Start", None, Gio.DBusCallFlags.NONE, -1, None)
    for pressed in (True, False):
        keyboard.call_sync("NotifyKeyboardKeysym", GLib.Variant("(ub)", (XK_SHIFT_L, pressed)), Gio.DBusCallFlags.NONE,
                           -1, None)

    # Text Editor's Wayland requests and events show when its window receives the keyboard focus, after which keys
    # pressed reach the window.
    log_path = os.path.join(base, "text-editor.log")
    with open(log_path, "w") as log:
        proc = subprocess.Popen([text_editor, path], stdout=log, stderr=subprocess.STDOUT,
                                env=dict(env, WAYLAND_DEBUG="1"))
        focused = wait_for(lambda: re.search(r"wl_keyboard#\d+\.enter\(", open(log_path, errors="replace").read()), 30)
        if not wait_for_name() or not wait_for(lambda: window_count() == 1, 30) or not focused:
            check(False, "%s: Text Editor registered on the session bus with a window which has the keyboard "
                  "focus" % name)
            proc.kill()
            proc.wait()
            keyboard.call_sync("Stop", None, Gio.DBusCallFlags.NONE, -1, None)
            return
        size = os.path.getsize(path)
        positions = []

        def reading():
            positions.append(read_position(proc.pid, path))
            return positions[-1] is not None and 0 < positions[-1] < size

        check(wait_for(reading, 30), "%s: Text Editor was reading the file when it was ended (at %s of %d bytes)" % (
            name, positions[-1] if positions else None, size))
        if chord is None:
            quit_text_editor(proc)
        else:
            for keysym, pressed in [(k, True) for k in chord] + [(k, False) for k in reversed(chord)]:
                keyboard.call_sync("NotifyKeyboardKeysym", GLib.Variant("(ub)", (keysym, pressed)),
                                   Gio.DBusCallFlags.NONE, -1, None)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    keyboard.call_sync("Stop", None, Gio.DBusCallFlags.NONE, -1, None)
    check(proc.returncode == 0, "%s: %s ended Text Editor while the file loaded, with status %s" % (
        name, description, proc.returncode))
    state = state_path(env)
    drafts = load_drafts(state) if os.path.exists(state) else []
    check(uri not in [draft.get("uri") for draft in drafts], "%s: the session kept no draft for the file (%s)" % (
        name, drafts))
    recents = os.path.join(env["XDG_DATA_HOME"], APP_ID, "recently-used.xbel")
    loaded = os.path.exists(recents) and uri in open(recents, errors="replace").read()
    check(not loaded, "%s: the file was still loading when Text Editor ended" % name)


def load_drafts(path):
    """The list of drafts of Text Editor's session state at path, each as a dictionary with its draft-id, and its title
    and uri when it has them."""
    with open(path, "rb") as f:
        data = f.read()
    state = GLib.Variant.new_from_bytes(GLib.VariantType("a{sv}"), GLib.Bytes.new(data), False).unpack()
    return state.get("drafts", [])


def main():
    text_editor, out = sys.argv[1:3]
    for scenario in SCENARIOS:
        run_scenario(text_editor, out, scenario)
    run_slow_draft_scenario(text_editor, out)
    run_cursor_scenario(text_editor, out)
    for name, chords, description, changed in WINDOW_SCENARIOS:
        run_window_scenario(text_editor, out, name, chords, description, changed)
    run_restored_windows_scenario(text_editor, out)
    run_last_tab_scenario(text_editor, out)
    run_standard_input_scenario(text_editor, out)
    for name, description, chord in LOAD_SCENARIOS:
        run_load_scenario(text_editor, out, name, description, chord)
    print("RESULT: %s" % ("OK" if not failures else "%d check(s) failed" % len(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
