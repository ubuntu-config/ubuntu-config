#!/usr/bin/python3 -I
"""Hold the packages of our own repositories which unattended-upgrades must not install.

unattended-upgrades has to be allowed to install from the APT repository the CI of this repository publishes, which
lockdown-apt-sources.sh configures, from SOURCES_FILE, and pins at 1001. For a package whose candidate comes
from a repository it may not install from, unattended-upgrades installs the newest version from one it may instead,
whatever the pins say, which for a patched package is Ubuntu's unpatched build. Allowed, the repository keeps the 1001 it
is pinned at, so a patched package stays on its patched build until the rebuild of a newer version is published.

A rebuild is still installed unattended only when unattended-upgrades would install the version it was rebuilt from by
itself: a version from Ubuntu's release or security pockets, or from a PPA lockdown-apt-sources.sh allows. Every other
package of the repository is held, so that the next apt upgrade installs it instead: a rebuild of a version from
-updates, and every vendor package. So is every package of the local repository in /usr/local/lib/debs, which holds
only what was placed there by hand. The holds are Unattended-Upgrade::Package-Blacklist entries in HOLDS_FILE, which
unattended-upgrades turns into pins keeping a held package at its installed version, so that it does not install
Ubuntu's unpatched build of it either.

The decision is made by the code of unattended-upgrades itself, which this script loads, so it follows the
configuration unattended-upgrades reads. It is made from the package lists apt last downloaded, so the holds have to be
written after every apt update and before unattended-upgrades runs. install-unattended-upgrades-holds.sh therefore runs
this with --write before apt-daily-upgrade.service runs unattended-upgrades, which itself does not update the lists.
When this fails, the service fails before unattended-upgrades runs.


Usage
-----
  ./unattended-upgrades-holds.py           report the decision for each source package of the repository
  sudo unattended-upgrades-holds --write   write HOLDS_FILE, replacing it only when its content changes

Prints and writes nothing when unattended-upgrades is not installed.
"""

import argparse
import importlib.machinery
import importlib.util
import os
import re
import sys
import urllib.parse

import apt

# The repository's source, which names its URL.
SOURCES_FILE = '/etc/apt/sources.list.d/ubuntu-config.sources'
SUFFIX = '+patched'
HOLDS_FILE = '/etc/apt/apt.conf.d/53unattended-upgrades-holds'
UNATTENDED_UPGRADE = '/usr/bin/unattended-upgrade'


def load_unattended_upgrades():
    """Returns the module of unattended-upgrades, or None when it is not installed.

    unattended-upgrades is a script, but importing it runs none of it, and its own functions decide which origins it
    installs from, so the decision follows its configuration exactly.
    """
    if not os.path.exists(UNATTENDED_UPGRADE):
        return None
    loader = importlib.machinery.SourceFileLoader('unattended_upgrade', UNATTENDED_UPGRADE)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def repository_site():
    """Returns the host of the URL SOURCES_FILE names, which apt reports as the site of the repository's packages.

    Returns None when SOURCES_FILE is not installed.
    """
    try:
        with open(SOURCES_FILE) as file:
            for line in file:
                if line.lower().startswith('uris:'):
                    return urllib.parse.urlsplit(line.split(':', 1)[1].strip()).hostname
    except FileNotFoundError:
        pass
    return None


