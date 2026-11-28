#!/usr/bin/env bash
#
# Rebuild locally patched packages when Ubuntu ships a newer version of them, or when their patches change.
#
# For each package in the patch directory, compare the version Ubuntu currently offers against the version last
# built here, and the patches against the ones that build was made with. When either has moved on, fetch the
# source, apply the local patches on top of the ones the package already carries, build it, and publish the result
# to the local apt repository. Nothing is installed: the rebuilt package simply becomes the candidate, so the next
# ordinary apt upgrade installs it, and unattended-upgrades does too when it would install the version the package
# was rebuilt from, see Unattended upgrades below.
#
# This only works because the local repository outranks the archive (Pin-Priority 1001, see
# lockdown-apt-sources.sh), for unattended-upgrades too, which install-rebuild-patched-packages.sh allows to install
# from it. The pin keeps an unpatched Ubuntu build from replacing a patched one. The
# consequence is that a package stays on the old version until a rebuild succeeds, so a silent failure would
# mean silently missing security updates. Every failure is therefore loud: it goes to stderr for cron to mail,
# and to syslog as well so that a missing mail transport cannot swallow it.
#
#
# Usage
# -----
#   ./rebuild-patched-packages.sh [package...]                        report what is out of date, change nothing (default)
#   sudo ./rebuild-patched-packages.sh --build [package...]           rebuild whatever is out of date
#   sudo ./rebuild-patched-packages.sh --build --force [package...]   rebuild regardless
#   ./rebuild-patched-packages.sh --status [package...]               show recorded state for each package
#   ./rebuild-patched-packages.sh --prereqs [package...]              list everything still to be installed, and the build chroots
#   ./rebuild-patched-packages.sh --prepare=DIR [package...]          fetch each source into DIR/<package> with its patches applied
#   sudo ./rebuild-patched-packages.sh --refresh                      regenerate the holds and the index of the local repository
#
# A package is named by its directory under patches/, which is its source package name. Naming packages limits
# the run to them, and without names every package there is included.
#
# The other modes report missing prerequisites. Only --build treats them as fatal, and it names the whole install in
# one message rather than stopping at the first gap, so that a cron mail is actionable on its own.
#
# --build prints nothing when everything is current, so a daily cron job stays quiet until there is something to
# say. It prints a summary when it rebuilds, so that a successful rebuild is still mailed as a notification.
#
# Only one --build runs at a time. A second one waits until the first ends, and then rebuilds only what the first
# left out of date.
#
# --refresh is for publishing a package to the local repository from elsewhere, as fetch-vendor-debs does. It waits
# for a running --build like a second --build does, and prints nothing when it succeeds.
#
# --prepare is for building elsewhere, such as in CI, without the local repository, the build user and the chroot.
# It reads the patches from the repository it runs from, fetches the source of each package into DIR/<package>,
# applies the patches there as a build does, and leaves building the source tree to the caller. Like --build, it
# enables deb-src for the Ubuntu sources first, which needs root when they lack it.
#
#
# Installing
# ----------
# Root runs this from cron, so everything it reads has to be as trusted as root itself. A patch can change anything
# in the source, including debian/rules, and the result is installed by apt as root, so the patches are as
# sensitive as the script. Root therefore runs only root-owned copies installed from the repository with
# install-rebuild-patched-packages.sh, never the repository itself, which your user can change.
#
# The build itself runs unprivileged, see Building below.
#
# Except with --prepare, the script reads the installed patches. Run from the repository, it also reports each
# installed copy that differs from the repository, so that a change made there and not yet installed does not go
# unnoticed.
#
#
# Building
# --------
# Packages are built with sbuild in its unshare mode, which needs no root: as the unprivileged sbuild system user
# the sbuild package creates, in a throwaway chroot unpacked from a tarball, without network access unless the
# package's sbuild-options enable it. The build dependencies are installed only inside that chroot, so nothing is
# installed on the system for a build, and the package's own build scripts and test suite can change neither the
# system nor anything outside the chroot. Root only fetches the source, applies the patches and publishes the result,
# none of which runs code from the package.
#
# Each package is rebuilt in a subshell of its own. A failed rebuild is reported like any failure and makes the run
# exit with a failure, but the packages after it are still rebuilt, and the index of the local repository is still
# regenerated for the packages rebuilt.
#
# Builds run in /tmp, a tmpfs, both the work directory and sbuild's chroot. The source package is built in the work
# directory and the unpacked source removed before sbuild starts, so that the build holds only sbuild's own copy of
# the source. A Firefox build still needs about 40 GiB there at its peak, which /tmp, half of the memory, has only on
# a machine with more than 80 GiB of it. Its files come close to systemd's default tmpfs limit on their number,
# which install-rebuild-patched-packages.sh raises with systemd/tmp.mount.d/50-nr-inodes.conf.
#
# The chroot tarball is created with mmdebstrap from the system's own Ubuntu sources, so it follows the same
# mirror, release and pockets, and it is created again once it is older than a week. A package with a build-release
# file is built in a chroot of that release instead, created from the same sources with that release's suites. sbuild also updates the
# chroot before every build. It is kept in /var/cache/patched-packages, owned by the build user, which
# install-rebuild-patched-packages.sh gives the subordinate ids unshare mode needs.
#
# The work directory is removed at the end of every run. When a build fails, its full log is kept as
# /var/log/patched-packages/<source-package>.failed.build, readable by everyone, and the failure report names it.
# The next successful build of that package removes it.
#
#
# Adding a package
# ----------------
# Create patches/<source-package>/ containing the patch files and a "series" file naming them in the order they
# apply. The directory name has to be the source package name, which apt-get source expects. Optionally
# add a "build-options" file whose contents are used as DEB_BUILD_OPTIONS. Do not put nocheck there: the tests
# catch a stale patch. Parallelism does not belong there either, it is passed as -j from BUILD_JOBS.
# A README in that directory is a good place to record what the patch does and what to re-check after a version
# bump. Then install the patches with install-rebuild-patched-packages.sh, and add the package to the matrix of the
# build job in .gitlab-ci.yml, or of build_large for a package which needs a larger runner.
#
# The patches in series are applied with quilt by dpkg-source, which allows them to change only the upstream source.
# A quilt patch which changes debian/ is refused here, because dpkg-source treats it as already applied when it
# builds the source package and fails with a misleading message. Changes to the packaging itself go into
# patches listed in a "debian-series" file instead. Those are applied directly to the unpacked source, before the
# quilt patches and without fuzz, and may change nothing outside debian/. A native source package, 3.0 (native), has
# no patch system, so its patches in series are applied directly too, without fuzz, and the source package built from
# the tree contains them.
#
# A few more optional files cover packages which do not come from the Ubuntu archive or which build differently:
#
#   source-from          a substring of the URL of the repository the source has to come from, for example
#                        ppa.launchpadcontent.net/mozillateam/ppa. The repository has to offer deb-src, which this
#                        script does not enable for it (see ensure_deb_src). Without the file, the highest version
#                        any deb-src entry offers is rebuilt, which in practice is Ubuntu's.
#   source-git           the URL of a git repository the source comes from instead of apt, for software which
#                        publishes no source package, like FastFlowLM. Its newest tag named like a version, 1.2.3 or
#                        v1.2.3, is rebuilt, cloned with its submodules, and the version is the tag's without the v.
#                        The repository has to carry its own debian/, for a source package named like the patch
#                        directory, and when it has no debian/changelog, one is written for that version. A tag which
#                        moved to another commit since its version was built is refused.
#   extra-repositories   repositories added to the build chroot, for build dependencies the Ubuntu archive does not
#                        have, one per line as "<key file> deb <URL> <suite> <components>", with the key file in
#                        the same directory.
#   sbuild-options       further sbuild options, one per line, like --enable-network for a build which downloads what
#                        it needs.
#   build-release        the codename of the Ubuntu release to build in, like noble, instead of the system's own. The
#                        package is built in a chroot of that release, which is created and kept like the one of the
#                        system's release, from the same mirror and pockets, and runs on the system's release as the
#                        builds of a PPA copied from an older release do. extra-repositories then names that release.
#
# A patch that applies is not a patch that works, and the build itself shows whether it works. Two things catch a patch
# that has gone stale, and neither needs any machinery here:
#
#   the build fails   a patch needing fuzz is refused, and a hunk that landed somewhere plausible but wrong will not
#                     compile.
#   the tests fail    a patch should add tests for its own behaviour to the package's test suite, which then run
#                     during the build like any other. The tests catch a patch that still applies, still compiles,
#                     and has been made inert by a change elsewhere.
#
#
# Prerequisites, installed by hand rather than by this script
# ------------------------------------------------------------
#   (deb-src is not listed here any more. A build enables it on the Ubuntu sources itself and runs apt update,
#    because ubuntu-pro-client rewrites its sources without it and a manual fix does not survive that.)
#   a mail transport  cron mails output through it. Without one, failures still reach syslog, but no mail is
#                     sent. Set MAILTO in /etc/anacrontab, which runs cron.daily, to choose the recipient.
#   devscripts        provides dch, used to append the local version suffix.
#   sbuild, mmdebstrap and uidmap
#                     build in a throwaway chroot as an unprivileged user, see Building above.
#   git               clones the source of a package with a source-git file.
#
#
# Versioning
# ----------
# The rebuild carries a local suffix, so 0.84.0-2 becomes 0.84.0-2+patched1. That sorts above the Ubuntu version
# it was built from and below Ubuntu's next revision, so a new Ubuntu release registers as "newer upstream" here
# and triggers a rebuild rather than being masked forever by the pin. Rebuilding the same
# Ubuntu version again, because its patches changed or with --force, counts the suffix up to +patched2 and so on,
# so that apt sees the new build as an upgrade too.
#
# Patch changes are noticed through a fingerprint of everything a build reads from patches/<source-package>/: both
# series files, the patches they list, the optional files above and the keys extra-repositories names, recorded with
# every build. Text which does not change the build is left out of it: the README, comments in the series files and
# in the optional files except build-options, and the header of each patch, the description before its first diff.
# Editing only documentation, like the description or the Forwarded field of a patch, therefore does not cause a
# rebuild.
#
#
# Unattended upgrades
# -------------------
# install-rebuild-patched-packages.sh lets unattended-upgrades install from the local repository, and it has to. For
# a repository it may not install from, unattended-upgrades falls back to the newest version in one it may, which for
# a patched package is the unpatched build the rebuild replaces.
#
# A rebuild is still installed unattended only when unattended-upgrades would install the version it was rebuilt
# from by itself: a version from Ubuntu's release or security pockets, or from a PPA lockdown-apt-sources.sh allows.
# Every other package in the local repository is held, so that the next apt upgrade installs it instead: a rebuild of
# a version from -updates, a package fetch-vendor-debs downloads, and any .deb placed there by hand. Only a package
# this script built and recorded counts as a rebuild, whatever the version of another one looks like. A .deb placed
# there by hand is published with --refresh, which holds it before apt sees it in the index. The holds are
# Unattended-Upgrade::Package-Blacklist entries in HOLDS_FILE, which unattended-upgrades turns into pins keeping a
# held package at its installed version, so that it does not install Ubuntu's unpatched build of it either.
#
# The decision is made by the code of unattended-upgrades itself, which this script loads, so it follows the
# configuration unattended-upgrades reads. --build and --refresh write the holds before the index of the local
# repository, so that unattended-upgrades never sees a package before its hold. --status shows the decision for each
# package.
#
#
# Firefox add-ons
# ---------------
# The patched Firefox add-ons of firefox-addons/ are built and installed by configure-gnome-desktop.sh, each from the
# release its directory pins, and Firefox never updates them. --build without package names therefore also asks
# addons.mozilla.org for the current release of each add-on, and when it is not the pinned one, tries the patches on
# it and reports the outcome, with the new pin when they apply, in every run until the pin is updated, see
# firefox-addons/check-addon-release.py. The default mode reports every add-on, a current one too. They are read from
# the root-owned copy of firefox-addons/ in /usr/local/share/patched-firefox-addons, which
# install-rebuild-patched-packages.sh installs.

