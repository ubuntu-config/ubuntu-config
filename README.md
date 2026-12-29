# Ubuntu desktop configuration

Scripts which turn an Ubuntu desktop installation into a
[malleable computer](https://world.hey.com/dhh/the-malleable-computer-7c187a9b): a system whose behavior is
changed to fit its user, not only through its settings. On Linux the whole system is open source, so when a setting is
not enough, the program itself can be changed. With AI assistance, doing so has become practical even for parts
of the system one has never looked into, like the terminal or the window manager.

The configuration here is highly opinionated: it is how I like my computer. But the code is free to reuse. Use
whatever helps and adapt it to your own liking.

It targets Ubuntu 26.04 with GNOME 50 on a Framework Laptop 13 Pro.

## Contents

- [How it works](#how-it-works): scripts which show their changes before applying them, and Ubuntu packages patched,
  tested and rebuilt daily.
- [Preferences](#preferences): the desktop changed to my liking, where others may prefer GNOME's defaults.
  - [Keyboard like on macOS](#keyboard-like-on-macos): Control under the thumb in every application, the terminal
    included.
  - [Application menus in the top bar](#application-menus-in-the-top-bar): the menus of the focused window next to
    the workspace indicator, as on macOS, for GTK, Qt, Electron, Chromium, Firefox and LibreOffice.
  - [Terminal shortcuts and palettes](#terminal-shortcuts-and-palettes): Ctrl+G for the next search match, copying as
    HTML, and selection colours in palettes.
  - [Chromium quits with Ctrl+Q](#chromium-quits-with-ctrlq): a small extension binds the key, and Chromium keeps its
    whole session.
  - [A launch opens a new window](#a-launch-opens-a-new-window): Firefox, Text Editor and the terminal open pages,
    files and shells in a new window on the current workspace.
  - [Text Editor keeps unsaved documents without warnings](#text-editor-keeps-unsaved-documents-without-warnings): no
    entry in the logout dialog and no banner for them.
  - [Text Editor closes a window with its last tab](#text-editor-closes-a-window-with-its-last-tab): Ctrl+W on the
    last tab closes the window, and in the last window quits Text Editor. A closed window does not come back, while
    Ctrl+Q keeps every window.
  - [No screenshots on the lock screen](#no-screenshots-on-the-lock-screen): the button and the keys do nothing while
    the screen is locked.
  - [Power and lid sounds follow the System Sounds switch](#power-and-lid-sounds-follow-the-system-sounds-switch): no
    sound for the power cable, the lid and a low battery.
  - [Battery charge thresholds on Framework laptops](#battery-charge-thresholds-on-framework-laptops): Preserve
    Battery Health keeps the battery between 60% and 75%.
  - [One key for Claude Quick Entry](#one-key-for-claude-quick-entry): a tap of the right Super opens Claude
    Desktop's Quick Entry.
  - [Hardware tweaks](#hardware-tweaks): the touchscreen and the power button light off, keys repeating only after a
    second, and disk writes recorded for every unit.
- [Additions](#additions): tools and features which Ubuntu does not have.
  - [Third-party APT repositories pinned to their packages](#third-party-apt-repositories-pinned-to-their-packages): a
    vendor repository can install and upgrade only the packages in use from it.
  - [Packages without an APT repository kept up to date](#packages-without-an-apt-repository-kept-up-to-date):
    vendors' `.deb` files and programs downloaded daily, verified, and upgraded like any other package.
  - [Daily mail of failures and errors](#daily-mail-of-failures-and-errors): failed units, errors and crash reports
    from the journals of the system and of every user.
  - [Embedded controller console in the journal](#embedded-controller-console-in-the-journal): the console of the
    embedded controller kept in the journal, and its errors and crashes in the daily mail.
  - [Processor throttling](#processor-throttling): a top bar indicator naming the limit which holds the processor
    back, and a warning when the fan stops following the heat.
  - [Cooling, performance and battery tracked over time](#cooling-performance-and-battery-tracked-over-time): a
    measurement at night, to follow dust in the fan, slowdowns from updates and the battery's ageing over the years.
  - [FastFlowLM runs language models on the GPU too](#fastflowlm-runs-language-models-on-the-gpu-too): FastFlowLM's
    GPU models run on the Radeon 890M next to its NPU models.
- [Fixes](#fixes): bugs fixed here, most of them reported or proposed upstream too.
  - [Applications quit cleanly and return as they were](#applications-quit-cleanly-and-return-as-they-were): every
    application runs in its own scope and quits before the session ends, and windows, documents and terminal tabs
    return also after a crash.
    - [Applications start inside their own scope](#applications-start-inside-their-own-scope): every process of an
      application starts in its scope, and none is stopped with the service which launched it.
    - [Applications finish quitting before the session ends](#applications-finish-quitting-before-the-session-ends):
      Firefox, Chromium and applications built on Electron do not crash at logout and shutdown.
    - [Applications which withdraw an inhibition leave none behind](#applications-which-withdraw-an-inhibition-leave-none-behind):
      the logout dialog lists only applications which still hold the logout.
    - [Windows return to their places](#windows-return-to-their-places): Firefox, Chromium, Text Editor, the terminal,
      Signal and Slack return to their workspaces, monitors, positions and sizes.
    - [Switching workspaces stays on the chosen workspace](#switching-workspaces-stays-on-the-chosen-workspace):
      the desktop icons extension does not move to a window which demands attention.
    - [Documents and terminal tabs return also after a crash](#documents-and-terminal-tabs-return-also-after-a-crash):
      Text Editor and the terminal save their state a few seconds after every change.
  - [Strict focus mode works across applications](#strict-focus-mode-works-across-applications): a new window receives
    the focus only when the user opened it, so none interrupts typing, and those which the user opens do receive it.
    - [A launched application receives the focus](#a-launched-application-receives-the-focus): from the dock, the
      overview and menus, also when it is slow to start.
    - [Commands and links in the terminal pass the focus on](#commands-and-links-in-the-terminal-pass-the-focus-on): to
      the program they start or the window they open.
    - [Firefox and Thunderbird ask for the primary password with GNOME's password dialog](#firefox-and-thunderbird-ask-for-the-primary-password-with-gnomes-password-dialog):
      it says what the password is needed for, and no window covers it.
    - [Questions before quitting open in front](#questions-before-quitting-open-in-front): Calculator, Text Editor and
      the terminal ask in one window, which comes to the front.
    - [Keys reach the window focused right after the login](#keys-reach-the-window-focused-right-after-the-login):
      Looking Glass, which Just Perfection creates hidden at every login, leaves the keyboard with the focused window.
  - [Firefox runs with its whole sandbox](#firefox-runs-with-its-whole-sandbox): WebAssembly sandboxed libraries,
    Ubuntu's AppArmor profile, and user namespaces for its content processes.
  - [Container tabs open in the window of their page](#container-tabs-open-in-the-window-of-their-page): Firefox
    Multi-Account Containers reopens a page in its container in the same window, also at Firefox's start.
  - [Windows keep their size when the screen locks](#windows-keep-their-size-when-the-screen-locks): snapped and
    maximized windows keep the space the dock leaves them.
  - [Desktop icons work with the keyboard on two monitors](#desktop-icons-work-with-the-keyboard-on-two-monitors):
    the keyboard follows the icon it selects, and the switcher numbers the desktops.
  - [Claude Desktop and Slack show their tray icon after every login](#claude-desktop-and-slack-show-their-tray-icon-after-every-login):
    they start at login only once the top bar can show their icons.
  - [Terminal fixes](#terminal-fixes): the visual bell without animations, the terminal in the logout dialog, and the
    directory of new tabs.
  - [Text Editor reads standard input without errors](#text-editor-reads-standard-input-without-errors): no GLib
    criticals when it loads text from a stream.
  - [Magnet links open in a running Transmission](#magnet-links-open-in-a-running-transmission): AppArmor rules for
    passing the link to the running Transmission.
  - [The document portal's filesystem is mounted and unmounted](#the-document-portals-filesystem-is-mounted-and-unmounted):
    AppArmor rules which fusermount3 needs with libfuse 3.17.
  - [File indexing does not crash on vanished downloads](#file-indexing-does-not-crash-on-vanished-downloads):
    localsearch's extractor handles a file deleted before it could read it.
  - [A command's crash is not reported as a crash of timeout](#a-commands-crash-is-not-reported-as-a-crash-of-timeout):
    timeout turns off its own core dumps before it passes on the signal which killed the command.
  - [Software rendering does not write into freed memory](#software-rendering-does-not-write-into-freed-memory):
    llvmpipe's threads finish with a fence before it is freed, so GNOME Shell without a GPU does not crash at random.
  - [The ROCm runtime does not print debug messages](#the-rocm-runtime-does-not-print-debug-messages): it is built
    without its debugging code.
  - [The screen turns on when the lid opens](#the-screen-turns-on-when-the-lid-opens): also when the lid was closed while
    Firefox played audio.
  - [Programs which start right before a logout do not abort](#programs-which-start-right-before-a-logout-do-not-abort):
    the accessibility bridge of GTK 3 programs does not send on its closed connection when the session ends while they
    start.
  - [The SSH agent does not crash while a passphrase prompt waits](#the-ssh-agent-does-not-crash-while-a-passphrase-prompt-waits):
    a second request for a locked key which waits for a minute fails without ending the agent.
  - [Only the working internal microphone is offered](#only-the-working-internal-microphone-is-offered): the audio
    coprocessor's microphone input, which has no microphones wired to it, is left out.
  - [snapd's desktop helper starts with the desktop](#snapds-desktop-helper-starts-with-the-desktop): it starts and
    stops with the graphical session.
  - [Media players stay connected to Bluetooth devices after a logout](#media-players-stay-connected-to-bluetooth-devices-after-a-logout):
    mpris-proxy starts again together with the user's D-Bus.
  - [The accessibility bus does not fail when a session ends](#the-accessibility-bus-does-not-fail-when-a-session-ends):
    systemd sends SIGTERM to the bus launcher alone.
  - [The GTK portal backend does not fail when a session ends](#the-gtk-portal-backend-does-not-fail-when-a-session-ends):
    systemd starts it only while the graphical session runs.
  - [GDM does not fail at shutdown](#gdm-does-not-fail-at-shutdown): GDM is stopped before accounts-daemon.
  - [The encrypted disk is not closed while in use at shutdown](#the-encrypted-disk-is-not-closed-while-in-use-at-shutdown):
    the root filesystem's encrypted device is closed in the final phase of the shutdown.
  - [The embedded controller runs patched firmware](#the-embedded-controller-runs-patched-firmware): Framework's EC
    firmware with fixes to charging, the fan and the AC state, and the fan's duty cycle and the battery's temperature
    for Linux.
- [Requirements](#requirements): the Ubuntu release, the hardware and the packages the scripts assume.
- [Applying everything](#applying-everything): the order in which to run the scripts.
- [GitHub mirror](#github-mirror): a read-only mirror, for forking the project on GitHub.
- [License](#license): Apache 2.0.

## How it works

Most of the configuration is done by scripts which write settings (mostly through gsettings and dconf, and a few
system files through sudo). Every script by default only shows what it would change, and changes things only
when run with `--apply`. They are idempotent, so they can be rerun at any time to bring the system back to the
configuration or to see how it has drifted from it.

Where a setting is not enough, Ubuntu's own packages are patched. `patches/<source-package>/` contains patches which are
applied on top of Ubuntu's source package, or for Firefox the Mozilla Team PPA's, together with tests for the patched
behavior which run during the build where the package has a test suite to add them to. The PPA publishes the source to
rebuild Firefox with, unlike Mozilla's own repository (requested in [Mozilla bug
2087959](https://bugzilla.mozilla.org/show_bug.cgi?id=2087959)).

GitLab CI builds the patched packages, runs the tests in `tests/<source-package>/` against them, and publishes them in
an APT repository at `https://ubuntu-config.gitlab.io/ubuntu-config` (`.gitlab-ci.yml`, `ci/apt-repository.py`).
`rebuild-patched-packages.sh` fetches the source of each package and applies its patches for the build, which runs as an
unprivileged user and builds the source package too. On the default branch, after every build and test passed, the
builds which differ from the published ones, because Ubuntu published a new version or the patches changed, are added to
the repository, with their source packages and debug symbols. Every published version stays in the repository. A daily
pipeline schedule runs the whole pipeline, which publishes the builds of what Ubuntu published since. The package files
are kept in the generic package registry of the GitLab project, and the index is signed and published with GitLab Pages,
which redirects requests for package files to the registry. Processes which crash in a CI job leave their core files in
the artifacts of the job, with a backtrace of each (`tests/backtrace-cores.sh`).

The repository is pinned above the Ubuntu archive (`lockdown-apt-sources.sh`, `sources.list.d/ubuntu-config.sources`),
so the next ordinary `apt upgrade` installs the patched build. unattended-upgrades installs it only when it would
install the original version by itself, one from Ubuntu's release or security pockets or from the PPAs of Firefox and
Chromium. `unattended-upgrades-holds.py` holds the other packages of the repository, such as rebuilds of Ubuntu's other
updates, and the vendor packages, by writing a `Package-Blacklist` before unattended-upgrades runs
(`install-unattended-upgrades-holds.sh`). It holds every package of the local repository in `/usr/local/lib/debs` too,
which serves `.deb` files placed there by hand. A second schedule fails while a Firefox add-on patched here has a new
release (see [Container tabs open in the window of their
page](#container-tabs-open-in-the-window-of-their-page)), so GitLab mails it.

A fork publishes an APT repository of its own, which starts empty, so its first builds are numbered `+patched1`. The
CI reads the project, its registry and its Pages address from GitLab's predefined variables. The fork needs a public
project with Pages visible to everyone, a signing key of its own, whose secret key it stores, encoded with `base64 -w0`,
in the masked and protected variable `APT_SIGNING_KEY`, limited to the environment `apt-repository`, and its public key
and its Pages address in `sources.list.d/ubuntu-config.sources`, which is the only file naming them. The pages job,
which publishes the repository, refuses to sign with any other key than the one that file embeds, and serves the public
key as `key.asc` in the site.

Tests which require a whole desktop, such as windows returning to their workspaces after logging out and in, or the
logout dialog, run in a GNOME session in a container (`tests/session/`): the real gnome-session and GNOME Shell,
headless, with the patched packages, the settings of `configure-gnome-desktop.sh` and this repository's session units,
driven through a test extension. GitLab CI runs these tests too.

Packages whose vendors publish a `.deb` or a program but no APT repository are published in the same APT repository:
`fetch-vendor-debs.py` finds the newest version of each in every pipeline of the default branch, the daily schedule
among them, and verifies it, and the next `apt upgrade` upgrades it where it is installed (see
[Packages without an APT repository kept up to date](#packages-without-an-apt-repository-kept-up-to-date)).

GNOME Shell extensions are installed from extensions.gnome.org and configured by `configure-gnome-desktop.sh`, with
their settings in `gnome-extensions/`. Custom extensions are installed from the repository.

## Preferences

These sections change the desktop's behavior to my liking. Others may well prefer GNOME's defaults.

### Keyboard like on macOS

The key next to the space bar, pressed with the thumb, acts as Control, where macOS has Command. Copy, paste, and
other common shortcuts are all pressed with the thumb, in every application. The Ctrl key in the corner, pressed
with the pinky, acts as Super. The right side of the space bar mirrors the left: Control, then Super.

This makes the terminal behave like every other application. The pinky key sends control characters (Ctrl+C
interrupts, Ctrl+R searches history), while the thumb key copies and pastes with the same shortcuts as everywhere
else, without the usual Ctrl+Shift+C and Ctrl+Shift+V.

Requirements:

- The keys rotated with XKB options, and GNOME's shortcuts moved to match (`configure-gnome-keys.sh`).
- Super treated as Control inside the terminal, so that the pinky key sends control characters there
  (`patches/vte2.91/`).
- The terminal's own shortcuts on the thumb key, like in other applications (`configure-ptyxis.sh`).
- The console keeping Control under the Ctrl keycaps, with the US layout only (`configure-gnome-keys.sh`).

![The bottom row of the keyboard: the keycaps as they come, the keycaps rearranged as on a Mac, and what each key
sends in GNOME](docs/keyboard-bottom-row.svg)

Note: Framework supports swapping left Ctrl with Fn in BIOS so if you really want complete macOS layout
with Fn key in the left bottom corner position, you can switch additionally those two keys there.

### Application menus in the top bar

The top bar shows the menus of the focused window right of the workspace indicator, as macOS does, and the windows do
not show their own menu bars. The bold name of the window's application comes first.

![The top of the screen with Firefox focused: the workspace indicator, the name Firefox in bold and Firefox's menus
from File to Help on the left of the top bar, and the status icons and the clock on the right](docs/top-bar-menus.png)

The menu of the application's name has the items Ubuntu Dock shows for the application, such as New Window and the
actions of its desktop file, then Minimize, Maximize or Restore and Close for the window, then Quit, or Quit with the
number of windows when the application has several, counted on every workspace, as Quit quits them all. An
application without menus has only this one. While the desktop has the focus, the top bar shows no menus. Quit runs
the quit action of an application which exports one, as GTK applications
do, and in most GTK applications this is the action of Ctrl+Q. Ptyxis, Firefox and Thunderbird export one with
`patches/ptyxis/`, `patches/firefox/` and `patches/thunderbird/`, and quit with every window kept for their next start.
Quit closes the windows of any other application one by one: Chromium then restores only
the window closed last, Electron applications keep running in the tray, and LibreOffice asks whether to save its
documents. The Quit of the dash and of the app grid does the same, and so does the Quit of Ubuntu Dock when the dock
shows all windows of the application (`patches/gnome-shell-ubuntu-extensions/`). With isolate-workspaces, while the
application has windows on other workspaces, the dock's Quit closes only the windows on the active workspace, one by
one. A tap of the Alt key (which after the key rotation of [Keyboard like on macOS](#keyboard-like-on-macos) is only the
left physical Win key) or F10 opens the menu of the title under the pointer, or else of the application's name, and Alt
with the underlined letter of a menu opens that menu. In an open menu the letters are underlined while Alt is held, and
once the keyboard opened the menu or was used in it, and pressing the letter of an item acts on that item, while a
letter which no item has opens the menu with that letter, so after a tap of Alt the letter of a menu alone opens it. A
tap of Alt in a menu opened with the mouse underlines the letters and leaves the menu open. Space and Return act on the
item with the keyboard focus, and in a menu opened with the mouse, before an item has the focus, they close the menu, as
they do on its title, which stays selected: Space or Return opens its menu again, Down opens it with the keyboard focus
on its first item, Left and Right select the next title, and Escape, a click or another key returns the keyboard to the
window, which receives that other key. Escape closes one level at a time: an open submenu, then the menu, whose title
stays selected when the keyboard opened the menu or moved the focus in it, and then the selection. A menu which only the
pointer used, or which Left or Right opened without going into it, closes at once. Some Electron applications export
their menus without underlined letters, so there Alt with a letter stays with the application. The window stays active
while one of these menus is open, and the keys of the menu go to the menu, while a shortcut of the window, a key with
Ctrl or Super, Insert or Delete with Shift, or a function key, closes the menu and acts in the window. The Top Bar entry
of Ctrl+Esc gives the keyboard to the top bar and leaves the window focused, so its menus stay shown, and the arrow keys
move along the whole top bar. There the titles underline their letters, and a letter opens its menu, which Escape closes
back to its title. The arrow keys from an open menu onto the Activities button close the menu and continue there.
Escape, an item chosen in a menu, or a shortcut of the window gives the keyboard back to the window, and so does a click
outside the top bar, which reaches nothing else, as a click outside an open menu only closes the menu. The Dash entry of
Ctrl+Esc, which Ubuntu Dock adds, still leaves no window focused. While the middle of the top bar is empty, as it is
with the clock moved to the right by Just Perfection, the menus have the whole width of the top bar up to the status
icons, which keep their full width, and follow indicators which extensions add or remove. Otherwise they end before the
middle. Menus which do not fit are submenus of a » button after the last menu which fits. A submenu opens inside its
menu, also a submenu inside another submenu, such as a folder of Thunderbird's folder menus. A long item, such as a page
with a long title in Firefox's History and Bookmarks menus, ends with an ellipsis where Firefox ends its own menu items,
so that its menu fits on the monitor.

An application can change the items of a menu when the menu opens, as Firefox and Thunderbird do. So that such a menu
does not first show its old items, a menu or submenu appears 30 milliseconds after it opened, with the items it has by
then. Keys act on it from the start, and changes which come later are shown when they come.

GTK 3 and GTK 4 applications, Qt applications, Chromium, Firefox, Thunderbird, LibreOffice and Electron applications
such as Signal, Slack, Claude Desktop and Visual Studio Code show their menus there. GTK applications show their menu
bars in their windows again as soon as the extension is disabled. Electron applications keep theirs hidden ([Electron
issue 56066](https://github.com/electron/electron/issues/56066)), so they have no menu until they start again, or until
the extension is enabled again, which brings their menus back to the top bar. A check box in a menu of an Electron
application keeps showing its old state in the top bar after it changes, until the menu one level above it changes or
the application sets its whole menu again ([Electron issue 56070](https://github.com/electron/electron/issues/56070)).
Visual Studio Code sets its whole menu again whenever one of its menus opens, so its check boxes show their state.

Requirements:

- The Global Menu extension (`gnome-extensions/global-menu@mitar.tnode.com`), installed and enabled by
  `configure-gnome-desktop.sh`.
- Mutter keeping the keyboard focus of the focused window while a menu of the extension is open, without which
  Chromium and Electron make their window inactive and ignore the item chosen, handing a shortcut pressed in such a
  menu to the window, offering KDE's protocol through which Chromium, Firefox and Qt name their menus on Wayland,
  telling GTK that the top bar shows its menu bars, and reporting the presses of Alt, which still reach the window, so
  that the extension sees Alt held and tapped (`patches/mutter/`).
- A registrar of menus which runs before the applications started at login, because Electron exports its menu only
  when a registrar runs at the moment it sets its menu, and GNOME Shell enables extensions only after those
  applications started (`global-menu-registrar.py`, `systemd/user/global-menu-registrar.service`, installed by
  `configure-gnome-desktop.sh`).
- Firefox exporting its menu, which it does only with two preferences, set as defaults by an enterprise policy
  (`firefox/policies.json`, installed by `configure-gnome-desktop.sh`), and with the `libdbusmenu-gtk3-4` package, and
  exporting the underlined letters of its menus and the icons of its menu items, such as the icons of the pages in
  its History menu, drawn for the dark menus of the top bar, which a third preference of the policy sets
  (`patches/firefox/`).
- Thunderbird exporting its menu, which it does only with the same two preferences as Firefox, set as defaults by an
  enterprise policy (`thunderbird/policies.json`, installed by `configure-gnome-desktop.sh`), and, rebuilt with
  `patches/thunderbird/`, keeping its own menu bar hidden while the top bar shows its menus, also when Alt is tapped,
  and exporting the underlined letters of its menus and the icons of its menu items, such as the icons of the folders
  in its folder menus, drawn for the dark menus of the top bar, which a third preference of the policy sets.
- Visual Studio Code with its native title bar, without which it draws its menus itself and exports none
  (`window.titleBarStyle` set to `native` by `configure-gnome-desktop.sh`, and left out of Settings Sync).

### Terminal shortcuts and palettes

Ptyxis, Ubuntu's terminal, is patched and configured (`patches/ptyxis/`, `configure-ptyxis.sh`):

- Ctrl+G moves to the next search match, and Ctrl+Shift+G to the previous one.
- A keyboard shortcut for copying as HTML.
- Ctrl+Q quits with every window kept for the next start, after asking once while programs run in any tab. The quit
  action is also what Quit in the dash, the dock and the top bar runs.
- Palettes can set the selection highlight colours.
- A program started from a command line receives the focus (see [Commands and links in the terminal pass the focus
  on](#commands-and-links-in-the-terminal-pass-the-focus-on)).

Its windows return with their tabs and the last screen of each, also after a crash (see
[Documents and terminal tabs return also after a crash](#documents-and-terminal-tabs-return-also-after-a-crash)), and
a launch opens a new window (see [A launch opens a new window](#a-launch-opens-a-new-window)).

### Chromium quits with Ctrl+Q

Chromium binds no key to Exit on Linux. A small extension binds Ctrl+Q, which the thumb key sends where macOS has
Command+Q (`chromium-extensions/quit-shortcut/`), and starts a native messaging host
(`chromium-native-messaging-hosts/`), a script which ends Chromium with SIGTERM (`chromium-quit.sh`). Chromium handles
that like the end of the desktop session and keeps its whole session, so all its windows return at the next start.
`configure-gnome-desktop.sh` installs all three, and the shortcut can be changed in `chrome://extensions/shortcuts`.

### A launch opens a new window

Firefox, Text Editor and the terminal return the windows of their previous session to their places when they start
(see [Windows return to their places](#windows-return-to-their-places)). A launch then behaves as it does while the
application runs: the restored windows stay where they are, without being activated, and the page, the files or the
shell of the launch appear in a new window on the current workspace, which has the focus.

For Firefox, that is the start page for a launch from the dock, and the link for a link opened from another application,
like a terminal. `configure-gnome-desktop.sh` installs Firefox's enterprise policies (`firefox/policies.json`), which
make restoring the previous session at start (`browser.startup.page` set to 3) and opening links from other applications
in new windows (`browser.link.open_newwindow.override.external` set to 2) the defaults, which a profile can still
change. Firefox itself restores the first window of the previous session into the window it opens for the launch, so a
link would become a tab of that window, on its workspace (`patches/firefox/session-restore-launch-window.patch`). A
start after a crash opens the new window as well, while a restart by Firefox itself, such as after an update, restores
the windows as they were, without a new one. A link to a site which Firefox Multi-Account Containers assigns to a
container opens in a tab of that container in the same new window (see [Container tabs open in the window of their
page](#container-tabs-open-in-the-window-of-their-page)).

For Text Editor, started from the dock or for a file opened from the terminal or the file manager, the new window
holds an empty document or the files. A file opened while Text Editor runs opens in a new window as well, unless it is
open already, when its window is shown (`patches/gnome-text-editor/launch-opens-new-window.patch`).

For the terminal, started from the dock or with a directory from the file manager, the new window holds a new shell
(`patches/ptyxis/launch-opens-new-window.patch`).

A click on an application's icon in the dock focuses the window of the application used last on the current workspace,
and opens a new one when it has none there (`click-action` of Ubuntu Dock set to `skip`, with `isolate-workspaces`). A
window on another workspace which demands attention does not change that (`workspace-agnostic-urgent-windows` turned
off), and a click on the notification of that window goes to it. Ctrl+Tab switches only between the windows of the
current workspace too. Mutter also gave it the windows on other workspaces which demand attention, and is patched with a
setting which leaves them out, `workspace-agnostic-urgent-windows` of `org.gnome.mutter` ([mutter issue
5202](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5202), `patches/mutter/`). The application's icon in the search
results and in the app grid of the overview always opens a new window (`patches/gnome-shell-ubuntu-extensions/`), and so
does a click on the icon in the dock with the middle button, or with Shift or Ctrl held. Scrolling on the icon switches
between the windows of the application on the workspace. An application which GNOME knows to have only one window, such
as Settings, shows that window.

### Text Editor keeps unsaved documents without warnings

Text Editor keeps unsaved documents and returns them at its next start, also after logging out, but it still asked
GNOME to hold the logout while a window had one, so GNOME Shell's logout dialog listed it as having unsaved work.
When the session ends, GTK quits Text Editor without the save it runs when it quits otherwise, so without that dialog
the next start would miss the text typed in the few seconds before logging out. Text Editor is patched to hold no
logout while it restores its session, and to save its session when GTK quits it
(`patches/gnome-text-editor/restored-documents-hold-no-logout.patch`). With restore-session off, it still holds the
logout for unsaved documents.

Text Editor also shows no banner above restored documents, since keeping a document unsaved is a normal way to use
it, and a banner would mark every such window as needing attention. The window title still shows whether a document is
unsaved or modified (`patches/gnome-text-editor/hide-restored-banners.patch`).

### Text Editor closes a window with its last tab

Closing the last tab of a Text Editor window, with Ctrl+W, closes the window as well, and so does moving its last tab
to a new window with Ctrl+Shift+N. In the last window, Text Editor quits, and since the document was closed, the next
start restores no window for it and opens a new window with an empty document
(`patches/gnome-text-editor/last-tab-closes-window.patch`).

A window you close does not come back at the next start, the last one neither, so after you close every Text Editor
window one after the other, the next start opens just a new window with an empty document. Unpatched, Text Editor
brings back the window closed last. Quitting with Ctrl+Q brings every window back, and so do logging out, SIGTERM and
a crash (`patches/gnome-text-editor/last-window-leaves-session.patch`). Before a window with unsaved changes closes,
Text Editor still asks whether to save or discard them.

### No screenshots on the lock screen

GNOME Shell offers screenshots on the lock screen, from a button in quick settings and with Print and Shift+Print, so
anyone at the locked machine could save screenshots into the Pictures folder and replace the clipboard's contents.
GNOME Shell is patched so that the button is hidden and both keys do nothing while the screen is locked
(`patches/gnome-shell/`).

### Power and lid sounds follow the System Sounds switch

System Sounds are switched off in Settings (`configure-gnome-desktop.sh`), and gnome-settings-daemon is patched so
that the switch also silences the sounds of its power plugin, which plays them whatever the switch says otherwise:
those for the power cable going in and out, for the lid opening and closing, and for a low battery
(`patches/gnome-settings-daemon/`). Docking and undocking an external monitor which delivers power over USB-C counts
as the cable going in and out. The low battery notification still appears, without its sound, and the warnings of a
critically low battery still sound.

### Battery charge thresholds on Framework laptops

GNOME's Preserve Battery Health keeps the battery between 60% and 75% while the laptop is docked most of the time,
and a quick settings toggle switches it off before traveling. Without it, the battery charges to 100% from below 95%,
and a charge from 95% up stays as it is, also once the battery is full, instead of being topped up whenever it drops
by a percent.

Requirements:

- The kernel's charge control enabled, which it keeps disabled on Framework laptops by default
  (`modprobe.d/cros-charge-control.conf`).
- The thresholds for UPower, which applies them for Preserve Battery Health (`udev/90-battery-charge-limit.rules`).
- The Preserve Battery Health extension for the quick settings toggle (`configure-gnome-desktop.sh`).
- The estimated time until the battery is empty or full, shown under the battery percentage in quick settings
  (`gnome-extensions/quick-settings-battery-time@mitar.tnode.com/`).
- The patched EC firmware, with which Linux's thresholds hold with the firmware's own charge limit at 100%, the
  charge stays in their range, and without them a charge from 95% up is kept (see [The embedded controller runs
  patched firmware](#the-embedded-controller-runs-patched-firmware)), and Battery Extender disabled in the BIOS, which
  would otherwise replace the thresholds with its own range after some days on AC.

### One key for Claude Quick Entry

Tapping the right Super on its own opens Claude Desktop's Quick Entry, and tapping the left Super on its own opens
the overview. Held together with other keys, both stay an ordinary Super, so Ctrl+Super+L, both right of the
space bar, locks the screen. Quick Entry opens in the middle of the monitor, although new windows otherwise open in
the first free spot.

Requirements:

- Keys tapped on their own, next to GNOME's overview and locate-pointer keys, which send configured key combinations
  (`patches/mutter/`). The right Super sends XF86Launch9, which no physical key sends (`configure-gnome-keys.sh`).
- Claude Desktop's Quick Entry shortcut set to that key, in the application.
- Windows of a fixed size, as Quick Entry, opened in the middle of the monitor as dialogs are, while
  `center-new-windows` is off for other windows (`patches/mutter/`). On Wayland, Claude Desktop cannot position
  Quick Entry itself.

Framework's BIOS can turn the key right of the right Alt into a Copilot key, but do not switch it and leave it as
Right Ctrl, the default. This configuration supersedes a Copilot key: the key stays a full Super, and a tap of it
opens Claude's Quick Entry. As a Copilot key, it would send a fixed key combination instead and could not act as
Super.

### Hardware tweaks

The touchscreen is disabled, the power button light is off, and a held key starts repeating only after a second, in the
console as well as in GNOME (`udev/`, `systemd/`). A program in the session may lock as much memory as it needs, as
FastFlowLM does to run a model on the NPU (`systemd/user@.service.d/`). A user may hold 1024 inotify instances, with
which programs watch files, instead of 128, which the session tests used up when several of them ran side by side with
the desktop (`sysctl.d/`). systemd records how much every unit reads from and writes to the disk, system services and
the units of the session alike, so that the writes to the SSD can be traced to the units which cause them
(`systemd/system.conf.d/`, `systemd/user.conf.d/`, `systemd/user@.service.d/`). Its totals count every write three
times, once for each layer it passes: the LVM volume, the LUKS device and the NVMe drive. `/tmp`, where packages are
built, may hold 4 million files instead of systemd's 1 million, as the unpacked source of Firefox alone is nearly
600,000 files (`systemd/tmp.mount.d/`). The daily cron jobs start at 05:00, after the daily measurement of cooling and
performance at 04:00 and before the laptop is in use, instead of from 07:30 (`systemd/anacron.timer.d/`).

## Additions

Tools and features which Ubuntu does not have.

### Third-party APT repositories pinned to their packages

Every third-party repository is configured from this repository (`sources.list.d/`), each with its signing key
embedded in its source, so that APT trusts the key for that repository only. Keys which vendors had put where APT
trusts them for every repository, as Slack's daily cron job does, are removed and kept from coming back. VS Code's
package replaces its source with Microsoft's own on every upgrade unless its debconf answer says not to manage the
repository, which the script sets. ProtonVPN's repository is the exception: Proton's own package configures it, and
the script installs that package when missing.

Third-party repositories are pinned by hostname, with an allowlist of the packages actually in use and a default
deny for everything else from them, so a vendor repository cannot replace an Ubuntu package by publishing a higher
version under the same name (`lockdown-apt-sources.sh`). Unattended upgrades are likewise tied to Ubuntu's own
hosts, so a vendor repository cannot have its packages installed unattended by claiming to be Ubuntu's security
pocket. The only third-party repositories unattended-upgrades installs from are the PPAs of Firefox and Chromium,
since most releases of both browsers are security fixes, each matched by the origin Launchpad names after it.

A vendor's new signing key does not arrive with its packages: `apt update` fails for that repository until the key
in its file in `sources.list.d/` is replaced and the script is applied again.

### Packages without an APT repository kept up to date

For packages whose vendors publish a `.deb` or a program but no APT repository, the CI of this repository finds the
newest version of each and adds it to the APT repository of the patched packages (`fetch-vendor-debs.py`, the vendor
job of `.gitlab-ci.yml`), from which the next `apt upgrade` upgrades the installed ones, while unattended-upgrades is
kept from them. One which is not installed is ready for `apt install`. A package packed here is hosted in the
repository, while the others are only indexed there, with a path the repository redirects to the vendor's own download,
so that this repository does not host Zoom's `.deb`, for example. The script configures the packages to fetch, each from
one of three kinds of sources: a fixed URL which redirects to the
newest `.deb`, signed by the vendor and verified against the vendor's key kept in `vendor-debs/`, a GitHub release asset
which is a `.deb`, verified against the SHA256 GitHub publishes for it, or a GitHub release asset which is an
executable, verified the same way and packed into a `.deb` with the dependencies `dpkg-shlibdeps` finds for it. A
version which is not higher than the published one is never published, since the repository's pin would make APT
downgrade to it, and a download has to carry the package name it is fetched as, so that a vendor cannot replace another
package through it. When a vendor changes its signing key, the vendor job fails, naming the new key, until the key in
`vendor-debs/` is replaced.

Framework's `framework_tool` is fetched this way, as the executable of each of Framework's
[releases](https://github.com/FrameworkComputer/framework-system/releases), packed into the package `framework-tool`,
which replaces Ubuntu's. Ubuntu 26.04 has its version 0.6.2, which flashes the EC firmware of this laptop with an
outdated layout of its flash and leaves out the end of the RW image, which Framework fixed in 0.6.6. The packed package
has no manual page and no shell completions, which Framework's releases do not include.

### Daily mail of failures and errors

Once a day, a mail lists the units which failed and the errors logged since the previous mail, and no mail is sent
when there were none (`journal-digest.py`, `install-journal-digest.sh`, `cron.daily/`). It reads the systemd
journal of the system and of every user. A failed unit is listed with the last lines its failed run logged, which
usually say why, and errors are grouped by what logged them and their text with the numbers in it left out, so that
one which repeats is listed once with how often and when. New crash reports in `/var/crash` are listed too, since
apport writes them without logging the crash as an error. So are the kernel's own crash logs, with their last lines:
the kernel saves them in EFI variables (pstore) when it panics, and `systemd-pstore` archives them at the next boot.
Crashes of the [embedded controller](#embedded-controller-console-in-the-journal) are listed with their whole record.
Known noise can be left out with patterns in `journal-digest.ignore`. `journal-digest --since -7d` can be used to
gather a week's load of messages to determine patterns from. With `--ignore journal-digest.ignore`, patterns are tried
out from the repository before they are installed.

### Embedded controller console in the journal

A service logs the console of the embedded controller (EC) to the journal, where its output stays after the EC's own
buffer of 24 KB has moved on, which happens within minutes during a boot and within hours while the laptop idles
(`ec-log.py`, `install-ec-log.sh`, `systemd/ec-log.service`). Every 10 seconds it reads the new output and logs each
line under the identifier `ec-console`, as the EC printed it, with the EC's own time in seconds since it started. Lines
which look like errors are logged at priority err, so the [daily mail](#daily-mail-of-failures-and-errors) reports
them, and the routine ones are left out by patterns in `journal-digest.ignore`. The service reads the console once more
when it stops at shutdown, and at boot it logs what the EC printed while the laptop was off.

When it starts, the service reads the EC's record of its last crash (a panic), which the EC keeps until it loses power,
and which it marks as read at the first read. A record which was not read before is logged under `ec-panic`, with its
decoding by `framework_tool --panicinfo`, and the daily mail shows it in full. A crash of the EC cuts the power of the
laptop, so the record is found at the next boot.

The kernel's `cros_ec_debugfs` module reads the same console every 10 seconds, into a buffer of 16 KB which drops the
newest output at boot when more is waiting, and it marks the panic record as read when it loads, so
`install-ec-log.sh` blacklists it. The EC keeps a single position up to which its console was read, so the service
misses lines when `framework_tool --console` reads the console too. `journalctl -t ec-console -f` follows the console
instead.

### Processor throttling

An indicator appears in the top bar while the processor is being held below the speed it would otherwise run at, and
names the limit which holds it there. Its menu breaks that down into the share of the last interval each limit
accounted for, alongside the frequencies of the cores, the GPU, the NPU and the memory, the usage of the cores, the
GPU and the NPU, the fan speed, the temperatures and the power. While the menu is open the indicator stays in the top
bar also when nothing holds the processor back any more, and then shows NONE; it hides once the menu closes. It is
always the first of the indicators on the right of the top bar, so the icons of applications, which the AppIndicators
extension shows there, follow it whichever started first.

<img src="docs/processor-throttling.png" width="527" alt="The indicator, first on the right of the top bar, names the sustained power limit (SPL) while the cores are busy. Its open menu lists the share of each limit, the usage and the frequencies, the fan's speed and target, and the temperatures and the power.">

The interfaces the usual tools read for this are Intel's and AMD publishes no equivalent, so the indicator
reads the APU's own metrics table at `/sys/class/drm/card*/device/gpu_metrics` instead. That table counts the
time spent limited by each reason: the sustained power limit, the fast and slow package power limits, a
temperature limit for the cores, for the graphics and for the SoC, and the platform's PROCHOT. It needs an APU
publishing the table in the `gpu_metrics_v3_0` layout, which Strix Point in the Ryzen AI 300 series does.

The table also holds the power, the busy percentages and the clocks the menu shows. The firmware reads the laptop's
power from the platform's PSYS sensor: the power the laptop's components draw from the AC adapter or the battery,
without the power which charges the battery. On battery it was measured within about 2 W of the discharge rate the
battery reports at up to 25 W, and about 15% under it at 55 W to 65 W. The table holds it in a 16 bit field of
milliwatts, which wraps at 65.5 W, and the indicator adds the wrapped part back, as the laptop's power is never below
the APU's. The SoC row is the APU's power which neither the cores, the GPU nor the NPU draw, such as the power of the
data fabric and of the memory controller and its PHY. The memory modules draw their power outside the APU, so the other
row includes it, as the laptop's power which the APU does not draw, together with the power of the display and the SSD.
A battery row shows the power which flows out of the battery, from the voltage and the current the kernel reports for
it: positive while the battery powers the laptop, and negative while it charges, as the power which charges it is not
part of the laptop's. With an EC which reports the battery's temperature, which Framework's EC releases for this laptop
do not, the row shows that temperature too. The GPU's and the DRAM's frequencies are given as a share of the top of the
clock levels amdgpu lists in `pp_dpm_sclk` and `pp_dpm_mclk`, and the NPU's as a share of 1800 MHz, the top of the NPU's
clock table in the kernel's `amdxdna` driver. The usage of each group of cores comes from `/proc/stat`, for the logical
CPUs whose maximum frequency in cpufreq is the group's. The usage of the DRAM is the bandwidth of its reads and writes,
as a share of the memory's bandwidth: the transfer rate the memory modules report in SMBIOS times the width of the GPU's
memory bus, both as amdkfd publishes them in its topology under `/sys/class/kfd/kfd/topology`. On this laptop that is
5600 MT/s over 128 bits, 89.6 GB/s. The table holds the bandwidth in 16 bit fields of MB/s, which wrap at 65.5 GB/s, and
the reads go above that, to about 83 GB/s from the GPU. Nothing in the table tells a wrapped reading from a low one, and
every wrap adds 65.5 GB/s to the sum of the reads and the writes, whichever of them wrapped. So while a reading plus
65.5 GB/s still fits under the memory's bandwidth, which on this laptop it does below 24.1 GB/s, the DRAM row shows
every bandwidth the reading can stand for, like `1.4/66.9 GB/s, 2/75%`, and leaves it to the reader to tell from what
runs which one it is. Above that it shows the one bandwidth. Memory with a bandwidth of 131 GB/s or more can wrap twice,
and the row then shows three or more.

The menu shows the temperatures of the memory modules, the SSD and the wireless card from their hwmon devices. It reads
them, the EC's reading of the APU's temperature and the battery only while it is open, as a read of the SSD's or the
wireless card's sensor sends the device a command, which wakes it from a power saving state. The laptop's temperature is
the skin temperature from the table, which AMD's firmware interface describes as the highest skin temperature the APU
and the sensors on the chassis report. A temperature turns red when it reaches the critical limit its hwmon device
reports: 85 C for the memory modules, 93.85 C for the SSD, and 114.85 C for the APU's temperature which the EC reads,
the threshold at which the EC throttles the APU. The table carries no limits for the temperatures of the laptop, the
CPU, the GPU and the SoC, and the wireless card and the EC for the battery report none, so these never turn red.

The menu also shows the fan's speed and the target speed the embedded controller (EC) is bringing it to, both as the
EC reports them through `cros_ec`'s hwmon device. The target is 0 while the fan is off. While
`framework_tool --fansetduty` holds the fan at a fixed duty cycle, the EC does not update the target, which then
keeps the last one its automatic control set. Both are given as a share of 6200 RPM, the top of the EC's fan table,
which the EC does not report. It comes from the EC's source code, where Framework sets the fan's `rpm_max` in
`zephyr/program/framework/azalea/fan.dtsi` of
[EmbeddedController](https://github.com/FrameworkComputer/EmbeddedController) (the EC of this laptop is built as its
`lilac` variant), and it is the fastest the EC's automatic control runs the fan. With `framework_tool --fansetduty`
the fan can spin faster, up to about 7600 RPM at a full duty cycle, which shows as more than 100%. The firmware's
ACPI fan declares 6100 RPM as its full speed in its `_FPS` table instead, and only on or off as its control state,
so it says less than the EC does.

Linux has no say in the fan, the EC runs it by itself from its own temperature sensors. According to the EC's source
code, which the EC's `EC_CMD_THERMAL_GET_THRESHOLD` host command confirms, the fan follows only the three F75303
sensors on the board. Each of them keeps the fan off up to 50 C and above that asks for a speed which grows from
2100 RPM to the top of the fan table at 70 C (69 C for the one next to the APU, and 46 C to 60 C for the one next to
the memory), and the EC runs the fan at the fastest speed any of them asks for. The fourth sensor, the APU's own
temperature which the EC reads over SB-TSI and which shows as `cpu@4c`, asks for the fan only from 103 C, and the EC
uses it to throttle and to shut down the APU when it overheats.

The indicator also turns red and shows THM, and its menu a warning, when the EC's fan control stops following the
processor's heat. After days of uptime the EC has been seen to stop updating its sensors. The three F75303 readings
come from one chip, which shares an I2C bus with the APU's SB-TSI, and Framework's driver for it keeps reporting the
last temperature it read when it cannot read the chip any more. The readings then stay at the values they had, and
the fan stays at the speed those values ask for, which is off when they stopped below 50 C. A suspend and resume
makes the EC read them again. The indicator tells that the fan does not follow the heat from either of two signs.
One is that no fan has spun for 30 seconds in a row while the hottest core was at 70 C or more, and in that time
either the EC asked for a fan speed or none of the board readings changed. The board warms up after the cores do, and
a working EC keeps the fan off until a board reading reaches the fan curve: on AC one thread brings its core to 90 C
within a second, while the board's cpu sensor was measured to rise from 40 C to only 49 C in the next 20 seconds. A
board reading which changes while the EC's fan target is 0 shows that the EC still reads the board, so it starts the
30 seconds over. A fan target above 0 with no fan spinning is a fan which does not follow the EC. The other is that
none of the board readings has changed for 2 minutes while the hottest core has been at 70 C or more for the last 30
seconds in a row: the readings are in whole degrees and can all stay the same for minutes while the processor idles,
but once it heats up, at least one of them changes within seconds, until a steady load settles the board. This sign
is not judged while the EC's fan target is at 95% or more of the top of its fan table. A build on all threads held
at the sustained power limit, with the fan at full speed, settled the board so that all of its readings stayed the
same for minutes, and a reading which stopped changing there leaves the fan close to the fastest a fresh one could
ask for anyway. The warning stays until the sign which raised it is gone, so until a fan spins again or a board
reading changes, for the first sign while the EC's fan target is 0.

The indicator also turns red, naming the power limit which holds the APU back, and its menu shows a warning, when the
EC's power limits no longer reach the APU. The EC sends them to the APU over AMD's SB-RMI mailbox, and after days of
uptime the mailbox has been seen to stop answering: the EC's console then reports `SB-RMI Error: 4` every second, and
the APU keeps the limits it had. It then ran a steady load at its slow power limit, 33 W on balanced, for as long as
the load lasted, instead of falling to the EC's sustained limit of 25 W after the first minute, and ran 16 C hotter. A
suspend and resume made the mailbox answer again. The EC sets a sustained limit of at most 30 W, for best performance,
and its other adjustments only lower the limits, so the indicator raises the warning once the APU's power, averaged
over a minute, has stayed above 32 W for 15 minutes. Every load starts at the slow power limit until the sustained
limit's running average catches up, and under the daily health benchmark's steady load on best performance, which
held the APU at 30 W to 31.1 W after that, the average stayed above 32 W for at most 5 minutes. A load which does not
hold the APU above 32 W, as a bursty one or one on the power saving profile, does not raise the warning, even while
the limits do not reach the APU. The warning stays until the sustained limit holds the APU at or below 32 W for most
of a minute, or until a suspend, after which the indicator judges anew. The stuck mailbox is tracked in Framework's
[issue #160](https://github.com/FrameworkComputer/SoftwareFirmwareIssueTracker/issues/160).

The patched EC (see [The embedded controller runs patched
firmware](#the-embedded-controller-runs-patched-firmware)) reports a board sensor as failed once three polls of it in
a row, a second apart, have failed, and runs the fan at full speed until it can read the sensor again, while the
laptop is not suspended. The indicator then turns red and shows SENSOR, and its menu a warning, once 5 reads of a
board sensor in a row, over 10 seconds, have failed. A single failed read does not count, and does not count as a
changed board reading either, because the EC's hwmon driver reports a sensor as failed also when its byte in the EC's
memory map reads as 0xFF. That is what a failed port read returns, and port reads of the EC fail now and then on
battery ([issue #308](https://github.com/FrameworkComputer/SoftwareFirmwareIssueTracker/issues/308)).

### Cooling, performance and battery tracked over time

Every day at 04:00, if the laptop is on AC power, its screen is locked and its load is low, a measurement records
how well it cools itself, how fast its processor is and how its battery ages, so that all three can be followed over
months and years
(`health-benchmark.py`, `install-health-benchmark.sh`, `systemd/health-benchmark.*`). Dust builds up in the fan and
in the fins it blows through, and firmware, microcode and kernel updates, with the mitigations they bring, can make
the processor slower without anything else showing it. A day on which the laptop is suspended, in use or busy at
04:00 is skipped, and the measurement made the next day.

A measurement holds the fan at a full duty cycle and the power profile at performance for about 25 minutes. With
the fan at full speed at rest, it records the temperatures and the power, and the fan's speed shows the fan's
state: it falls as the fan wears, and rises as dust clogs the fins, because a blocked fan has less air to push.
Then come 7-Zip's benchmark on all threads and on one, and perf's context switch and system call benchmarks, where
kernel mitigations cost the most. A steady load follows until the heatsink has warmed up. Compared with
the idle phase, it gives the thermal resistance of the cooling: how many degrees the APU warms per watt more it
draws. The room's temperature cancels out of that difference, so no sensor for it is needed. The
cooldown after it gives the time constant with which the temperature falls. Both grow as dust accumulates. The
fan runs at full speed throughout, so that dust shows in these two and not in the scores. Nothing is recorded when
other processes used more than 1% of the CPU time during any of the phases, since that would have cost the scores
about as much, nor when anything powered the NPU, which heats the same package and shares its power budget, nor when
the screen is unlocked, AC power is disconnected or the laptop suspends during the measurement. A scheduled
measurement first measures the load for a minute and skips the day when it was higher than 1%, before it discharges
the battery or runs the fan at full speed. Such a day is skipped, while a measurement which fails, for example
because the EC stopped reading its sensors (see [Processor throttling](#processor-throttling)), leaves
`health-benchmark.service` failed, which the [daily mail](#daily-mail-of-failures-and-errors) then reports.

With an EC which reports the fan's duty cycle and whether it controls the fan itself, which Framework's EC releases
for this laptop do not, the samples include both. A measurement then fails without touching the fan when something
else holds the fan at a fixed duty cycle, which may be on purpose or forgotten, and after the measurement the EC has to
confirm that it controls the fan again, or the service fails, so that a fan left at a fixed duty cycle is reported.

For the battery, each measurement records the values the battery's fuel gauge reports: the full capacity it estimates,
the design capacity and the charge cycles. The gauge recalculates the full capacity only after the battery has
discharged far enough between two rests, which a battery kept between 60% and 75% rarely does, so the estimate can stay
the same for weeks and then jump. The measurement also determines the battery's internal resistance, which grows
steadily as the battery ages. For the first 90 seconds of the idle phase and of the steady load, the battery powers the
laptop although AC power is connected (`charge_behaviour` set to `force-discharge`), and the resistance is the drop of
the battery's voltage from idle to load divided by the rise of its current. The battery reports its current averaged
over tens of seconds, which is why each hold lasts 90 seconds and only its last 15 seconds count. Both holds together
draw about 1.4 Wh, about 2% of the battery. The resistance also rises when the battery is cold, so each measurement
records the battery's temperature during both holds, where the EC reports it, and the report shows it next to the
resistance. Framework's EC releases for this laptop do not report it, and with them the resistance is best compared
between measurements made in similar rooms. The battery returns to automatic charging after each hold, and if a crash
interrupts a measurement, `health-benchmark-restore.service` returns it at the next boot, because the EC can keep the
battery discharging across a reboot.

7-Zip is a static build of a pinned release, verified by its checksum, so that its scores stay comparable across
years and only the hardware, firmware, microcode and kernel can move them. Each measurement records those as well, in
`/var/lib/health-benchmark/results.csv`, which everyone can read, and keeps the samples it read every second in
`traces/` next to it. Each measurement also records the connected external displays, whether a wired network link is
up, and the USB-C power source, which together tell a dock from a plain charger. The cooling depends on where the
laptop stands, and away from its desk it may stand where less air reaches it, which can make the cooling measure a
quarter worse. The report therefore uses only docked measurements, those with an external display connected and a
wired network link up, for its best values, and marks the undocked ones.

`health-benchmark` without arguments reports the latest measurement as a share of the best one for each value, and
lists what changed since the measurement with the best performance. `sudo health-benchmark --run --note "..."`
measures right away, which marks a reference point, for example before and after cleaning the fan.

The SSD is followed by smartd from smartmontools, which `install-health-benchmark.sh` installs. Every 30 minutes it
appends the SMART values of each drive to `/var/lib/smartmontools/attrlog.MODEL-SERIAL.nvme.csv`, among them the
share of the rated endurance used, the spare blocks left, the amount of data written, media errors, unsafe shutdowns
and the temperature.

### FastFlowLM runs language models on the GPU too

FastFlowLM runs language models on the NPU of the Ryzen AI processor, and with its oga-hipep backend on the GPU,
through AMD's hip-ep. Its GPU models, like `qwen3.5-oga-hipep:9b` and `qwen3.8-oga-hipep:27b`, run on the Radeon 890M
too, also for requests with images. When a GPU model starts, the backend loads HIP from Ubuntu (`libamdhip64-7`), which
the package recommends. The first start of a GPU model downloads hip-ep, 2.3 GB unpacked, into `~/.local/share/hip-ep`.
On the GPU, Qwen3.5-9B writes about 14.7 tokens per second, against 9.5 on the NPU.

FastFlowLM publishes its releases as `.deb` files on GitHub, which `fetch-vendor-debs.py` adds to the APT repository
(see [Packages without an APT repository kept up to date](#packages-without-an-apt-repository-kept-up-to-date)).

## Fixes

Bugs fixed here, most of them reported or proposed upstream too, with the local fix kept until Ubuntu ships one.

### Applications quit cleanly and return as they were

Applications run in a systemd scope of their own, quit cleanly when the session ends, and return as they were at
their next start, after a logout as well as after a crash or a reset of the machine:

- Every application which GNOME launches, or which another application launches through GLib, as GTK and GIO
  applications do, starts with all its processes in a scope of its own.
- The session ends only once the applications have quit. GTK 4 applications quit when the portal announces the end
  of the session, and Firefox is patched to do the same. Chromium and applications built on Electron, like Signal,
  Slack and Claude Desktop, are ended by a user service, so that they shut down their helper processes themselves.
- Firefox, Chromium, Text Editor and the terminal return their windows to their workspaces, monitors, positions and
  sizes, without switching the workspace, and extensions place the windows of Signal and Slack.
- Text Editor and the terminal save their unsaved documents and the screens of their tabs a few seconds after every
  change, and return them also after a crash.

#### Applications start inside their own scope

GNOME Shell, gnome-session and gnome-settings-daemon ask systemd to put each application they launch into a scope of its
own, `app-gnome-<application>-<pid>.scope`. They asked only once GLib had started the application, and systemd moves
only the process it is given, so the processes the application started in the meantime stayed in the cgroup of the
service which launched it, and were stopped with that service, before the application. Signal's zygotes and GPU process
stayed in gnome-session's cgroup, and Thunderbird's crash helper in GNOME Shell's. GLib is patched so that
gio-launch-desktop, through which GLib starts every application, asks systemd for the scope itself and waits until it is
in the scope before it executes the application, so that every process of the application starts there. GNOME Shell,
gnome-session and gnome-settings-daemon are patched to leave the scope to GLib (`patches/glib2.0/`,
`patches/gnome-shell/`, `patches/gnome-session/`, `patches/gnome-settings-daemon/`). Other processes which launch
applications through GLib, such as xdg-desktop-portal for links opened in other applications, or xdg-open in a terminal,
which exits right after launching, put them into a scope of their own too. An application starts about 25 ms later for
it. GNOME Shell's commands, run with Alt+F2, and gnome-settings-daemon's fallback Orca are launched the same way.

Firefox launches an executable chosen as the handler of a link or a file type, for example with "Use other..." in its
Applications settings, through GLib too, so the handler runs in a scope of its own and does not end together with
Firefox when systemd-oomd kills Firefox's scope or systemd stops it.

GLib's developers are preparing GLib to create these scopes itself, in
[merge request 5350](https://gitlab.gnome.org/GNOME/glib/-/merge_requests/5350) and a follow-up announced there, and the
patches can be dropped once a GLib which does is in Ubuntu.

#### Applications finish quitting before the session ends

Before a session ends, GNOME tells applications through the Inhibit portal that it ends, and GTK 4 applications quit
then. The portal answered GNOME at once, though, so the session ended about 30 ms later, and systemd stopped the
applications and GNOME Shell while they were still quitting. The portal is patched to let the session end only once
every application which monitors the session through it has quit, or after 8 seconds (`patches/xdg-desktop-portal-gtk/`).

Firefox did not monitor the session through the portal, and was killed by the SIGTERM systemd sends at the end of a
session: Firefox 122 added a handler which quits cleanly on SIGTERM, but installs it too early for it to work
([Mozilla bug 2086801](https://bugzilla.mozilla.org/show_bug.cgi?id=2086801)). Every logout and shutdown therefore
counted as a crash, after which Firefox restores its windows as they were, without the new window for the launch, and
loses the changes since it last saved its session. Firefox is patched to install the handler, and to monitor the
session through the portal and quit cleanly when it ends (`patches/firefox/sigterm-handler-after-app-shell.patch` and
`quit-at-session-end.patch`). With the handler, a SIGTERM which also ends the content processes of Firefox could crash
it while it quits, which `tab-crash-without-frame-loader.patch` fixes
([Mozilla bug 2094896](https://bugzilla.mozilla.org/show_bug.cgi?id=2094896)). A SIGTERM which arrives about a second
after Firefox started could also make it hang for a minute and then crash: the initialization of its session store ran
during the quit, so the session store never did the final write of its session file, which Firefox waits for.
`skip-session-init-after-quit.patch` skips that initialization once the quit was granted
([Mozilla bug 1764420](https://bugzilla.mozilla.org/show_bug.cgi?id=1764420)).

Signal, Slack, Claude Desktop and other applications built on Electron crashed at every logout and shutdown with
"GPU process isn't usable. Goodbye.", and Chromium itself does the same. Chromium moves its browser process into a
systemd scope of its own, so that xdg-desktop-portal can identify it, but leaves its zygotes, GPU process and other
helpers in the scope GNOME launched it in. Only GNOME's scopes are tied to the session, so at logout systemd stops
the helpers while the browser process keeps running, fails to start its GPU process again, and crashes. A drop-in
for the user service manager ties every application scope to the session, so that the application's own scope is
stopped at logout too. At logout a user service sends SIGTERM to the browser process alone, which Chromium names its
scope after, and waits for it to exit, and every application scope is ordered to stop only after that service. The
browser process then shuts down while its helpers still run, and ends them itself (`stop-application-scopes.sh`,
`systemd/user/`, installed by `configure-gnome-desktop.sh`).

At a shutdown or a reboot that ordering is not enough. logind starts the shutdown as soon as gnome-session released
its delay inhibitor, which it does right before it exits, and the helpers then sometimes died before the user's
service manager even started to stop the graphical session. So a second user service holds a delay inhibitor of its
own. When logind announces a shutdown or a reboot, the service stops the first one, which lets the browser processes
exit, and releases its inhibitor only after that, so that logind starts the shutdown once the applications exited
(`stop-application-scopes-before-shutdown.py`). logind waits for an inhibitor for at most `InhibitDelayMaxSec=`, 5
seconds by default, which unattended-upgrades raises to 30 seconds. GNOME asks logind for the shutdown only once it is
confirmed, so cancelling its confirmation dialog leaves the applications running.

A shutdown or a reboot which starts outside of GNOME, as with `systemctl reboot` in a terminal, did not end the GNOME
session at all: systemd stopped the applications with SIGTERM together with everything else, so GTK applications, which
save their state and quit when the session ends, saved nothing, and Ptyxis and Text Editor restored the state of their
last periodic save. When logind announces a shutdown, the same service now ends the GNOME session first, with a logout
which neither asks for confirmation nor waits for inhibitors, the same one gnome-session starts itself on SIGTERM, and
releases its inhibitor only once gnome-session exited, at most 15 seconds later. A shutdown from GNOME's menu has
started to end the session already, so the service then only waits for gnome-session to exit.

GNOME Shell is not ordered relative to the application scopes either, so at logout and at shutdown systemd stopped it
while the applications were still quitting. GTK, which Chromium loads, ends a process whose Wayland connection breaks
at once, with exit status 1, and Claude Desktop was cut off in the middle of its shutdown. A drop-in orders the Shell
to stop only after the service which lets the browser processes exit, too, so that the Shell is still there while
they quit (`systemd/user/org.gnome.Shell@.service.d/`).

The cause is [Chromium issue 580525223](https://issues.chromium.org/issues/580525223), fixed for Chromium 159,
which moves all its processes into its own scope. Chromium 159 also learns about a logout from the portal through
which GNOME announces it, and exits before anything is stopped
([Chromium issue 580443832](https://issues.chromium.org/issues/580443832)). Electron does not
([Electron issue 55551](https://github.com/electron/electron/issues/55551)). Once Chromium and the Electron
applications in use are based on Chromium 159 or later, test whether the drop-ins and the services can go: stopping
all processes of an application at once, as stopping its single scope does, still crashed Signal once.

#### Applications which withdraw an inhibition leave none behind

Applications ask GNOME through the Inhibit portal to hold a logout or a suspend, and withdraw the inhibition once it is
no longer needed. The portal answered the application at once and asked GNOME for the inhibition only afterwards, so a
withdrawal which arrived in between failed, and the inhibition stayed until the application quit. Text Editor, when it
does not restore its session, holds the logout for each window with unsaved documents, and inhibits and withdraws right
away while it loads a file, so GNOME Shell's logout dialog then listed it once more as having unsaved work.
[gnome-session issue 174](https://gitlab.gnome.org/GNOME/gnome-session/-/work_items/174) reports the same symptom with
Nautilus, whose inhibitions while it moves files then keep the computer from suspending. xdg-desktop-portal is patched
to answer the application only once GNOME's side has the inhibition (`patches/xdg-desktop-portal/`, [xdg-desktop-portal
issue 854](https://github.com/flatpak/xdg-desktop-portal/issues/854)).

#### Windows return to their places

Firefox, Chromium, Text Editor and the terminal name their windows to GNOME through the Wayland session management
protocol, and GNOME remembers the workspace, monitor, position and size of each window under its name, so that the
windows return there when the application restores them. Mutter 50 offers the protocol only under its draft name,
behind a debug switch, and is patched with a backport from mutter 51 (`patches/mutter/`).

The backport offers the protocol to every application, while mutter does not implement its request to store a
window's place under a new name, so an application which sent that request would end GNOME Shell and the session
with it. Mutter is therefore also patched to implement the request
(`patches/mutter/xdg-toplevel-session-rename.patch`), reported as
[mutter issue 5177](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5177).

Mutter stores the places of the windows named through the session management protocol whenever a window moves,
changes its size or state, or moves to another workspace, and writes them to disk a few seconds later. Unpatched,
mutter stores a window's place only when the window closes, so after a crash or a reset of the machine windows would
return to where they were when they last closed, or open unplaced (`patches/mutter/save-toplevels-on-change.patch`,
reported as [mutter issue 5181](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5181) and proposed upstream as
[mutter merge request 5455](https://gitlab.gnome.org/GNOME/mutter/-/merge_requests/5455)).

Firefox restores its windows to the workspace, monitor, position and size they had when it quit. Besides mutter, it
needs a signal of GTK 3 to name a window before it is shown, which GTK 3.24.52 of Ubuntu 26.04 lacks, so GTK 3 is
patched with a backport from GTK's 3.24 branch (`patches/gtk+3.0/`).

When Chromium restores its last session, its windows return to the workspace, monitor, position and size they had.
`configure-gnome-desktop.sh` makes restoring the last session at start, "Continue where you left off" in Chromium's
settings, the default with a recommended policy, which its settings can still change (`chromium-policies/`).
Chromium speaks only the protocol's draft, which mutter 51 and the backport no longer have, so mutter is also patched
to offer the draft next to the final protocol (`patches/mutter/xx-session-management.patch`). Chromium uses it only
with its WaylandSessionManagement feature, which `configure-gnome-desktop.sh` enables for every user (`chromium.d/`),
the same as `chrome://flags/#wayland-session-management`.

When Text Editor or the terminal restores its windows at start, they return to the workspace, monitor, position and
size they had. GTK 4 can name an application's windows to GNOME through the draft of the same protocol, but GTK 4.22
hides the API an application turns that on with, and binds the protocol only behind a debug switch. GTK is patched to
bring both back (`patches/gtk4/`), and Text Editor and the terminal to use them (`patches/gnome-text-editor/`,
`patches/ptyxis/`). Mutter is also patched to remember the places of the windows an application still has open when
it quits (`patches/mutter/save-toplevels-on-session-destroy.patch`), which GTK applications do without closing their
windows first, proposed upstream as
[mutter merge request 5453](https://gitlab.gnome.org/GNOME/mutter/-/merge_requests/5453). GTK keeps the names in its
own state file and reads it whenever the application starts. It does not register the application with gnome-session,
which would otherwise start the application again at the next login and then skip that login's autostart
applications. Upstream GTK hid the API again for 4.24, because the asynchronous API meant to replace it was not ready.

Signal and Slack start at login on their own workspace and in their own place on the screen. On Wayland a window
cannot tell GNOME where it should be, and Electron does not use the session management protocol through which GNOME
could remember that for it, so GNOME places their windows anew at every start. The Auto Move Windows extension moves
them to their workspace, and the Smart Auto Move extension then restores their monitor, position and size, recorded
in its settings (`gnome-extensions/smart-auto-move.dconf`). Positions are kept per monitor, by the name of its
connector, and are recorded for the laptop's own screen, where the windows also open while an external monitor is
connected.

#### Switching workspaces stays on the chosen workspace

Ubuntu's Desktop Icons extension moved to the workspace of a window which demands attention whenever the workspace
changed: it activates the first window of mutter's list for the new workspace, and that list starts with the windows
of other workspaces which demand attention. It is patched with Ubuntu's own fix, which Ubuntu has not released for
26.04 yet (`patches/gnome-shell-ubuntu-extensions/`,
[Launchpad bug 2169475](https://bugs.launchpad.net/ubuntu/+source/gnome-shell-ubuntu-extensions/+bug/2169475)).

Chromium asks mutter to activate every window it restores at startup, without an event of the user behind the request,
so mutter marks these windows as demanding attention. The first of them uses the activation token of the launch, so a
start from the dock can switch to the workspace of that window. Chromium 160 does neither ([Chromium issue
582928432](https://issues.chromium.org/issues/582928432)). Firefox asks for no activation of the windows it restores.

#### Documents and terminal tabs return also after a crash

Text Editor saves its unsaved documents a few seconds after every change, so that a crash or a reset of the machine
loses only the last seconds of typing. Text Editor 50 stops doing so when its session changes before it enables
saving, which the restored windows do at every start, as does an auto-save delay other than the default, and it then
saves only when it quits. It is patched to save in that case and after the delay changes, and to run its saves one at a
time, so that a save of a large document cannot replace newer saved state with older (`patches/gnome-text-editor/`).
It is also patched to save when the cursor moves, a window is resized or maximized, a tab is selected or moved, or the
language or encoding of a document changes, so that a crash restores all of them as they were a few seconds before.

When the terminal starts after quitting it with Ctrl+Q or Quit in the dash, the dock or the top bar, a crash, SIGTERM, a
reset of the machine or a logout with terminal windows open, its windows return to their workspaces and places, each tab
in the directory it had, with the last screen it showed dimmed above the prompt of a new shell, as Terminal on macOS
does. Ptyxis saves its tabs only when its last window is closed, so it would bring back the tabs of the last time that
happened ([Ptyxis issue 603](https://gitlab.gnome.org/chergert/ptyxis/-/work_items/603)). It is patched to save its
session a few seconds after every change, including the screens, which are kept in a file readable only by you
(`patches/ptyxis/`). A window you close is not brought back, the last one neither, so after you close every terminal
window the next start opens just a new one. Quitting asks once while programs run in any of its tabs, and lists them.

![A terminal window after logging out and in again: the commands and the output of its last screen dimmed, followed by
the prompt of a new shell in the same directory](docs/terminal-restored.png)

### Strict focus mode works across applications

By default, GNOME gives the focus to almost every new window, also to one of an application launched a while ago, so the
keys typed into another window meanwhile go to the new one. With `focus-new-windows` set to `strict`, which
`configure-gnome-desktop.sh` sets, a new window receives the focus only when the user opened it and used no other window
since, when it is a dialog of the focused window, or when nothing has the focus. Otherwise it opens without the focus.

An application shows that the user opened its window with an activation token, which it receives with the launch, the
click or the key. In Ubuntu 26.04, GNOME and many applications lose the token on the way, and with `strict`, windows
which the user opened then have no focus. The patches and settings here pass it on, so that the setting can be used
every day.

Some windows which the user opens still have no focus: of an application which is started in the terminal with its own
command, like `firefox`, and not with `xdg-open`, also by a program there, as Python's `webbrowser` module does, of
Visual Studio Code, VLC and other applications whose desktop entries do not announce that they use the token
(`StartupNotify`), of a document which opens while LibreOffice is running ([LibreOffice bug
175045](https://bugs.documentfoundation.org/show_bug.cgi?id=175045)) and sometimes of LibreOffice at its first start,
when its splash screen uses the token ([bug 175058](https://bugs.documentfoundation.org/show_bug.cgi?id=175058)), and of
a result in the search of the overview when its application can have several windows, like a folder in Files.

#### A launched application receives the focus

- Mutter forgets a launch after 15 seconds. It is patched not to count the time while GNOME Shell shows a dialog, like
  the one for a password ([mutter issue 5340](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5340)), and to give the
  focus to a new window when nothing else has it, as after the launch of an application which needs longer to start
  ([mutter issue 5341](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5341), `patches/mutter/`).
- Mutter refused the focus to a window opened with a shortcut like Ctrl+N when both keys were released before the
  application was ready. It is patched to accept the shortcut until the next key is pressed ([mutter issue
  5347](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5347), `patches/mutter/key-serials-until-next-press.patch`).
- GNOME Shell passed no token to a running application which opens a new window, like Calculator. It is patched with the
  fix of GNOME 51 ([merge request 4071](https://gitlab.gnome.org/GNOME/gnome-shell/-/merge_requests/4071),
  `patches/gnome-shell/`).
- Desktop Icons NG activated the previous window right after a launch from the overview, which counted as the user
  having turned to it. It is patched to leave the focus to the launch (`patches/gnome-shell-ubuntu-extensions/`).
- GNOME Shell requested no token for a command run with Alt+F2 either ([issue
  7704](https://gitlab.gnome.org/GNOME/gnome-shell/-/work_items/7704)), and does with
  `patches/gnome-shell/spawn-commands-in-scope.patch`.
- GNOME's settings daemon ignored the token of a keyboard shortcut, and is patched to pass it on to the application
  which the shortcut launches ([issue 980](https://gitlab.gnome.org/GNOME/gnome-settings-daemon/-/work_items/980),
  `patches/gnome-settings-daemon/`).
- Ubuntu's search extension, which adds "Search online" to the overview, requested a token without the time of the
  click, which mutter refuses. It is patched to keep the time ([issue
  1](https://gitlab.gnome.org/Community/Ubuntu/gnome-shell-web-search-provider/-/work_items/1),
  `patches/gnome-shell-ubuntu-extensions/`).
- GNOME Shell tells an application to open its result in the search of the overview, like a page of Settings, without a
  token. It is patched to activate the application first when its desktop entry says that it has a single main window
  ([issue 9605](https://gitlab.gnome.org/GNOME/gnome-shell/-/work_items/9605),
  `patches/gnome-shell/search-result-activates-single-window.patch`).
- GTK 4 replaced the token of a launch, so Text Editor launched from the dock had no focus, and requested none for a
  window opened from a menu. It is patched with [merge request
  9269](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/9269) and [merge request
  7257](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/7257) (`patches/gtk4/`).

Signal, FreeTube and Zoom run only once, but their desktop entries do not tell GNOME so. A launch from the overview, or
from the dock on another workspace, started them a second time, and GNOME refused the focus to the window which the
running application then showed. `configure-gnome-desktop.sh` therefore writes copies of their entries with the missing
keys (`SingleMainWindow` and `StartupNotify`) into `/usr/local/share/applications`, where they hide the entries of the
packages. Language Support, Software Updater, Remmina, NAPS2, Extensions and Proton VPN have such copies too, as GNOME
gives them no token without `StartupNotify`, and Settings for the results in the search of the overview. After an update
which changes the entry of a package, run the script again. The script also has Zoom run natively on Wayland (`xwayland`
set to `false` in `~/.config/zoomus.conf`), as through Xwayland it cannot use the activation token of its launch.

#### Restored and focused windows demand no attention

With `strict`, mutter marked the windows which applications restore as demanding attention, the ones on the current
workspace right away and the others when the user went to their workspace, and GNOME showed a notification for each. A
click on the icon in the dock then focused another of these windows each time. Mutter is patched to mark neither
restored windows nor windows which opened earlier on another workspace, and never the focused window
(`patches/mutter/`).

A window opened with a shortcut like Ctrl+N receives the focus a moment after it opens, and mutter marked it in between,
so the notification could show for it too. Mutter is patched to mark a window only once its application cannot give it
the focus anymore.

#### Links and files opened from the terminal receive the focus

A browser or another application which `xdg-open` launches from the terminal receives the focus, also when a program
runs `xdg-open` long after it was started, like Claude Code, which opens a page to log in. It receives no focus when the
user looks at another tab or window by then. While the user types in the terminal, it can still receive the focus.

A program in a terminal has no window, so it cannot request a token from GNOME itself, and the terminal does not know
when a program needs one. The terminal is patched to request a token for a program which asks for it
(`patches/ptyxis/activation-token-source.patch`, [VTE issue
2788](https://gitlab.gnome.org/GNOME/vte/-/work_items/2788)). `gio open`, which `xdg-open` runs, is patched to ask the
terminal and to pass the token on to the application ([GLib issue
3759](https://gitlab.gnome.org/GNOME/glib/-/work_items/3759), `patches/glib2.0/`).

A link clicked in the terminal reaches the browser with an activation token from the terminal's window, so that GNOME
focuses the browser's window for the click, but not when the user has clicked or typed elsewhere since. The terminal
opens links through libportal, which is patched to request the token for a GTK 4 window (`patches/libportal/`).

#### Firefox and Thunderbird ask for the primary password with GNOME's password dialog

Firefox and Thunderbird keep saved passwords encrypted with a primary password, and asked for it in a window of their
own. That window could open behind the windows of other programs, or receive the focus while the user typed into one of
them. Both are patched to ask with the password dialog of GNOME Shell, which also asks for the passphrases of SSH and
GPG keys and which no window can cover (`patches/firefox/primary-password-desktop-dialog.patch` and
`patches/thunderbird/primary-password-desktop-dialog.patch`). The dialog says what the password is needed for, for
example which site or mail server a saved password belongs to. When the screen is locked, the dialog closes, and it
opens again after the screen is unlocked. Setting `security.password_prompt.use_desktop_dialog` to `false` in
`about:config` brings the window back.

The dialog uses gcr, and Firefox also uses libsecret, for example for saved cards. Firefox crashed when it used
libsecret for the first time while the dialog was open, so gcr is patched too
(`patches/gcr4/secret-exchange-initialize-libgcrypt.patch`), with the fix proposed upstream in [gcr merge request
177](https://gitlab.gnome.org/GNOME/gcr/-/merge_requests/177).

#### Questions before quitting open in front

Calculator, Text Editor and Ptyxis ask before they quit when they have several windows, unsaved documents or running
programs. When Quit was chosen in the dock while another application had the focus, the window which asked stayed behind
the other ones, and nothing seemed to happen. GNOME Shell is patched to pass a token with Quit ([GNOME Shell issue
9603](https://gitlab.gnome.org/GNOME/gnome-shell/-/work_items/9603), `patches/gnome-shell/quit-action-token.patch`), and
the three applications to bring that window to the front with it. When Quit is chosen again from another window, only
that one asks ([Calculator issue 552](https://gitlab.gnome.org/GNOME/gnome-calculator/-/work_items/552), [Text Editor
issue 891](https://gitlab.gnome.org/GNOME/gnome-text-editor/-/work_items/891), `patches/gnome-calculator/`,
`patches/gnome-text-editor/`, `patches/ptyxis/`).

#### Keys reach the window focused right after the login

GNOME Shell creates Looking Glass, its debugger, hidden the first time `Main.createLookingGlass()` is called, and
creating it moved the key focus to its hidden notebook, so the keys typed afterwards reached no window until another
window received the focus. [Just Perfection](https://extensions.gnome.org/extension/3843/just-perfection/) calls it a
second after it is enabled at every login, so the keys typed into the window focused by then were lost, and a menu of
the top bar opened then lost its keyboard focus. [Just Perfection issue
319](https://gitlab.gnome.org/jrahmatzadeh/just-perfection/-/work_items/319) asks it to resize Looking Glass without
creating it. GNOME Shell is patched to leave the key focus where it is while Looking Glass is hidden
(`patches/gnome-shell/`). The fix is proposed upstream in [GNOME Shell issue
9554](https://gitlab.gnome.org/GNOME/gnome-shell/-/work_items/9554), and the patch can be dropped once Ubuntu ships a
GNOME Shell which includes it.

### Firefox runs with its whole sandbox

Firefox's build from the Mozilla Team PPA is brought closer to Mozilla's in two ways. The libraries Mozilla runs in a
WebAssembly sandbox, for fonts, spell checking, XML and audio, are sandboxed here too, where the PPA's build leaves
them out. Also, like Mozilla's package, it installs no AppArmor profile of its own, so that Firefox runs under the one
Ubuntu's apparmor package has for it. The PPA's package installs in its place an enforcing profile written for Ubuntu
14.10, under which Firefox crashes at startup
([Launchpad bug 2172775](https://bugs.launchpad.net/ubuntu/+source/firefox/+bug/2172775)).

Firefox isolates its content processes in user namespaces of their own. Ubuntu allows unprivileged user namespaces
only to programs with an AppArmor profile which grants them, and the apparmor package has one for Firefox. Ubuntu's
7.0 kernel never applies it: the parser compiles the profile's pattern for Firefox's path into a matcher with a
differentially encoded state, which the kernel's matcher for attaching profiles mishandles, so Firefox runs
unconfined, is denied the namespaces, and its content processes are isolated by seccomp alone. This happens with
Mozilla's own package too. `configure-gnome-desktop.sh` adds `Optimize=no-diff-encode` to
`/etc/apparmor/parser.conf`, so the parser does not use that encoding, and compiles the profile again. The kernel bug
is [Ubuntu bug 2172229](https://bugs.launchpad.net/bugs/2172229), fixed in mainline by commit
[e667fc72f7f4](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=e667fc72f7f4a54674962c324048ca2cc58bc703).
Once the running kernel has it, the line in `parser.conf` and its call in the script can go.

### Container tabs open in the window of their page

Firefox Multi-Account Containers reopens a page assigned to a container in a new tab of that container and closes the
tab the page opened in. Its release creates the new tab in the window which had the focus last, so a link from another
application, which Firefox opens in a new window, becomes a tab of another window when that window had the focus last,
as at a start of Firefox which restores the session, and the link's own window closes ([issue
2000](https://github.com/mozilla/multi-account-containers/issues/2000)). The add-on is patched to create the new tab
in the window of the tab it replaces (`firefox-addons/multi-account-containers/`), as proposed upstream in [pull
request 2957](https://github.com/mozilla/multi-account-containers/pull/2957).

`configure-gnome-desktop.sh` builds the add-on from its release on addons.mozilla.org with the patch applied and
installs it into `/usr/lib/firefox-addons/extensions`, from which Ubuntu's Firefox loads add-ons without a signature
and never updates them, so a new release of the add-on needs a new pin in this repository. The daily pipeline
schedule fails while addons.mozilla.org offers a newer release, reporting whether the patch applies to it, so GitLab
mails it (`firefox-addons/check-addon-release.py`). A copy of the add-on installed from addons.mozilla.org into the profile takes precedence, and the script reports
it. Deleting its file from the profile's `extensions` directory while Firefox is not running keeps the add-on's data,
such as which sites open in which container, while removing the add-on in Firefox's add-on manager deletes it.

### Windows keep their size when the screen locks

GNOME Shell disables most extensions while the screen is locked, the dock among them, and enables them again after
unlocking. The dock reserves its part of the screen only while it is enabled, so windows snapped to a side or
maximized would grow while the screen is locked and shrink back a moment after unlocking. A terminal resizes its
contents with the window, which garbles the screen of programs like Claude Code running in it. The Reserve Space
extension stays enabled on the lock screen and keeps an invisible copy of every part of the screen reserved by the
dock, the top bar or another panel, so the space left for windows does not change. The copies follow the reserved
space a few seconds after it changes, for example when the dock is moved to another side of the screen. The extension
does so only from the next login after it is enabled. At login, GNOME Shell enables the extensions which stay enabled
on the lock screen before the others, so the extension comes before the dock. One enabled later comes after the dock,
and when the screen locks, GNOME Shell disables it together with the dock and enables it again without the dock, so it
then finds no reserved space to copy.

### Desktop icons work with the keyboard on two monitors

The Desktop Icons extension shows the icons of each monitor in a window of its own, and marked the icon which the keys
select only while that window has the keyboard. The arrow keys, Home and End move between the icons of all monitors, so
they selected icons on the other monitor without showing it. Now the keyboard moves with the selected icon to its
monitor, Home and End select the first and the last icon of the whole desktop, and the arrow keys on a monitor's desktop
start on its first icon. The icon which the keys act on shows a thick border on every monitor while a desktop has the
keyboard, and a thin one, as the icons selected besides it do, while another window has it. The keyboard and the mouse
select alike: a plain arrow key, Home, End or click selects only the icon it reaches, and with Shift or Ctrl the icons
selected before stay selected, so the actions on the selection, like Return and Delete, act on what the borders show.
Space previews the icon with the thick border, and a window which received the keyboard from the desktop, like that
preview, gives it back to the desktop when it closes (`patches/gnome-shell-ubuntu-extensions/`). The switcher of
Ctrl+Esc names each monitor's desktop Desktop, with the number the Displays settings give its monitor in the icon
(`patches/gnome-shell/ctrl-alt-tab-numbered-desktops.patch`).

### Claude Desktop and Slack show their tray icon after every login

Claude Desktop and Slack often started at login without their icon in the top bar, while they kept running. The icon
is shown through the StatusNotifierItem protocol, for which the Ubuntu AppIndicators extension owns the name
`org.kde.StatusNotifierWatcher` on the session bus. Chromium, on which both are built, checks whether that name has an
owner only when the application creates its tray icon, and without one uses a GTK status icon, which is not shown
under Wayland, and does not check again. GNOME Shell enables the AppIndicators extension only after every extension in
the user's own directory, one after another, while gnome-session starts the applications at login as soon as the Shell
reports it is ready, which it does before it has enabled its extensions. So an application which created its tray
icon a fraction of a second too early had no icon until it was restarted, or until its tray icon was turned off and on
in its settings, which creates the icon again. Their entries in `~/.config/autostart` start them only once the name
has an owner (`wait-for-status-notifier-watcher.sh`, `autostart/`, installed by `configure-gnome-desktop.sh`). An entry
is installed only in place of one the application wrote itself, when its setting to start at login is on, and the
application writes its own entry again when that setting is turned off and on, until the script runs again.

The cause is reported to Chromium as [issue 580998950](https://issues.chromium.org/issues/580998950), which Chromium
160 fixes by waiting for the name to have an owner, as libayatana-appindicator does. Electron implements the
application's side of the tray icon itself, so the entries and the script can go once Claude Desktop and Slack are
built on an Electron release with that fix which also switches its tray icon over when the name appears, or once
GNOME Shell enables its extensions before it reports that it is ready. Because the Shell enables extensions only after
it started up, they also cannot change its startup animation any more
([GNOME Shell issue 8917](https://gitlab.gnome.org/GNOME/gnome-shell/-/issues/8917)). Claude Desktop is asked to wait
for the name itself in [claude-code issue 106844](https://github.com/anthropics/claude-code/issues/106844), and its
entry can go once it does.

### Terminal fixes

Ptyxis, Ubuntu's terminal, is patched for a few bugs (`patches/ptyxis/`):

- The visual bell shows even with animations disabled.
- The dialog shown before logging out or shutting down lists the terminal while a program runs in it
  ([Ptyxis issue 573](https://gitlab.gnome.org/chergert/ptyxis/-/work_items/573)).
- A new tab or window opens in the directory of the current tab also after a terminal reset, which keeps the
  directory the shell reported (`patches/vte2.91/`), and when the shell reports none, in the directory of the
  program running in the tab.

### Text Editor reads standard input without errors

Text Editor opens the text it reads from standard input (`gnome-text-editor -`) as an unsaved document, which
GtkSourceView loads from a stream. GtkSourceView 5.18 logs two GLib criticals for every load from a stream, from a
profiler mark naming the file loaded, which Ubuntu's build with Sysprof support evaluates also when no profiler runs.
GtkSourceView is patched with the upstream fix from 5.21.0 and a test for it (`patches/gtksourceview5/`), and the
patches can be dropped once Ubuntu ships that version.

### Magnet links open in a running Transmission

Opening a magnet link or a torrent file while Transmission already runs starts a second Transmission, which passes
the link over the session bus to the one already running and exits. Ubuntu confines Transmission with an AppArmor
profile which allows it to own its name on the session bus, but not these calls between two of its instances, so
without rules added to the profile (`apparmor.d/local/transmission-gtk`) the link is lost and nothing happens. The
missing rules are reported in [Ubuntu bug 2169433](https://bugs.launchpad.net/ubuntu/+source/transmission/+bug/2169433).

### The document portal's filesystem is mounted and unmounted

The document portal, through which sandboxed applications open the files they are given, mounts a FUSE filesystem
at `/run/user/<uid>/doc` with the setuid helper fusermount3, and keeps a fusermount3 running to unmount it when the
portal exits. Ubuntu confines fusermount3 with an AppArmor profile which does not allow libfuse 3.17 and later to
check that the filesystem is still mounted before unmounting it, so the filesystem stayed mounted after the
portal exited, together with helpers which the user's service manager cannot end. The profile also denies two
capabilities, without which the helper can hang at the start of a session without mounting the filesystem at all.
Rules added to the profile allow both (`apparmor.d/local/fusermount3`). They are reported in
[Ubuntu bug 2165030](https://bugs.launchpad.net/ubuntu/+source/apparmor/+bug/2165030) and in
[AppArmor issue 652](https://gitlab.com/apparmor/apparmor/-/issues/652).

### File indexing does not crash on vanished downloads

GNOME's file indexer, localsearch, extracts metadata from new files in the background. Its extractor crashed on a
temporary file of a download which was deleted before the extractor could read it: the file was handled as an
extraction without metadata, recording it failed, and preparing the error report freed memory it did not own.
Ubuntu's localsearch and tinysparql are patched to handle such a file as a failed extraction and to report the
error without crashing (`patches/localsearch/`, `patches/tinysparql/`). The fixes are proposed upstream in
[localsearch merge request 707](https://gitlab.gnome.org/GNOME/localsearch/-/merge_requests/707) and
[tinysparql merge request 819](https://gitlab.gnome.org/GNOME/tinysparql/-/merge_requests/819), and the patches can be
dropped once Ubuntu ships versions which include them.

### A command's crash is not reported as a crash of timeout

When a command which timeout runs is killed by a signal, timeout kills itself with the same signal, so that its exit
status shows the signal. Ubuntu's timeout, from the Rust coreutils, dumped core when the signal was one like SIGSEGV or
SIGABRT, and apport reported a crash of timeout besides the crash of the command. GNU timeout turns off its own core
dumps first. The Rust coreutils are patched with the upstream fix (`patches/rust-coreutils/`), from
[uutils pull request 15157](https://github.com/uutils/coreutils/pull/15157), which is not in a release yet, and the
patch can be dropped once Ubuntu ships a release which includes it.

### Software rendering does not write into freed memory

GNOME Shell renders with llvmpipe, Mesa's software renderer, on a machine without a GPU, like a virtual machine or the
containers of the session tests. A rasterizer thread of llvmpipe could unlock the mutex of a fence after another thread
had already freed the fence, which corrupted the object allocated in its place, and GNOME Shell crashed about once in
70 logins of the session tests. Mesa is patched to check whether a fence is signalled with its mutex held
(`patches/mesa/`). The fix is proposed upstream in [Mesa merge request
46712](https://gitlab.freedesktop.org/mesa/mesa/-/merge_requests/46712), and the patch can be dropped once Ubuntu ships
a Mesa which includes it.

### The ROCm runtime does not print debug messages

Ubuntu builds the ROCm runtime (ROCr) without NDEBUG, which upstream's release builds define, so it keeps the code which
upstream compiles only into debug builds. A program which times its work on the GPU, like hip-ep, therefore writes
thousands of "Signal 0x... time stamps may be invalid." lines to its standard error. ROCr is built with NDEBUG
(`patches/rocr-runtime/`). The missing NDEBUG is reported in [Ubuntu bug
2191808](https://bugs.launchpad.net/ubuntu/+source/rocr-runtime/+bug/2191808) and proposed for the packaging, which
Debian and Ubuntu share, in [merge request 23](https://salsa.debian.org/rocm-team/rocr-runtime/-/merge_requests/23), and
the patch can be dropped once Ubuntu's ROCr is built with it.

### The screen turns on when the lid opens

When the lid was closed while an application inhibited suspending, as Firefox does while it plays audio, the screen could
stay off for about 25 seconds after the lid was opened. GNOME's power daemon, gsd-power, then asks GNOME Shell to lock the
screen and waits for the reply, but GNOME Shell, which locks the screen for the suspend itself, did not reply when its
lock screen was already shown ([gnome-settings-daemon issue
964](https://gitlab.gnome.org/GNOME/gnome-settings-daemon/-/work_items/964)). GNOME Shell is patched with the fix of GNOME
Shell 50.7 (`patches/gnome-shell/`), and the patch can be dropped once Ubuntu ships GNOME Shell 50.7 or newer.

gsd-power could also lose its request to be told when the user is active, when a suspend failed and the session stayed
frozen for longer than 25 seconds. The screen then turned off after the resume and no key turned it on again
([gnome-desktop issue 264](https://gitlab.gnome.org/GNOME/gnome-desktop/-/work_items/264)). gnome-settings-daemon is
patched with its upstream fix (`patches/gnome-settings-daemon/`), which no release includes yet.

### Programs which start right before a logout do not abort

GTK 3 programs aborted when the session ended while they registered with the accessibility registry: their accessibility
bridge, at-spi2-core's atk-bridge, sent on its connection to the accessibility bus after it had closed it, on which
libdbus aborts the program. The process of Desktop Icons NG, which starts at every login, aborted this way at a logout
right after the login. at-spi2-core is patched with the fix of at-spi2-core 2.60.6 (`patches/at-spi2-core/`), for
[at-spi2-core issue 234](https://gitlab.gnome.org/GNOME/at-spi2-core/-/issues/234), and the patch can be dropped once
Ubuntu ships at-spi2-core 2.60.6 or newer.

### The SSH agent does not crash while a passphrase prompt waits

GNOME's SSH agent, gcr-ssh-agent, asks for the passphrase of a locked key in a prompt, and only one prompt is open at a
time. When a second program needed a locked key while the first prompt stayed unanswered for a minute, the agent crashed,
and the keys unlocked in it were lost. gcr is patched to report the timeout only once (`patches/gcr4/`), so only the
second program's request fails. The fix is proposed upstream in [gcr merge request
174](https://gitlab.gnome.org/GNOME/gcr/-/merge_requests/174), and the patch can be dropped once Ubuntu ships a gcr which
includes it.

### Only the working internal microphone is offered

The audio coprocessor of the APU exposes a digital microphone which has no microphones wired to it on this laptop,
and which the sound server otherwise offers as a second internal microphone beside the working one. Its card is kept
unregistered (`modprobe.d/snd-acp-legacy-mach.conf`). Without that card the Realtek codec is no longer configured
through ALSA UCM, so Sound settings offer one configuration whose ports follow the jacks in place of four
combinations of speakers, headphones and microphones which differ in which of them they leave out.

### snapd's desktop helper starts with the desktop

snapd generates the user service of snapd-desktop-integration, which installs theme snaps and shows notifications
about snap updates, to start with the user's service manager instead of with the graphical session. It started before
there was a display, failed with "Failed to open display" until its restarts reached the session, and failed again at
every logout when the display went away. A drop-in and a link in `graphical-session.target.wants` start it with the
session instead, skip its start without a display, and stop it with the session while the display is still there
(`systemd/user/snap.snapd-desktop-integration.snapd-desktop-integration.service.d/`, installed by
`configure-gnome-desktop.sh`). The snap's launcher also exits with status 2 whenever it wants to be started again,
including when the session ends and when systemd stops it, so the drop-in counts that status as success and still
restarts it after it. snapd is changing its user services this way in
[snapd pull request 16687](https://github.com/canonical/snapd/pull/16687), which needs pull requests 16685 and 16686.
Once a snapd with it is installed, the generated unit has `Requisite=` and `PartOf=graphical-session.target`, and the
drop-in's `[Unit]` section, the link and their lines in `configure-gnome-desktop.sh` can go. The pull request does not
change the launcher's exit status, so the `[Service]` section stays until snapd-desktop-integration does, as asked in
[snapd-desktop-integration issue 174](https://github.com/canonical/snapd-desktop-integration/issues/174).

### Media players stay connected to Bluetooth devices after a logout

bluez's mpris-proxy registers the media players of the session with BlueZ, so that a Bluetooth headset or car kit
can show what is playing. When a GNOME session ends, GNOME stops the user's D-Bus, which starts again once something
connects to it, and mpris-proxy failed with exit status 1, because libdbus ends a program whose bus connection
closes. Nothing started it again while the user's service manager kept running, as it does when one logs in again
within ten seconds, and the login screen's session made it fail at every login too. A drop-in ties mpris-proxy to
the user's D-Bus, so that it is stopped before the bus, and a link in `dbus.service.wants` starts it again together
with the bus (`systemd/user/mpris-proxy.service.d/`, installed by `configure-gnome-desktop.sh`). The same change to
bluez's own unit is proposed in
[a patch to the linux-bluetooth list](https://lore.kernel.org/linux-bluetooth/20261103151724.598627-1-mitar.git@tnode.com/T/),
and the drop-in, the link and their lines in `configure-gnome-desktop.sh` can go once Ubuntu ships a bluez with it.

### The accessibility bus does not fail when a session ends

When a session ended, systemd sent SIGTERM at the same time to at-spi-bus-launcher and to the accessibility bus it
started. When the launcher noticed its bus exiting before it handled its own SIGTERM, it logged "Failed to launch bus:
Bus exited with code 0" and exited with status 1, which left `at-spi-dbus-bus.service` failed. The launcher ends its
bus itself when it receives SIGTERM, so a drop-in has systemd send SIGTERM to the launcher alone
(`systemd/user/at-spi-dbus-bus.service.d/`, installed by `configure-gnome-desktop.sh`). The same setting is proposed
for at-spi2-core's own unit in
[at-spi2-core merge request 239](https://gitlab.gnome.org/GNOME/at-spi2-core/-/merge_requests/239), and the drop-in
can go once Ubuntu ships an at-spi2-core which includes it.

### The GTK portal backend does not fail when a session ends

xdg-desktop-portal starts its GTK backend, xdg-desktop-portal-gtk, through D-Bus activation once its GNOME backend
runs. When a session ended soon after it started, that activation could still wait in systemd's queue while the
session stopped, so the GTK backend started after GNOME Shell was gone, exited with "cannot open display" and left
`xdg-desktop-portal-gtk.service` failed. A drop-in has systemd start it only while `graphical-session.target` is
active, as the unit of xdg-desktop-portal-gnome does, so a later activation fails without a failed unit
(`systemd/user/xdg-desktop-portal-gtk.service.d/`, installed by `configure-gnome-desktop.sh`). The same setting is
suggested for xdg-desktop-portal-gtk's own unit in
[xdg-desktop-portal-gtk pull request 515](https://github.com/flatpak/xdg-desktop-portal-gtk/pull/515), and the
drop-in can go once Ubuntu ships an xdg-desktop-portal-gtk which includes it.

### GDM does not fail at shutdown

GDM lists the users for the login screen through accountsservice, but its unit is not ordered relative to
accounts-daemon, so at shutdown systemd stopped both at once. When accounts-daemon was gone first, GDM logged "Failed
to list cached users" and exited with status 1, which left `gdm.service` failed at almost every shutdown. A drop-in
orders GDM after accounts-daemon, so that it is stopped first (`systemd/gdm.service.d/`, installed by
`configure-gnome-desktop.sh`). The same ordering is proposed for GDM's own unit in
[GDM merge request 418](https://gitlab.gnome.org/GNOME/gdm/-/merge_requests/418), and the drop-in can go once Ubuntu
ships a GDM which includes it.

### The encrypted disk is not closed while in use at shutdown

The installer writes the crypttab entry of the encrypted device holding the root filesystem without the option
`x-initrd.attach`, so at every shutdown systemd tried to close the device while the root filesystem on it was still
mounted, and `systemd-cryptsetup` failed with "Device or resource busy". The device is closed anyway in the final
phase of the shutdown, after the root filesystem is unmounted, and with the option systemd leaves it to that phase,
as systemd's crypttab(5) recommends for this device. `configure-gnome-desktop.sh` adds the option to the entry of
each encrypted device below `/`, keeps the previous file as `/etc/crypttab.bak`, and rebuilds the initramfs, which
keeps a copy of crypttab. The problem is reported as
[Launchpad bug 2152224](https://bugs.launchpad.net/ubuntu/+source/systemd/+bug/2152224). Fedora fixed it in its
installer with [anaconda pull request 6785](https://github.com/rhinstaller/anaconda/pull/6785).

### The embedded controller runs patched firmware

The embedded controller (EC), which runs the laptop's fan, charging and power limits, runs Framework's firmware 4.0.2
with fixes and additions from
[framework-ec](https://gitlab.com/ubuntu-config/framework-ec/-/tree/ubuntu-config/ubuntu-config), whose
[README](https://gitlab.com/ubuntu-config/framework-ec/-/blob/ubuntu-config/ubuntu-config/README.md#changes) lists them
and describes how to flash the firmware.

The rest of this configuration assumes that firmware. With Framework's own firmware instead:

- The battery charge limit in the BIOS has to be at 99%[^charge-limit], or the charge thresholds set from Linux do
  not apply.
- The battery charges to the upper threshold at every connection of AC and at every write of a threshold, as when
  UPower starts or the health benchmark ends a battery hold, even with the charge already inside the range. Turning
  the thresholds on with the charge above the upper one discharges the battery on AC down to it.
- Without the thresholds, the battery is topped up to 100% whenever its charge drops by a percent, and connecting AC
  charges it to full from any charge.
- The AC state flips three times within about 150 ms when the charger is plugged or unplugged.
- A stalled sensor bus leaves the fan following frozen readings, which the processor throttling indicator warns about.
- The indicator's menu shows no battery temperature, and the health benchmark records neither the battery's
  temperature nor the fan's duty cycle and does not check the fan's control, while it measures everything else.
- While the battery does not charge on AC, the EC console prints a charge request every few seconds, which adds about
  19,000 lines a day to the journal.

## Requirements

- Ubuntu 26.04 desktop, with GNOME 50 on Wayland. The hardware parts (battery thresholds, touchscreen, power
  button light, and the BIOS settings below) assume a Framework Laptop 13 Pro.
- A few packages, installed before running the scripts:

  ```sh
  sudo apt install git dpkg-dev
  ```

  dpkg-dev provides dpkg-scanpackages, which writes the index of the local repository in `/usr/local/lib/debs`.

  Everything else the scripts use comes with Ubuntu's desktop installation, and the scripts install the packages the
  configuration itself needs, such as GNOME Shell extensions.

- Optionally a mail transport, such as `nullmailer`, which relays through your mail provider and queues mail
  while offline, with `MAILTO` set in `/etc/anacrontab`, so that the daily rebuild, the daily download of packages
  without an APT repository and the daily digest of failures and errors can mail their reports. Without one, their
  output is logged to syslog only.

## Applying everything

Run each script first without `--apply` to see what it would change. The general order is:

1. In the BIOS, disable Battery Extender.
2. Configure and lock down the APT repositories, the one GitLab CI publishes with the patched packages and the vendor
   packages, the local one, and the third-party ones:

   ```sh
   sudo ./lockdown-apt-sources.sh --apply
   ```

3. Install the holds of unattended-upgrades, then install the patched packages and log out and back in. The packages
   without an APT repository can be installed with `apt install`:

   ```sh
   ./install-unattended-upgrades-holds.sh --apply
   sudo apt upgrade
   ```

4. Configure the desktop, the keyboard, and the terminal, in this order:

   ```sh
   ./configure-gnome-desktop.sh --apply
   ./configure-gnome-keys.sh --apply
   ./configure-ptyxis.sh --apply
   ```

5. Install the daily measurement of cooling and performance, the log of the embedded controller's console, and the
   daily mail of failures and errors:

   ```sh
   ./install-health-benchmark.sh --apply
   ./install-ec-log.sh --apply
   ./install-journal-digest.sh --apply
   ```

6. Flash the patched EC firmware with the `framework_tool` of the package `framework-tool`, which step 3 upgrades or
   `sudo apt install framework-tool` installs, first into RW to try it and then
   into RO, as [its README](https://gitlab.com/ubuntu-config/framework-ec/-/blob/ubuntu-config/ubuntu-config/README.md#flashing) describes.

`./all.sh` runs steps 2 to 5 in this order, showing what each script would change, and `./all.sh --apply`
applies them all, leaving logging out and back in for the end. Run it as your own user, without sudo: it calls
sudo itself for the steps which need root, and asks for the password then.

The scripts shown without sudo run as your own user and call sudo themselves for the parts which need root.
`all.sh` and the configure scripts also refuse to run as root, since as root they have no session bus and
cannot reach your settings. The ones shown with sudo write only system files and refuse to run without it,
although their dry run works as your own user.
Each script's header documents what it does and why in more detail.

## GitHub mirror

There is also a [read-only GitHub mirror available](https://github.com/ubuntu-config/ubuntu-config),
if you need to fork the project there.

## License

This project is open source software released under the [Apache 2.0 license](./LICENSE).

[^charge-limit]:
    With Framework's firmware, at 100% the firmware's own charge limit is switched off, and while it is off the
    firmware clears the battery charge sustainer every second, which also removes the thresholds set from Linux.
    Below 100% it sets its own range, from 5% below the limit up to the limit, only when the limit changes or the
    embedded controller starts, so the thresholds set from Linux stay in effect. The patched firmware clears the
    sustainer only once, when the limit changes to 100%. See `modprobe.d/cros-charge-control.conf`.