def decide(uu, cache, site):
    """Returns the packages to hold, as a set of names, and a line for each source package rebuilt in the repository.

    site is the host of the repository, or None when it is not configured, and then only the local repository is held.

    Each line has tabs between the source package's name, the version it was rebuilt from, "unattended" or "held", and
    the repositories offering that version.
    """
    allowed = uu.get_allowed_origins()
    rebuild_version = re.compile('(.+)' + re.escape(SUFFIX) + '[0-9]+')
    rebuilt = {}
    # The local repository and the status of dpkg have no site, and only the status has the archive "now". The package
    # lists are scanned with apt_pkg, as wrapping every package of the cache with apt takes half a minute.
    local_files = {f.id for f in cache._cache.file_list if not f.site and f.archive != 'now'}
    our_files = {f.id for f in cache._cache.file_list if site and f.site == site}
    held = set()
    ours = set()
    for package in cache._cache.packages:
        for version in package.version_list:
            files = {f.id for f, _ in version.file_list}
            if files & local_files:
                held.add(package.name)
            if files & our_files:
                ours.add(package.name)
    for name in sorted(ours - held):
        package = cache[name]
        candidate = package.candidate
        ours = [o for o in candidate.origins if o.site == site] if candidate else []
        if not ours:
            continue
        match = rebuild_version.fullmatch(candidate.version)
        if ours[0].component == 'vendor' or not match:
            held.add(package.name)
            continue
        source = rebuilt.setdefault(candidate.source_name, {'bases': set(), 'packages': set(), 'debug': set()})
        source['bases'].add(match.group(1))
        # Debug symbols are not in Ubuntu's archive, so they follow the decision for the other packages of their source.
        source['debug' if ours[0].component == 'debug' else 'packages'].add(package.name)

    lines = []
    for name, source in sorted(rebuilt.items()):
        unattended = bool(source['packages'])
        for base in sorted(source['bases']):
            origins = [o for p in sorted(source['packages']) for v in cache[p].versions if v.version == base
                       for o in v.origins if o.site and o.site != site]
            allowed_base = any(uu.is_allowed_origin(o, allowed) for o in origins)
            unattended = unattended and allowed_base
            where = ', '.join(sorted({f'{o.archive} ({o.site})' for o in origins})) or 'no repository'
            lines.append('\t'.join([name, base, 'unattended' if allowed_base else 'held', where]))
        # The binary packages of a source are upgraded together, so they are held together too.
        if not unattended:
            held |= source['packages'] | source['debug']
    return held, lines


def write_holds(held):
    """Writes HOLDS_FILE holding the packages held, replacing it only when its content changes."""
    # A name in the option is a regular expression matched from the start of a package name, so it ends with $, and
    # the + and . which Debian package names can contain are escaped. apt passes the backslash on as it is.
    entries = ''.join('\t"%s$";\n' % re.sub(r'([+.])', r'\\\1', p) for p in sorted(held))
    header = [
        'Written by unattended-upgrades-holds, which rewrites it whole, so edits made here are lost.',
        '',
        'The packages of the repository of ubuntu-config and of the local repository which unattended-upgrades does',
        'not install, so that the next apt upgrade installs them instead: every package there except the patched',
        'rebuilds of versions which unattended-upgrades would install by itself. See unattended-upgrades-holds.',
    ]
    text = ''.join(('// ' + line).rstrip() + '\n' for line in header)
    text += 'Unattended-Upgrade::Package-Blacklist {\n' + entries + '};\n'
    try:
        with open(HOLDS_FILE) as file:
            current = file.read()
    except FileNotFoundError:
        current = None
    if text == current:
        return
    # Written outside apt.conf.d, which apt would read a partial file from, and renamed into place.
    directory, name = os.path.split(HOLDS_FILE)
    temporary = os.path.join(os.path.dirname(directory), '.' + name + '.new')
    with open(temporary, 'w') as file:
        file.write(text)
    os.chmod(temporary, 0o644)
    os.replace(temporary, HOLDS_FILE)


def main():
    parser = argparse.ArgumentParser(description='Hold the packages of our own repositories which unattended-upgrades '
                                                 'must not install.')
    parser.add_argument('--write', action='store_true', help=f'write {HOLDS_FILE} (root)')
    args = parser.parse_args()
    uu = load_unattended_upgrades()
    if uu is None:
        return 0
    held, lines = decide(uu, apt.Cache(), repository_site())
    if args.write:
        write_holds(held)
        return 0
    for line in lines:
        name, base, verdict, where = line.split('\t')
        if verdict == 'unattended':
            print(f'{name}: unattended-upgrades installs it, {base} comes from {where}')
        else:
            print(f'{name}: held from unattended-upgrades, {base} comes from {where}')
    print(f'{len(held)} package(s) held in total, among them every vendor package and every package of the local '
          f'repository')
    return 0


if __name__ == '__main__':
    sys.exit(main())