set -euo pipefail

SCRIPT=$(readlink -f "$0")
REPO_DIR=$(dirname "$SCRIPT")
PATCH_DIR=/usr/local/share/patched-packages
ADDON_DIR=/usr/local/share/patched-firefox-addons
INSTALLED_SCRIPT=/usr/local/bin/rebuild-patched-packages
CRON_JOB=/etc/cron.daily/rebuild-patched-packages
LOCAL_REPO=/usr/local/lib/debs
STATE_DIR=/var/lib/patched-packages
LOG_DIR=/var/log/patched-packages
LOCK_FILE=/run/rebuild-patched-packages.lock
HOLDS_FILE=/etc/apt/apt.conf.d/53unattended-upgrades-local-holds
SOURCES_DIR=/etc/apt/sources.list.d
BUILD_USER=sbuild
BUILD_ROOT=/tmp
CODENAME=$(. /etc/os-release && echo "$VERSION_CODENAME")
CHROOT_DIR=/var/cache/patched-packages
ARCH=$(dpkg --print-architecture)
CHROOT_MAX_AGE_DAYS=7
VERSION_SUFFIX=+patched
# Parallelism has to be passed as -j. Setting parallel= in DEB_BUILD_OPTIONS does not survive, because
# dpkg-buildpackage rewrites that variable from its own -j handling, and debhelper then falls back to ninja -j1.
BUILD_JOBS=$(nproc 2>/dev/null || echo 1)

# Commands the rebuild needs, each with the package providing it. Everything missing is reported in one go, so a
# failure mail names the whole install rather than the first thing noticed.
REQUIRED_COMMANDS="apt-get:apt apt-cache:apt patch:patch gzip:gzip dpkg-deb:dpkg dpkg-scanpackages:dpkg-dev
                   dpkg-source:dpkg-dev dch:devscripts sbuild:sbuild mmdebstrap:mmdebstrap newuidmap:uidmap
                   zstd:zstd setpriv:util-linux flock:util-linux"

MODE=check
FORCE=no
PACKAGES=()
for arg in "$@"; do
  case "$arg" in
    --build)   MODE=build ;;
    --status)  MODE=status ;;
    --prereqs) MODE=prereqs ;;
    --check)   MODE=check ;;
    --refresh) MODE=refresh ;;
    --force)   FORCE=yes ;;
    --prepare=*) MODE=prepare; PREPARE_DIR=${arg#--prepare=} ;;
    -h|--help) awk 'NR>1 && !/^#/{exit} NR>1{sub(/^# ?/, ""); print}' "$0"; exit 0 ;;
    -*)        echo "unknown option: $arg (try --help)" >&2; exit 2 ;;
    *)         PACKAGES+=("$arg") ;;
  esac
done
if [ "$MODE" = prepare ]; then
  [ -n "$PREPARE_DIR" ] || { echo "--prepare needs a directory, as --prepare=DIR" >&2; exit 2; }
  PATCH_DIR=$REPO_DIR/patches
  [ -d "$PATCH_DIR" ] || { echo "--prepare reads the patches from the repository, but there is no $PATCH_DIR" >&2; exit 2; }
fi
for arg in "${PACKAGES[@]}"; do
  [ -f "$PATCH_DIR/$arg/series" ] || { echo "unknown package: $arg, there is no $PATCH_DIR/$arg/series" >&2; exit 2; }
done

# Failures have to be impossible to miss, because the pin means a stale package is silently kept rather than
# replaced. Syslog is used alongside stderr so that the report survives a missing mail transport.
CLEANUP=""
cleanup() { [ -n "$CLEANUP" ] && rm -rf $CLEANUP; return 0; }
trap cleanup EXIT

fail() {
  echo "rebuild-patched-packages: $*" >&2
  command -v logger >/dev/null && logger -p daemon.err -t rebuild-patched-packages -- "$*" || true
  exit 1
}

# Collect everything standing between the current system and a successful rebuild. Leaves a human readable reason
# per item in PREREQ_REPORT, one or more lines each, and the packages to install in MISSING_PACKAGES, so callers can
# decide whether a given gap is fatal. It must run in the current shell, not in a command substitution, which would
# discard both. Only cheap checks belong here, since this runs in every mode.
PREREQ_REPORT=""
MISSING_PACKAGES=""
prereq() { PREREQ_REPORT=${PREREQ_REPORT:+$PREREQ_REPORT$'\n'}$1; }
check_prereqs() {
  PREREQ_REPORT=""
  MISSING_PACKAGES=""
  local entry cmd pkg

  local required=$REQUIRED_COMMANDS
  compgen -G "$PATCH_DIR/*/source-git" >/dev/null && required="$required git:git"
  for entry in $required; do
    cmd=${entry%%:*}; pkg=${entry##*:}
    command -v "$cmd" >/dev/null 2>&1 && continue
    prereq "  missing command $cmd, provided by the $pkg package"
    case " $MISSING_PACKAGES " in *" $pkg "*) ;; *) MISSING_PACKAGES="$MISSING_PACKAGES $pkg" ;; esac
  done

  # apt-get source reads the source indexes. Deliberately only reported, never fixed here: editing apt
  # sources is the business of whoever installs this, not of a job that runs unattended every night.
  local targets
  targets=$(apt-get indextargets --format '$(CREATED_BY)' 2>/dev/null || true)
  if ! grep -qx Sources <<<"$targets"; then
    prereq "  deb-src is not enabled, so apt-get source cannot fetch anything"
    prereq "      in deb822 format that is a Types: edit, so Types: deb becomes Types: deb deb-src"
    prereq "      in /etc/apt/sources.list.d/ubuntu.sources, followed by apt update"
  fi

  # Not fatal. Failures still reach syslog, they just will not reach an inbox.
  if ! command -v sendmail >/dev/null 2>&1 && [ ! -x /usr/sbin/sendmail ]; then
    prereq "  no mail transport, so cron cannot mail anything and failures reach syslog only"
    prereq "      install one, for example nullmailer, which relays through a mail server and queues mail while offline,"
    prereq "      and assign MAILTO in /etc/anacrontab to choose the recipient, since anacron runs cron.daily"
  fi

  [ -d "$LOCAL_REPO" ] || prereq "  local repository $LOCAL_REPO does not exist"
  [ -d "$PATCH_DIR" ] || prereq "  patch directory $PATCH_DIR does not exist, install it with install-rebuild-patched-packages.sh"
  if ! getent passwd "$BUILD_USER" >/dev/null; then
    prereq "  build user $BUILD_USER does not exist, it comes with the sbuild package"
  elif ! grep -q "^$BUILD_USER:" /etc/subuid || ! grep -q "^$BUILD_USER:" /etc/subgid; then
    prereq "  build user $BUILD_USER has no subordinate ids, add them with install-rebuild-patched-packages.sh"
  fi
  [ -r "$SOURCES_DIR/ubuntu.sources" ] || prereq "  $SOURCES_DIR/ubuntu.sources does not exist, so no build chroot can be made"
  return 0
}

# Reports each installed copy that differs from the repository this runs from. Prints nothing when run as an
# installed copy, which has no repository next to it.
report_install_drift() {
  [ -d "$REPO_DIR/patches" ] || return 0
  cmp -s "$SCRIPT" "$INSTALLED_SCRIPT" || echo "  $INSTALLED_SCRIPT differs from $SCRIPT"
  diff -rq "$REPO_DIR/patches" "$PATCH_DIR" >/dev/null 2>&1 || echo "  $PATCH_DIR differs from $REPO_DIR/patches"
  diff -rq "$REPO_DIR/firefox-addons" "$ADDON_DIR" >/dev/null 2>&1 \
    || echo "  $ADDON_DIR differs from $REPO_DIR/firefox-addons"
  cmp -s "$REPO_DIR/cron.daily/rebuild-patched-packages" "$CRON_JOB" \
    || echo "  $CRON_JOB differs from $REPO_DIR/cron.daily/rebuild-patched-packages"
  return 0
}

# Reports each patched Firefox add-on of ADDON_DIR for which addons.mozilla.org offers another release than the one
# its directory pins, and whether the patches apply to that release, see firefox-addons/check-addon-release.py. With
# "build", as in the daily run, a failed query is an error. Otherwise every add-on is reported, a current one too.
report_addon_releases() {
  local mode=$1 dir name out check=$ADDON_DIR/check-addon-release.py
  [ -d "$ADDON_DIR" ] || return 0
  for dir in "$ADDON_DIR"/*/; do
    [ -f "$dir/release" ] || continue
    name=$(basename "$dir")
    if [ "$mode" = build ]; then
      if ! out=$(python3 -I "$check" "$dir" 2>&1); then
        error "Firefox add-on $name: $out"
        continue
      fi
    elif ! out=$(python3 -I "$check" "$dir" 2>&1); then
      echo "Firefox add-on $name: $out"
      continue
    else
      out=${out:-"Firefox add-on $name: $(awk '$1 == "version" {print $2}' "$dir/release"), the pinned release, is current"}
    fi
    [ -z "$out" ] || echo "$out"
  done
  return 0
}

# Every Ubuntu source has to offer deb-src, or a rebuild cannot fetch the source it rebuilds. Enabling it once by
# hand is not enough: ubuntu-pro-client rewrites its own sources whenever it runs, writing them without deb-src,
# while the Ubuntu Pro pins place those sources above the archive. A security update could then be installed and
# never rebuilt. The sources are therefore checked on every run, and corrected during a build.
#
# Only Ubuntu origins are touched. A third party repository may publish no source at all, and asking apt for an
# index that does not exist turns every later apt update into an error.
ensure_deb_src() {
  local mode=$1 report
  report=$(python3 - "$SOURCES_DIR" "$mode" <<'PY'
import glob, os, sys

sources_dir, mode = sys.argv[1], sys.argv[2]

for path in sorted(glob.glob(os.path.join(sources_dir, "*.sources"))):
    with open(path) as handle:
        text = handle.read()

    # A deb822 file holds several stanzas and only the Ubuntu ones should gain deb-src, so each is judged alone.
    stanzas = text.split("\n\n")
    changed = False
    for i, stanza in enumerate(stanzas):
        lines = stanza.splitlines()
        uris = [l for l in lines if l.lower().startswith("uris:")]
        types = [l for l in lines if l.lower().startswith("types:")]
        if not uris or not types or ".ubuntu.com" not in uris[0] or "deb-src" in types[0]:
            continue
        lines[lines.index(types[0])] = types[0].rstrip() + " deb-src"
        stanzas[i] = "\n".join(lines)
        changed = True

    if not changed:
        continue
    if mode == "apply":
        # .bak is one of the suffixes apt is configured to ignore silently, so the backup can sit next to
        # the original without apt complaining about it on every run.
        os.replace(path, path + ".bak")
        with open(path, "w") as handle:
            handle.write("\n\n".join(stanzas))
        print("  enabled deb-src in %s, previous kept alongside as .bak" % path)
    else:
        print("  would enable deb-src in %s" % path)
PY
) || fail "could not inspect the apt sources for deb-src"

  [ -z "$report" ] && return 0
  echo "$report"
  [ "$mode" = apply ] && { apt-get update -qq || fail "apt-get update failed after enabling deb-src"; }
  return 0
}

# Loud but not fatal. Used where continuing is still better than stopping, but silence would not be.
warn() {
  echo "rebuild-patched-packages: $*" >&2
  command -v logger >/dev/null && logger -p daemon.warning -t rebuild-patched-packages -- "$*" || true
  return 0
}

# Reported like fail, but the run continues and exits with a failure only at its end. Used where the remaining work
# does not depend on the failed step.
FAILED=0
error() {
  echo "rebuild-patched-packages: $*" >&2
  command -v logger >/dev/null && logger -p daemon.err -t rebuild-patched-packages -- "$*" || true
  FAILED=1
  return 0
}

# official_version reads the source indexes, so an update published only as a binary is invisible to it. ESM is
# the case that matters: ubuntu-pro-client writes its sources with Types: deb and no deb-src, while pinning them
# at 510, above the archive. Once ESM starts carrying a package patched here, a security update there would leave
# this script reporting the package as current while the local build stayed behind, which is the one failure the
# whole arrangement exists to prevent. Comparing against the binary versions catches it.
#
# Prints the newer binary version when there is one, nothing otherwise. Local builds are excluded by matching the
# origin rather than by version, since a local build carries the suffix anyway: ubuntu.com, or the repository
# source-from names for a package whose source comes from elsewhere.
unfetchable_update() {
  local src=$1 srcver=$2 from bins bin ver origin best=""
  from=$(source_from "$src")
  bins=$(apt-cache showsrc "$src" 2>/dev/null | awk '/^Binary:/{ $1=""; gsub(/,/," "); print; exit }')
  for bin in $bins; do
    while IFS='|' read -r _ ver origin; do
      ver=${ver// /}
      case "$origin" in *" Sources") continue ;; esac
      if [ -n "$from" ]; then
        case "$origin" in *"$from"*) ;; *) continue ;; esac
      else
        case "$origin" in *ubuntu.com*) ;; *) continue ;; esac
      fi
      dpkg --compare-versions "$ver" gt "$srcver" || continue
      if [ -z "$best" ] || dpkg --compare-versions "$ver" gt "$best"; then
        # A binary package can move to another source package, as gtk-update-icon-cache moved from gtk+3.0 to
        # gtk4, and its newer version from there says nothing about this source.
        [ "$(binary_source "$bin" "$ver")" = "$src" ] || continue
        best=$ver
      fi
    done < <(apt-cache madison "$bin" 2>/dev/null)
  done
  [ -n "$best" ] && echo "$best"
  return 0
}

# The source package a version of a binary package is built from. The Source field names it when it differs from
# the binary package's own name.
binary_source() {
  local name
  name=$(apt-cache show "$1=$2" 2>/dev/null | awk '/^$/{ exit } /^Source:/{ print $2; exit }')
  echo "${name:-$1}"
}

# The source package names of everything with a patch directory.
patched_packages() {
  local d
  for d in "$PATCH_DIR"/*/; do
    [ -d "$d" ] || continue
    basename "$d"
  done
}

# The packages this run is about: the ones named on the command line, or else every package with a patch directory.
selected_packages() {
  if [ "${#PACKAGES[@]}" -gt 0 ]; then
    printf '%s\n' "${PACKAGES[@]}"
  else
    patched_packages
  fi
}

# An optional per-package setting from patches/<source-package>/, one entry per line, without comments and blank
# lines. Prints nothing when the file does not exist.
package_setting() {
  local file=$PATCH_DIR/$1/$2
  [ -r "$file" ] || return 0
  grep -vE '^[[:space:]]*(#|$)' "$file" || true
}

# The substring of the repository URL a package's source has to come from, or nothing for the default.
source_from() {
  package_setting "$1" source-from | head -1
}

# The URL of the git repository a package's source comes from instead of apt, or nothing.
source_git() {
  package_setting "$1" source-git | head -1
}

# The codename of the Ubuntu release a package is built in, its build-release or the system's own.
build_release() {
  local release
  release=$(package_setting "$1" build-release | head -1)
  release=${release:-$CODENAME}
  case "$release" in
    *[!a-z]*) fail "$1: build-release \"$release\" is not the codename of an Ubuntu release" ;;
  esac
  echo "$release"
}

# The chroot tarball the builds of a release run in.
chroot_tarball() {
  echo "$CHROOT_DIR/$1-$ARCH.tar.zst"
}

# What to check when official_version finds no version of a package, for the messages saying so.
no_version_hint() {
  local git
  git=$(source_git "$1")
  if [ -n "$git" ]; then
    echo "can $git be reached, and does it have a tag named like a version?"
  else
    echo "is deb-src enabled for its repository?"
  fi
}

# The version currently offered for a source package: for a package with a source-git file the newest tag of that
# repository named like a version, without its v, and else from the repository source-from names, or from every
# deb-src entry. Versions carrying our suffix are left out, so that our own rebuild is never mistaken for the
# upstream version and cannot suppress a rebuild. Prints nothing when no version is offered or the repository cannot
# be reached.
official_version() {
  local from git
  git=$(source_git "$1")
  if [ -n "$git" ]; then
    git ls-remote --tags --refs "$git" 2>/dev/null \
      | sed -n 's|^[0-9a-f]*[[:space:]]*refs/tags/v\{0,1\}\([0-9][0-9.]*\)$|\1|p' \
      | grep -E '^[0-9]+(\.[0-9]+)*$' \
      | sort -V | tail -1 || true
    return 0
  fi
  from=$(source_from "$1")
  if [ -n "$from" ]; then
    # madison lists the source package's versions as lines ending in "Sources", each naming its repository URL.
    apt-cache madison "$1" 2>/dev/null \
      | awk -F'|' -v from="$from" '$3 ~ / Sources$/ && index($3, from) { gsub(/ /, "", $2); print $2 }' \
      | grep -v "$VERSION_SUFFIX" \
      | sort -V | tail -1 || true
    return 0
  fi
  apt-cache showsrc "$1" 2>/dev/null \
    | awk '/^Package:/{p=$2} /^Version:/{v=$2} /^$/{if (p && v) print v; p=v=""} END{if (p && v) print v}' \
    | grep -v "$VERSION_SUFFIX" \
    | sort -V | tail -1 || true
}

# The official version the last successful build was made from, or empty if this package has never been built.
built_version() {
  cat "$STATE_DIR/$1.built" 2>/dev/null || true
}

# A patch without its header: the lines from its first "diff" line, or from its first "---" line directly followed by
# a "+++" line, to its end. A patch in which neither is found is printed whole.
patch_body() {
  # awk exits with 1 when it finds no start of a diff, and then it has printed nothing.
  awk '
    found { print; next }
    /^diff / { found = 1; print; next }
    /^\+\+\+ / && previous ~ /^--- / { found = 1; print previous; print; next }
    { previous = $0 }
    END { if (!found) exit 1 }
  ' "$1" || cat "$1"
}

# A fingerprint of the files a build reads from patches/<source-package>/: the patches both series files list, in order
# and without their headers, the optional settings, and the keys extra-repositories names. Comment and empty lines are
# left out of the series files and of the optional settings read line by line. build-options is read whole.
patches_digest() {
  local src=$1 dir=$PATCH_DIR/$1 p f line
  {
    while read -r p; do
      [ -n "$p" ] || continue
      case "$p" in \#*) continue ;; esac
      echo "=== $p"
      patch_body "$dir/$p" 2>/dev/null || true
    done < "$dir/series"
    while read -r p; do
      echo "=== debian-series $p"
      patch_body "$dir/$p" 2>/dev/null || true
    done < <(package_setting "$src" debian-series)
    if [ -r "$dir/build-options" ]; then
      echo "=== build-options"
      cat "$dir/build-options"
    fi
    for f in debian-series source-from source-git extra-repositories sbuild-options build-release; do
      if [ -r "$dir/$f" ]; then
        echo "=== $f"
        package_setting "$src" "$f"
      fi
    done
    while read -r line; do
      echo "=== key ${line%% *}"
      cat "$dir/${line%% *}" 2>/dev/null || true
    done < <(package_setting "$src" extra-repositories)
  } | sha256sum | cut -d' ' -f1
}

# The fingerprint of the patches the last successful build was made with, or empty if none was recorded.
built_digest() {
  cat "$STATE_DIR/$1.patches" 2>/dev/null || true
}

# Prints the reason a package has to be rebuilt, or nothing when it is current. --force is not considered here,
# callers add it.
rebuild_reason() {
  local src=$1 off=$2 blt=$3 was
  if [ -z "$blt" ]; then
    echo "never built"
  elif [ "$off" != "$blt" ]; then
    echo "the source moved from $blt to $off"
  else
    was=$(built_digest "$src")
    if [ -z "$was" ]; then
      echo "no record of the patches it was built with"
    elif [ "$(patches_digest "$src")" != "$was" ]; then
      echo "patches changed since it was built"
    fi
  fi
  return 0
}

# The highest local build number of an Ubuntu version among the packages in the local repository, or 0 when there
# is none. 0.84.0-2+patched3 has build number 3.
last_build_number() {
  local src=$1 version=$2 f name ver n best=0
  for f in "$LOCAL_REPO"/*.deb; do
    [ -e "$f" ] || continue
    # The Source field is left out when it equals the binary package name, and may carry a version after a space.
    name=$(dpkg-deb -f "$f" Source 2>/dev/null | cut -d' ' -f1)
    [ -n "$name" ] || name=$(dpkg-deb -f "$f" Package 2>/dev/null)
    [ "$name" = "$src" ] || continue
    ver=$(dpkg-deb -f "$f" Version 2>/dev/null) || continue
    n=${ver#"$version$VERSION_SUFFIX"}
    if [ "$n" != "$ver" ] && [[ $n =~ ^[0-9]+$ ]] && [ "$n" -gt "$best" ]; then
      best=$n
    fi
  done
  echo "$best"
}

# The paths a patch changes, relative to the source tree as patch -p1 sees them, one per line. Only a "---" line
# directly followed by a "+++" line is a file header: a removed line whose content starts with "--" also begins
# with "---". /dev/null, which stands in for a created or deleted file, is left out.
patch_paths() {
  awk '
    function strip(line) {
      line = substr(line, 5)
      sub(/\t.*/, "", line)
      if (line == "/dev/null") return ""
      sub(/^[^\/]*\//, "", line)
      return line
    }
    /^\+\+\+ / && previous ~ /^--- / {
      old = strip(previous); new = strip($0)
      if (old != "") print old
      if (new != "") print new
    }
    { previous = $0 }
  ' "$1" | sort -u
}

# Add our patches to the package's own series and let dpkg-source apply them, exactly as the build does.
# Running it here, before the build dependencies are installed, means a broken patch is reported in seconds
# instead of after a long dependency install.
#
# dpkg-source applies with patch -t -F 0, so a patch needing any fuzz is refused. dpkg-source --before-build reports
# no refusal, though: it applies nothing when the first patch does not apply, so the patches listed as applied
# afterwards are checked, and the first missing one is reported with the output of patch.
#
# The patches in debian-series are applied first, directly and also without fuzz, since they change the packaging,
# which quilt cannot. Each patch is checked to stay on its side: a quilt patch may not touch debian/, and a packaging
# patch may touch nothing else.
stage_patches() {
  local src=$1 tree=$2 p out path
  while read -r p; do
    [ -r "$PATCH_DIR/$src/$p" ] || fail "$src: debian-series lists $p but the file is missing"
    while read -r path; do
      case "$path" in
        debian/*) ;;
        *) fail "$src: $p in debian-series changes $path, which is outside debian/, so it belongs in series" ;;
      esac
    done < <(patch_paths "$PATCH_DIR/$src/$p")
    out=$(patch --batch --forward -p1 -F 0 --no-backup-if-mismatch -d "$tree" -i "$PATCH_DIR/$src/$p" 2>&1) || {
      printf '%s\n' "$out" >&2
      fail "$src: $p from debian-series does not apply, rebuild skipped and the installed version left alone"
    }
  done < <(package_setting "$src" debian-series)

  # dpkg-source applies no patches to a native source package, so its patches are applied here, without fuzz.
  local native=false
  if [ "$(cat "$tree/debian/source/format" 2>/dev/null)" = "3.0 (native)" ]; then
    native=true
  else
    mkdir -p "$tree/debian/patches"
    touch "$tree/debian/patches/series"
  fi

  while read -r p; do
    [ -n "$p" ] || continue
    case "$p" in \#*) continue ;; esac
    [ -r "$PATCH_DIR/$src/$p" ] || fail "$src: series lists $p but the file is missing"
    while read -r path; do
      case "$path" in
        debian/*) fail "$src: $p in series changes $path, so it belongs in debian-series" ;;
      esac
    done < <(patch_paths "$PATCH_DIR/$src/$p")
    if $native; then
      out=$(patch --batch --forward -p1 -F 0 --no-backup-if-mismatch -d "$tree" -i "$PATCH_DIR/$src/$p" 2>&1) || {
        printf '%s\n' "$out" >&2
        fail "$src: $p does not apply, rebuild skipped and the installed version left alone"
      }
    else
      cp "$PATCH_DIR/$src/$p" "$tree/debian/patches/$p"
      echo "$p" >> "$tree/debian/patches/series"
    fi
  done < "$PATCH_DIR/$src/series"

  out=$( cd "$tree" && dpkg-source --before-build . 2>&1 ) || {
    printf '%s\n' "$out" >&2
    fail "$src: patches do not apply, rebuild skipped and the installed version left alone"
  }

  # dpkg-source --before-build first checks whether the next patch not yet applied applies, and when it does not, it
  # applies no patch at all and still succeeds. So every patch of ours has to be listed as applied.
  $native && return
  while read -r p; do
    [ -n "$p" ] || continue
    case "$p" in \#*) continue ;; esac
    grep -qxF "$p" "$tree/.pc/applied-patches" 2>/dev/null && continue
    patch --dry-run --batch --forward -p1 -F 0 -d "$tree" -i "$PATCH_DIR/$src/$p" >&2 || true
    fail "$src: $p does not apply, rebuild skipped and the installed version left alone"
  done < "$PATCH_DIR/$src/series"
}

# Fetches the source of a version of a source package into an empty directory and applies its patches there, see
# stage_patches. Leaves the path of the unpacked source tree in TREE, and for a package with a source-git file the
# commit it was cloned at in SOURCE_COMMIT.
TREE=""
SOURCE_COMMIT=""
fetch_patched_source() {
  local src=$1 version=$2 dir=$3
  if [ -n "$(source_git "$src")" ]; then
    clone_source "$src" "$version" "$dir"
  else
    # Launchpad's file server, which serves the PPAs, answers some requests with 503 Service Unavailable when it is
    # loaded, and apt gives up on a file after 3 attempts by default, so apt tries up to 10 times, waiting longer
    # before each attempt.
    local output
    output=$(cd "$dir" && apt-get source -o Acquire::Retries=10 --only-source "$src=$version" 2>&1) || {
      printf '%s\n' "$output" | tail -n 5 >&2
      fail "$src: apt-get source failed for $version"
    }

    TREE=$(find "$dir" -maxdepth 1 -mindepth 1 -type d | head -1)
    [ -n "$TREE" ] || fail "$src: apt-get source produced no source tree"
  fi

  stage_patches "$src" "$TREE"
}

# Clones the tag of a version of the repository a package's source-git file names, with its submodules, into
# DIR/<source-package>, and leaves the path in TREE and the commit in SOURCE_COMMIT. Git runs no code of the
# repository while cloning. The tree is named without the version, which dch would otherwise rename.
clone_source() {
  local src=$1 version=$2 dir=$3 git tag was name email
  git=$(source_git "$src")
  tag=$(git ls-remote --tags --refs "$git" "v$version" "$version" 2>/dev/null | head -1 | sed 's|.*refs/tags/||')
  [ -n "$tag" ] || fail "$src: $git has no tag v$version or $version"
  TREE=$dir/$src
  git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$tag" --recurse-submodules \
    --shallow-submodules "$git" "$TREE" >/dev/null 2>&1 \
    || fail "$src: cloning $tag of $git failed"
  SOURCE_COMMIT=$(git -C "$TREE" rev-parse HEAD) || fail "$src: cannot read the commit of $tag"

  # A tag which moved means the same version now names other code, which is refused rather than built unnoticed.
  was=$(cat "$STATE_DIR/$src.commit" 2>/dev/null || true)
  if [ "$(built_version "$src")" = "$version" ] && [ -n "$was" ] && [ "$was" != "$SOURCE_COMMIT" ]; then
    fail "$src: tag $tag of $git moved from commit $was, which $version was built from, to $SOURCE_COMMIT"
  fi

  # The source package carries no repository, and dpkg-source would leave .git out of it anyway.
  find "$TREE" -name .git -prune -exec rm -rf {} +

  name=$(awk '/^Source:/ { print $2; exit }' "$TREE/debian/control" 2>/dev/null || true)
  [ "$name" = "$src" ] || fail "$src: debian/control of $tag names the source package \"$name\" instead"
  if [ ! -e "$TREE/debian/changelog" ]; then
    email=${DEBEMAIL:-root@$(hostname -f 2>/dev/null || hostname)}
    printf '%s (%s) %s; urgency=medium\n\n  * Release %s of %s.\n\n -- %s <%s>  %s\n' "$src" "$version" "$CODENAME" \
      "$tag" "$git" "${DEBFULLNAME:-Local patched build}" "$email" "$(date -R)" > "$TREE/debian/changelog"
  fi
}

# Drop any older build of the binary packages we just produced, so the local repository holds one version of each
# rather than growing without bound. Only names we actually rebuilt are touched.
prune_old_debs() {
  local new=$1 f name
  for f in "$LOCAL_REPO"/*.deb; do
    [ -e "$f" ] || continue
    name=$(dpkg-deb -f "$f" Package 2>/dev/null) || continue
    if grep -qxF "$name" "$new" && ! grep -qxF "$f" "$new.files"; then
      rm -f "$f"
    fi
  done
}

# Runs a command as the unprivileged build user in a clean environment. Builds and test suites expect a writable
# home, so it is given one inside the work directory. no_new_privs is not set, because unshare mode relies on the
# setuid newuidmap and newgidmap to map the chroot's users onto the build user's subordinate ids.
as_builder() {
  local work=$1
  shift
  # The descriptor of the lock --build holds is closed for the command, so that a process the build leaves behind
  # cannot keep later runs waiting.
  setpriv --reuid="$BUILD_USER" --regid="$BUILD_USER" --init-groups --inh-caps=-all \
    env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME="$work/home" LANG=C.UTF-8 "$@" 9>&-
}

# Creates the chroot tarball the builds of a release run in when there is none or it is older than
# CHROOT_MAX_AGE_DAYS. It is written under a temporary name and renamed into place, so an interrupted run never leaves
# a partial tarball. The chroot of another release than the system's is created from the system's Ubuntu sources with
# that release's suites, like resolute-updates becoming noble-updates.
ensure_chroot() {
  local work=$1 release=$2 tarball sources
  tarball=$(chroot_tarball "$release")
  install -d -o "$BUILD_USER" -g "$BUILD_USER" -m 755 "$CHROOT_DIR"
  if [ -f "$tarball" ] && [ -z "$(find "$tarball" -mtime +"$CHROOT_MAX_AGE_DAYS")" ]; then
    return 0
  fi
  sources=$SOURCES_DIR/ubuntu.sources
  if [ "$release" != "$CODENAME" ]; then
    sources=$work/ubuntu-$release.sources
    sed -E "/^Suites:/s/(^|[[:space:]])$CODENAME(-[a-z]+)?/\1$release\2/g" "$SOURCES_DIR/ubuntu.sources" > "$sources"
    chown "$BUILD_USER:$BUILD_USER" "$sources"
  fi
  as_builder "$work" mmdebstrap --mode=unshare --variant=buildd "$release" "$tarball.new.tar.zst" \
    "$sources" >"$work/mmdebstrap.log" 2>&1 \
    || { tail -20 "$work/mmdebstrap.log" >&2; fail "could not create the build chroot $tarball"; }
  as_builder "$work" mv "$tarball.new.tar.zst" "$tarball"
}

rebuild() {
  local src=$1 version=$2 reason=$3
  local work digest local_version
  digest=$(patches_digest "$src")
  local_version=$version$VERSION_SUFFIX$(( $(last_build_number "$src" "$version") + 1 ))
  work=$(mktemp -d "$BUILD_ROOT/rebuild-$src.XXXXXX")
  CLEANUP="$CLEANUP $work"
  # Nothing else is printed until the build ends, which for a large package is an hour later.
  echo "$src: rebuilding $version as $local_version ($reason) in $work"

  fetch_patched_source "$src" "$version" "$work"
  local tree=$TREE commit=$SOURCE_COMMIT

  local opts="" email status=0 release
  [ -r "$PATCH_DIR/$src/build-options" ] && opts=$(cat "$PATCH_DIR/$src/build-options")
  release=$(build_release "$src")
  email=${DEBEMAIL:-root@$(hostname -f 2>/dev/null || hostname)}

  # Extra repositories and their keys, then further sbuild options. Key files are named relative to the package's
  # patch directory, so a line cannot point sbuild at a key elsewhere on the system.
  local extra=() line key
  while read -r line; do
    key=${line%% *}
    case "$key" in
      */*|"$line") fail "$src: extra-repositories line \"$line\" has to start with a key file name in $PATCH_DIR/$src" ;;
    esac
    [ -f "$PATCH_DIR/$src/$key" ] || fail "$src: extra-repositories names the key $key but the file is missing"
    extra+=("--extra-repository=${line#* }" "--extra-repository-key=$PATCH_DIR/$src/$key")
  done < <(package_setting "$src" extra-repositories)
  while read -r line; do
    case "$line" in
      --*) extra+=("$line") ;;
      *) fail "$src: sbuild-options line \"$line\" is not an option" ;;
    esac
  done < <(package_setting "$src" sbuild-options)

  mkdir "$work/home"
  # sbuild would otherwise create a tarball it considers outdated again by itself, with its own default mmdebstrap
  # arguments, which do not follow the system's Ubuntu sources.
  printf '$unshare_mmdebstrap_auto_create = 0;\n1;\n' > "$work/sbuild.conf"
  chown -R "$BUILD_USER:$BUILD_USER" "$work"
  ensure_chroot "$work" "$release"

  # The source package is built here with the same dpkg-source steps sbuild runs on a source tree, so that the tree
  # can be removed before the build. sbuild unpacks the source package again inside its chroot, and without the
  # tree only that copy is in /tmp during the build, which for Firefox is about 5 GiB and half a million files less.
  # The .dsc is named after the version without its epoch. dch keeps the name of the tree, which it would rename for a
  # native package, whose upstream version the suffix changes.
  local dsc=$work/${src}_${local_version#*:}.dsc
  ( cd "$tree" \
      && as_builder "$work" DEBEMAIL="$email" DEBFULLNAME="${DEBFULLNAME:-Local patched build}" \
           dch --preserve --newversion "$local_version" "Rebuilt with local patches from $PATCH_DIR/$src." \
      && as_builder "$work" dpkg-source --before-build . \
      && as_builder "$work" dpkg-source -b . \
      && as_builder "$work" dpkg-source --after-build . \
      && cd "$work" \
      && rm -rf "$tree" \
      && as_builder "$work" SBUILD_CONFIG="$work/sbuild.conf" DEB_BUILD_OPTIONS="$opts" \
           sbuild --chroot-mode=unshare --chroot="$(chroot_tarball "$release")" --dist="$release" --arch-all --arch-any \
             --apt-update --apt-distupgrade --no-run-lintian --no-run-piuparts --no-run-autopkgtest \
             --jobs="$BUILD_JOBS" --build-dir="$work" "${extra[@]}" "$dsc" \
  ) >"$work/build.log" 2>&1 || status=$?

  # A test suite can start processes, such as a daemon, which would otherwise outlive the build.
  pkill -KILL -u "$BUILD_USER" 2>/dev/null || true

  if [ "$status" -ne 0 ]; then
    # sbuild writes the full build log to its own file in the work directory, and build.log only holds its output.
    # That directory belongs to the build user, so only a regular file is read, never a symlink.
    local log kept=$LOG_DIR/$src.failed.build
    log=$(find "$work" -maxdepth 1 -name '*.build' -type f -printf '%T@ %p\n' | sort -n | tail -1 | cut -d' ' -f2-)
    # The work directory is removed on exit, so the log is copied out of it. nofollow keeps a symlink put there in
    # the meantime from making root copy what it points to.
    mkdir -p "$LOG_DIR"
    dd if="${log:-$work/build.log}" iflag=nofollow status=none > "$kept" \
      || echo "rebuild-patched-packages: $src: could not keep the build log as $kept" >&2
    echo "--- last 40 lines of the build log, all of it in $kept ---" >&2
    tail -40 "$kept" >&2
    fail "$src: build failed for $version, the full build log is $kept"
  fi

  # The work directory belongs to the build user from here on, so only regular files are copied from it. A symlink
  # named like a package would otherwise have root copy whatever it points to into the repository.
  local produced="$work/produced" debs=() f
  : > "$produced"; : > "$produced.files"
  for f in "$work"/*.deb; do
    [ -f "$f" ] && [ ! -L "$f" ] || continue
    debs+=("$f")
    dpkg-deb -f "$f" Package >> "$produced"
    echo "$LOCAL_REPO/$(basename "$f")" >> "$produced.files"
  done
  [ -s "$produced" ] || fail "$src: build produced no .deb files"

  prune_old_debs "$produced"
  cp "${debs[@]}" "$LOCAL_REPO/"

  mkdir -p "$STATE_DIR"
  echo "$version" > "$STATE_DIR/$src.built"
  echo "$digest" > "$STATE_DIR/$src.patches"
  if [ -n "$commit" ]; then
    echo "$commit" > "$STATE_DIR/$src.commit"
  else
    rm -f "$STATE_DIR/$src.commit"
  fi
  rm -f "$LOG_DIR/$src.failed.build"

  echo "$src: rebuilt as $local_version ($reason) with $(wc -l < "$produced") binary package(s)"
  sed 's/^/    /' "$produced"
}

refresh_repo() {
  # Written under a name starting with a dot and renamed into place, so that apt never reads a partial index.
  ( cd "$LOCAL_REPO" && dpkg-scanpackages . /dev/null 2>/dev/null | gzip -9c > .Packages.gz.new \
      && chmod 644 .Packages.gz.new && mv .Packages.gz.new Packages.gz ) \
    || fail "rebuilt packages are not in the index of the local repository yet, failed to regenerate" \
            "$LOCAL_REPO/Packages.gz"
  # A failed update does not undo the index, which apt reads at its next update, so the run continues.
  apt-get update -qq \
    || error "the index of the local repository is regenerated, but apt sees it only after its next successful update"
}

# Decides which packages of the local repository unattended-upgrades may install, see Unattended upgrades above.
# Prints a line for each source package rebuilt there, with tabs between its name, the version it was rebuilt from,
# "unattended" or "held", and the repositories offering that version. With "write" as the argument it also writes
# HOLDS_FILE, replacing it only when its content changes. Prints and writes nothing when unattended-upgrades is not
# installed, and fails when the decision cannot be made.
local_holds() {
  python3 -I -B - "$1" "$LOCAL_REPO" "$VERSION_SUFFIX" "$HOLDS_FILE" "$PATCH_DIR" "$STATE_DIR" <<'PY'
import importlib.machinery, importlib.util, os, re, sys
import apt, apt_inst, apt_pkg

mode, repo, suffix, holds_file, patch_dir, state_dir = sys.argv[1:7]
script = "/usr/bin/unattended-upgrade"
if not os.path.exists(script):
    sys.exit(0)

# unattended-upgrades is a script, but importing it runs none of it, and its own functions decide which origins it
# installs from, so the decision follows its configuration exactly.
loader = importlib.machinery.SourceFileLoader("unattended_upgrade", script)
uu = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(uu)
allowed = uu.get_allowed_origins()
cache = apt.Cache()

rebuilt = {}
held = set()
rebuild_version = re.compile("(.+)" + re.escape(suffix) + "[0-9]+")
for name in sorted(os.listdir(repo)):
    # Files starting with a dot are ones being written, which apt does not see either.
    if name.startswith(".") or not name.endswith(".deb"):
        continue
    control = apt_pkg.TagSection(apt_inst.DebFile(os.path.join(repo, name)).control.extractdata("control").decode())
    name = (control.get("Source") or control["Package"]).split()[0]
    match = rebuild_version.fullmatch(control["Version"])
    # Only a package this script built counts as a rebuild: its source has patches, and it was rebuilt from the
    # version recorded for that source. Any other .deb is held, one placed in the repository by hand too, whatever
    # its version looks like.
    try:
        with open(os.path.join(state_dir, name + ".built")) as file:
            recorded = file.read().strip()
    except FileNotFoundError:
        recorded = None
    if not match or match.group(1) != recorded or not os.path.isfile(os.path.join(patch_dir, name, "series")):
        held.add(control["Package"])
        continue
    source = rebuilt.setdefault(name, {"bases": set(), "packages": set()})
    source["bases"].add(match.group(1))
    source["packages"].add(control["Package"])

lines = []
for source, info in sorted(rebuilt.items()):
    unattended = True
    for base in sorted(info["bases"]):
        # The local repository and the status of dpkg have no site, and unattended-upgrades allows both, so only
        # origins with a site say where the version comes from.
        origins = [o for p in sorted(info["packages"]) if p in cache for v in cache[p].versions if v.version == base
                   for o in v.origins if o.site]
        allowed_base = any(uu.is_allowed_origin(o, allowed) for o in origins)
        unattended = unattended and allowed_base
        where = ", ".join(sorted({"%s (%s)" % (o.archive, o.site) for o in origins})) or "no repository"
        lines.append("\t".join([source, base, "unattended" if allowed_base else "held", where]))
    # The binary packages of a source are upgraded together, so they are held together too.
    if not unattended:
        held |= info["packages"]

if mode == "write":
    # A name in the option is a regular expression matched from the start of a package name, so it ends with $, and
    # the + and . which Debian package names can contain are escaped. apt passes the backslash on as it is.
    entries = "".join('\t"%s$";\n' % re.sub(r"([+.])", r"\\\1", p) for p in sorted(held))
    header = [
        "Written by rebuild-patched-packages, which rewrites it whole, so edits made here are lost.",
        "",
        "The packages of the local repository " + repo + " which unattended-upgrades does not install, so",
        "that the next apt upgrade installs them instead: every package there except the patched rebuilds of",
        "versions which unattended-upgrades would install by itself. See Unattended upgrades in",
        "rebuild-patched-packages.",
    ]
    text = "".join(("// " + line).rstrip() + "\n" for line in header)
    text += "Unattended-Upgrade::Package-Blacklist {\n" + entries + "};\n"
    try:
        with open(holds_file) as file:
            current = file.read()
    except FileNotFoundError:
        current = None
    if text != current:
        # Written outside apt.conf.d, which apt would read a partial file from, and renamed into place.
        directory, name = os.path.split(holds_file)
        temporary = os.path.join(os.path.dirname(directory), "." + name + ".new")
        with open(temporary, "w") as file:
            file.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, holds_file)

print("\n".join(lines))
PY
}

# Prints, for each source package named after the verdicts local_holds printed, whether unattended-upgrades installs
# its rebuild or holds it.
report_holds() {
  local verdicts=$1 src base verdict where
  shift
  while IFS=$'\t' read -r src base verdict where; do
    [[ " $* " == *" $src "* ]] || continue
    if [ "$verdict" = unattended ]; then
      echo "  $src: unattended-upgrades installs it, $base comes from $where"
    else
      echo "  $src: held from unattended-upgrades, $base comes from $where"
    fi
  done <<< "$verdicts"
}

# Waits until no other --build or --refresh runs. Two builds at once would share the build user, the chroot tarball,
# /tmp, the state and the local repository, and each kills every process of the build user after each of its builds,
# so the build of the other too. Waiting before reading which packages are out of date lets a second run see what the
# first one rebuilt. The lock is released when the script exits and its descriptor 9 is closed. The message is
# printed only to a terminal, so that a daily run which waits sends no mail.
wait_for_lock() {
  exec 9>>"$LOCK_FILE" || fail "could not open the lock file $LOCK_FILE"
  if ! flock -n 9; then
    [ -t 2 ] && echo "rebuild-patched-packages: another --build or --refresh is running, waiting until it ends" >&2
    flock 9 || fail "could not lock $LOCK_FILE"
  fi
}

check_prereqs

case "$MODE" in
  prereqs)
    echo "=== prerequisites ==="
    ensure_deb_src report
    if [ -n "$PREREQ_REPORT" ]; then
      echo "$PREREQ_REPORT"
      [ -n "$MISSING_PACKAGES" ] && { echo; echo "  install with:"; echo "      sudo apt install$MISSING_PACKAGES"; }
    else
      echo "  everything needed is present"
    fi
    echo
    echo "=== build chroots ==="
    # One for each release the selected packages are built in.
    for release in $(for src in $(selected_packages); do build_release "$src"; done | sort -u); do
      tarball=$(chroot_tarball "$release")
      if [ -f "$tarball" ]; then
        echo "  $tarball, created $(date -r "$tarball" '+%Y-%m-%d %H:%M')"
      else
        echo "  $tarball does not exist yet, the next build creates it"
      fi
    done
    ;;

  status)
    verdicts=$(local_holds report) || fail "could not decide which rebuilds unattended-upgrades installs"
    printf '%-20s %-22s %-22s %-11s %s\n' "package" "offered" "built from" "unattended" "state"
    printf -- '-%.0s' {1..92}; echo
    for src in $(selected_packages); do
      off=$(official_version "$src"); blt=$(built_version "$src")
      if [ -z "$off" ]; then st="NO SOURCE ($(no_version_hint "$src"))"
      else st=$(rebuild_reason "$src" "$off" "$blt"); st=${st:-current}; fi
      unattended=$(awk -F'\t' -v src="$src" '$1 == src { print ($3 == "unattended" ? "yes" : "held") }' \
        <<< "$verdicts" | sort -u | head -1)
      printf '%-20s %-22s %-22s %-11s %s\n' "$src" "${off:-?}" "${blt:--}" "${unattended:--}" "$st"
    done
    ;;

  check)
    ensure_deb_src report
    drift=$(report_install_drift)
    [ -n "$drift" ] && { echo "=== installed copies differ from the repository, update them with install-rebuild-patched-packages.sh ==="; \
      echo "$drift"; echo; }
    [ -n "$PREREQ_REPORT" ] && { echo "=== prerequisites missing ==="; echo "$PREREQ_REPORT"; \
      [ -n "$MISSING_PACKAGES" ] && echo "      sudo apt install$MISSING_PACKAGES"; echo; }
    n=0
    for src in $(selected_packages); do
      off=$(official_version "$src"); blt=$(built_version "$src")
      [ -n "$off" ] || { echo "$src: cannot determine the version to rebuild, $(no_version_hint "$src")"; n=$((n+1)); continue; }
      reason=$(rebuild_reason "$src" "$off" "$blt")
      [ -z "$reason" ] && [ "$FORCE" = yes ] && reason="forced"
      if [ -n "$reason" ]; then
        echo "$src: would rebuild $off, $reason"
        n=$((n+1))
      fi
      newer=$(unfetchable_update "$src" "$off")
      [ -n "$newer" ] && echo "$src: binary $newer exists but no source for it, see --prereqs about deb-src"
      true
    done
    [ "$n" -eq 0 ] && echo "everything current, nothing to rebuild"
    if [ "${#PACKAGES[@]}" -eq 0 ]; then
      addons=$(report_addon_releases check)
      [ -z "$addons" ] || { echo; echo "$addons"; }
    fi
    echo
    echo "Nothing was built. Re-run with --build as root to rebuild."
    ;;

  build)
    [ "$(id -u)" -eq 0 ] || fail "--build needs root, re-run with sudo"
    wait_for_lock

    # Before any version is read, because a missing source index makes every package look current.
    ensure_deb_src apply
    check_prereqs

    if [ -n "$MISSING_PACKAGES" ]; then
      echo "$PREREQ_REPORT" >&2
      fail "cannot rebuild until these are installed: sudo apt install$MISSING_PACKAGES"
    fi
    [ -d "$LOCAL_REPO" ] || fail "local repository $LOCAL_REPO does not exist"
    [ -d "$PATCH_DIR" ] || fail "patch directory $PATCH_DIR does not exist, install it with install-rebuild-patched-packages.sh"
    getent passwd "$BUILD_USER" >/dev/null \
      || fail "build user $BUILD_USER does not exist, it comes with the sbuild package"
    drift=$(report_install_drift)
    [ -n "$drift" ] && { echo "installed copies differ from the repository, building from the installed ones:"; echo "$drift"; }

    rebuilt=()
    for src in $(selected_packages); do
      off=$(official_version "$src")
      if [ -z "$off" ]; then
        # A git repository which cannot be reached concerns only its own package, while a missing source index
        # concerns every package.
        msg="$src: cannot determine the version to rebuild, $(no_version_hint "$src")"
        [ -n "$(source_git "$src")" ] || fail "$msg"
        error "$msg"
        continue
      fi
      blt=$(built_version "$src")
      newer=$(unfetchable_update "$src" "$off")
      [ -n "$newer" ] && warn "$src: binary $newer is available but its source is not, so the rebuild is made" \
                              "from $off and will not contain the fixes of that newer version"
      reason=$(rebuild_reason "$src" "$off" "$blt")
      [ -z "$reason" ] && [ "$FORCE" = yes ] && reason="forced"
      if [ -n "$reason" ]; then
        # A subshell of its own, so that a failed rebuild, which fail reports, ends only it, and its work directory is
        # removed when it ends. errexit is disabled around it, so that its failure does not end the run, and enabled in
        # it again.
        set +e
        ( set -e; trap cleanup EXIT; rebuild "$src" "$off" "$reason" )
        status=$?
        set -e
        if [ "$status" -eq 0 ]; then
          rebuilt+=("$src")
        else
          FAILED=1
        fi
      fi
    done

    # Also when nothing was rebuilt, so that the holds follow changes to what unattended-upgrades allows.
    verdicts=$(local_holds write) || fail "could not write the unattended-upgrades holds $HOLDS_FILE"
    if [ "${#rebuilt[@]}" -gt 0 ]; then
      refresh_repo
      echo
      echo "Rebuilt packages are now the apt candidate, which the next apt upgrade installs:"
      report_holds "$verdicts" "${rebuilt[@]}"
    fi
    [ "${#PACKAGES[@]}" -eq 0 ] && report_addon_releases build
    [ "$FAILED" -eq 0 ] || exit 1
    ;;

  refresh)
    [ "$(id -u)" -eq 0 ] || fail "--refresh needs root, re-run with sudo"
    wait_for_lock
    [ -d "$LOCAL_REPO" ] || fail "local repository $LOCAL_REPO does not exist"
    local_holds write >/dev/null || fail "could not write the unattended-upgrades holds $HOLDS_FILE"
    refresh_repo
    [ "$FAILED" -eq 0 ] || exit 1
    ;;

  prepare)
    # Before any version is read, because a missing source index makes every package look current.
    ensure_deb_src apply

    mkdir -p "$PREPARE_DIR"
    for src in $(selected_packages); do
      off=$(official_version "$src")
      [ -n "$off" ] || fail "$src: cannot determine the version to fetch, $(no_version_hint "$src")"
      mkdir "$PREPARE_DIR/$src" || fail "$src: could not create $PREPARE_DIR/$src, which has to be new"
      fetch_patched_source "$src" "$off" "$PREPARE_DIR/$src"
      echo "$src: $off with its patches applied in $TREE"
    done
    ;;
esac
