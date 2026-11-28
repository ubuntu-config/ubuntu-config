#!/usr/bin/env bash
#
# Prepare the patched packages of patches/ for building, and report which of them differ from the published repository.
#
# The CI of this repository builds the packages and publishes them in an APT repository, see .gitlab-ci.yml and
# ci/apt-repository.py. For each package, this script finds the version currently offered, fetches its source,
# applies the patches of patches/<source-package>/ on top of the ones the package already carries, and gives the
# rebuild its own version. The build itself is left to the caller, as dpkg-buildpackage in the source tree.
#
# Whether a build differs from the published one is decided from the state of the published repository, which
# ci/apt-repository.py state writes, and which the Pages site of the repository serves as state.json.
#
#
# Usage
# -----
#   ./rebuild-patched-packages.sh --state=FILE [package...]                report what differs from the published builds
#   ./rebuild-patched-packages.sh --prepare=DIR --state=FILE [package...]  fetch each source into DIR/<package>, apply
#                                                                          its patches, and give it its version
#   ./rebuild-patched-packages.sh --prepare=DIR [package...]               the same, keeping the version offered
#
# A package is named by its directory under patches/, which is its source package name. Naming packages limits the
# run to them, and without names every package there is included.
#
# The state of the published repository can be read from its Pages site:
#
#   ./rebuild-patched-packages.sh --state=<(curl -sf https://ubuntu-config.gitlab.io/ubuntu-config/state.json)
#
# --prepare leaves, next to the source tree in DIR/<package>, build.json with the version given to the build, the
# version it was rebuilt from (the base), the digest of its patches, for a package with a source-git file the commit
# it was cloned at, and whether it differs from the published build, with the reason. ci/apt-repository.py upload
# reads it after the build. Like the default mode, --prepare enables deb-src for the Ubuntu sources first, which needs
# root when they lack it.
#
#
# Adding a package
# ----------------
# Create patches/<source-package>/ containing the patch files and a "series" file naming them in the order they
# apply. The directory name has to be the source package name, which apt-get source expects. Optionally add a
# "build-options" file whose contents are used as DEB_BUILD_OPTIONS. Do not put nocheck there: the tests catch a stale
# patch. A README in that directory is a good place to record what the patch does and what to re-check after a
# version bump. Then add the package to the matrix of the build job in .gitlab-ci.yml, or of build_large for a package
# which needs a larger runner.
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
#                        moved to another commit since its version was published is refused.
#   extra-repositories   repositories added for the build, for build dependencies the Ubuntu archive does not have,
#                        one per line as "<key file> deb <URL> <suite> <components>", with the key file in the same
#                        directory.
#   build-release        the codename of the Ubuntu release to build in, like noble, instead of resolute. CI builds
#                        the package in the job with an image of that release, build_noble, and its packages run on
#                        resolute as the builds of a PPA copied from an older release do. extra-repositories then
#                        names that release.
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
# Versioning
# ----------
# The rebuild carries a suffix, so 0.84.0-2 becomes 0.84.0-2+patched1. That sorts above the Ubuntu version it was
# built from and below Ubuntu's next revision, so a new Ubuntu release registers as "newer upstream" and is rebuilt
# rather than being masked forever by the pin of the repository. Each further build of the same Ubuntu version counts
# the suffix up from the published one, to +patched2 and so on, so that apt sees it as an upgrade too.
#
# ci/build-number-seed lists the build numbers of rebuilds published before this repository was, by the local builds
# which preceded it. A version without a published build is numbered after the number listed for it, so that apt
# upgrades a rebuild installed from there to the first build published here.
#
# Patch changes are noticed through a fingerprint of everything a build reads from patches/<source-package>/: both
# series files, the patches they list, the optional files above and the keys extra-repositories names, recorded with
# every published build. Text which does not change the build is left out of it: the README, comments in the series
# files and in the optional files except build-options, and the header of each patch, the description before its
# first diff. Editing only documentation, like the description or the Forwarded field of a patch, therefore does not
# make the build differ from the published one.

set -euo pipefail

SCRIPT=$(readlink -f "$0")
REPO_DIR=$(dirname "$SCRIPT")
PATCH_DIR=$REPO_DIR/patches
SEED_FILE=$REPO_DIR/ci/build-number-seed
SOURCES_DIR=/etc/apt/sources.list.d
VERSION_SUFFIX=+patched
# The name in the changelog entry of a rebuild, with an address which is not delivered anywhere.
CHANGELOG_NAME="ubuntu-config CI"
CHANGELOG_EMAIL="ci@ubuntu-config.invalid"

MODE=check
STATE_FILE=""
PACKAGES=()
for arg in "$@"; do
  case "$arg" in
    --check)     MODE=check ;;
    --prepare=*) MODE=prepare; PREPARE_DIR=${arg#--prepare=} ;;
    --state=*)   STATE_FILE=${arg#--state=} ;;
    -h|--help)   awk 'NR>1 && !/^#/{exit} NR>1{sub(/^# ?/, ""); print}' "$0"; exit 0 ;;
    -*)          echo "unknown option: $arg (try --help)" >&2; exit 2 ;;
    *)           PACKAGES+=("$arg") ;;
  esac
done
if [ "$MODE" = prepare ] && [ -z "$PREPARE_DIR" ]; then
  echo "--prepare needs a directory, as --prepare=DIR" >&2
  exit 2
fi
if [ "$MODE" = check ] && [ -z "$STATE_FILE" ]; then
  echo "the report compares with the published repository, whose state --state=FILE names" >&2
  exit 2
fi
if [ -n "$STATE_FILE" ] && [ ! -r "$STATE_FILE" ]; then
  echo "cannot read the state $STATE_FILE" >&2
  exit 2
fi
for arg in "${PACKAGES[@]}"; do
  [ -f "$PATCH_DIR/$arg/series" ] || { echo "unknown package: $arg, there is no $PATCH_DIR/$arg/series" >&2; exit 2; }
done

CLEANUP=""
cleanup() { [ -n "$CLEANUP" ] && rm -rf $CLEANUP; return 0; }
trap cleanup EXIT

fail() {
  echo "rebuild-patched-packages: $*" >&2
  exit 1
}

warn() {
  echo "rebuild-patched-packages: $*" >&2
  return 0
}

# Every Ubuntu source has to offer deb-src, or the source to rebuild cannot be fetched. Enabling it once by hand is not
# enough: ubuntu-pro-client rewrites its own sources whenever it runs, writing them without deb-src, while the Ubuntu
# Pro pins place those sources above the archive. The sources are therefore checked on every run, and corrected by
# --prepare.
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

# official_version reads the source indexes, so an update published only as a binary is invisible to it. ESM is
# the case that matters: ubuntu-pro-client writes its sources with Types: deb and no deb-src, while pinning them
# at 510, above the archive. Once ESM starts carrying a package patched here, a security update there would leave
# this script reporting the package as current while the published build stayed behind. Comparing against the binary
# versions catches it.
#
# Prints the newer binary version when there is one, nothing otherwise. Rebuilds are excluded by matching the origin
# rather than by version, since a rebuild carries the suffix anyway: ubuntu.com, or the repository source-from names
# for a package whose source comes from elsewhere.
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
    [ -f "$d/series" ] || continue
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
# upstream version. Prints nothing when no version is offered or the repository cannot be reached.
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

# A field of the newest published build of a source package in the state of STATE_FILE: version, base, digest or
# commit. Prints nothing when the field is empty or the source has no published build.
published() {
  python3 -I - "$STATE_FILE" "$1" "$2" <<'PY'
import json, sys

state_file, source, name = sys.argv[1:4]
with open(state_file) as file:
    state = json.load(file)
print((state.get("sources") or {}).get(source, {}).get(name) or "")
PY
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
    for f in debian-series source-from source-git extra-repositories build-release; do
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

# Prints the reason the build of a source package from version off, whose patches have the given digest and, for a
# package with a source-git file, was cloned at the given commit, differs from the published build. Prints nothing when
# it equals the published build.
difference() {
  local src=$1 off=$2 digest=$3 commit=$4 base
  base=$(published "$src" base)
  if [ -z "$base" ]; then
    echo "never published"
  elif [ "$off" != "$base" ]; then
    echo "the source moved from $base to $off"
  elif [ "$digest" != "$(published "$src" digest)" ]; then
    echo "patches changed since the published build"
  elif [ -n "$commit" ] && [ "$commit" != "$(published "$src" commit)" ]; then
    echo "the source moved to commit $commit"
  fi
  return 0
}

# The build number the build of version base of a source package is given: one more than its published build of the
# same version, or than the number ci/build-number-seed lists for that version, whichever is higher, and 1 when
# there is neither.
next_build_number() {
  local src=$1 base=$2 version n=0 seeded
  version=$(published "$src" version)
  if [ "$(published "$src" base)" = "$base" ]; then
    n=${version##*"$VERSION_SUFFIX"}
    [[ $n =~ ^[0-9]+$ ]] || fail "$src: the published version $version does not end in $VERSION_SUFFIX and a number"
  fi
  seeded=$(awk -v src="$src" -v base="$base" '$1 == src && $2 == base { print $3 }' "$SEED_FILE" 2>/dev/null | tail -1)
  if [[ $seeded =~ ^[0-9]+$ ]] && [ "$seeded" -gt "$n" ]; then
    n=$seeded
  fi
  echo $((n + 1))
}

# Adds a changelog entry for version to the source tree tree, keeping the distribution of the entry before it.
add_changelog_entry() {
  local src=$1 tree=$2 version=$3 distribution message
  distribution=$(cd "$tree" && dpkg-parsechangelog -S Distribution) || fail "$src: cannot read debian/changelog"
  message="Rebuilt with the patches in patches/$src/ of ${CI_PROJECT_URL:-ubuntu-config}."
  {
    printf '%s (%s) %s; urgency=medium\n\n  * %s\n\n -- %s <%s>  %s\n\n' "$src" "$version" "$distribution" \
      "$message" "$CHANGELOG_NAME" "$CHANGELOG_EMAIL" "$(date -R)"
    cat "$tree/debian/changelog"
  } > "$tree/debian/changelog.new"
  mv "$tree/debian/changelog.new" "$tree/debian/changelog"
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
      fail "$src: $p from debian-series does not apply"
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
        fail "$src: $p does not apply"
      }
    else
      cp "$PATCH_DIR/$src/$p" "$tree/debian/patches/$p"
      echo "$p" >> "$tree/debian/patches/series"
    fi
  done < "$PATCH_DIR/$src/series"

  out=$( cd "$tree" && dpkg-source --before-build . 2>&1 ) || {
    printf '%s\n' "$out" >&2
    fail "$src: patches do not apply"
  }

  # dpkg-source --before-build first checks whether the next patch not yet applied applies, and when it does not, it
  # applies no patch at all and still succeeds. So every patch of ours has to be listed as applied.
  $native && return
  while read -r p; do
    [ -n "$p" ] || continue
    case "$p" in \#*) continue ;; esac
    grep -qxF "$p" "$tree/.pc/applied-patches" 2>/dev/null && continue
    patch --dry-run --batch --forward -p1 -F 0 -d "$tree" -i "$PATCH_DIR/$src/$p" >&2 || true
    fail "$src: $p does not apply"
  done < "$PATCH_DIR/$src/series"
}

# Fetches the source of a version of a source package into an empty directory and applies its patches there, see
# stage_patches. Leaves the path of the unpacked source tree in TREE, and for a package with a source-git file the
# commit it was cloned at in SOURCE_COMMIT.
TREE=""
SOURCE_COMMIT=""
fetch_patched_source() {
  local src=$1 version=$2 dir=$3
  SOURCE_COMMIT=""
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
# repository while cloning. The tree is named without the version, which the version of the rebuild would otherwise
# have to rename.
clone_source() {
  local src=$1 version=$2 dir=$3 git tag was name
  git=$(source_git "$src")
  tag=$(git ls-remote --tags --refs "$git" "v$version" "$version" 2>/dev/null | head -1 | sed 's|.*refs/tags/||')
  [ -n "$tag" ] || fail "$src: $git has no tag v$version or $version"
  TREE=$dir/$src
  git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$tag" --recurse-submodules \
    --shallow-submodules "$git" "$TREE" >/dev/null 2>&1 \
    || fail "$src: cloning $tag of $git failed"
  SOURCE_COMMIT=$(git -C "$TREE" rev-parse HEAD) || fail "$src: cannot read the commit of $tag"

  # A tag which moved means the same version now names other code, which is refused rather than built unnoticed.
  if [ -n "$STATE_FILE" ] && [ "$(published "$src" base)" = "$version" ]; then
    was=$(published "$src" commit)
    if [ -n "$was" ] && [ "$was" != "$SOURCE_COMMIT" ]; then
      fail "$src: tag $tag of $git moved from commit $was, from which $version was published, to $SOURCE_COMMIT"
    fi
  fi

  # The source package carries no repository, and dpkg-source would leave .git out of it anyway.
  find "$TREE" -name .git -prune -exec rm -rf {} +

  name=$(awk '/^Source:/ { print $2; exit }' "$TREE/debian/control" 2>/dev/null || true)
  [ "$name" = "$src" ] || fail "$src: debian/control of $tag names the source package \"$name\" instead"
  if [ ! -e "$TREE/debian/changelog" ]; then
    printf '%s (%s) %s; urgency=medium\n\n  * Release %s of %s.\n\n -- %s <%s>  %s\n' "$src" "$version" \
      "$(. /etc/os-release && echo "$VERSION_CODENAME")" "$tag" "$git" "$CHANGELOG_NAME" "$CHANGELOG_EMAIL" \
      "$(date -R)" > "$TREE/debian/changelog"
  fi
}

# Writes build.json for the prepared build of a source package into DIR, see Usage.
write_build_info() {
  local dir=$1
  shift
  python3 -I - "$dir/build.json" "$@" <<'PY'
import json, sys

path, source, base, version, digest, commit, reason = sys.argv[1:8]
with open(path, "w") as file:
    json.dump({"source": source, "base": base, "version": version, "digest": digest, "commit": commit or None,
               "changed": bool(reason), "reason": reason or "equals the published build"}, file, indent=2)
    file.write("\n")
PY
}

case "$MODE" in
  check)
    ensure_deb_src report
    n=0
    for src in $(selected_packages); do
      off=$(official_version "$src")
      [ -n "$off" ] || { echo "$src: cannot determine the version to rebuild, $(no_version_hint "$src")"; n=$((n+1)); continue; }
      # The commit of a source-git package is known only after cloning it, so a moved tag is reported by --prepare.
      reason=$(difference "$src" "$off" "$(patches_digest "$src")" "")
      if [ -n "$reason" ]; then
        echo "$src: a build of $off differs from the published one, $reason"
        n=$((n+1))
      fi
      newer=$(unfetchable_update "$src" "$off")
      [ -n "$newer" ] && echo "$src: binary $newer exists but no source for it, is deb-src enabled for its repository?"
      true
    done
    [ "$n" -eq 0 ] && echo "every published build is current"
    ;;

  prepare)
    # Before any version is read, because a missing source index makes every package look current.
    ensure_deb_src apply

    mkdir -p "$PREPARE_DIR"
    for src in $(selected_packages); do
      off=$(official_version "$src")
      [ -n "$off" ] || fail "$src: cannot determine the version to fetch, $(no_version_hint "$src")"
      newer=$(unfetchable_update "$src" "$off")
      [ -n "$newer" ] && warn "$src: binary $newer is available but its source is not, so the build is made" \
                              "from $off and will not contain the fixes of that newer version"
      mkdir "$PREPARE_DIR/$src" || fail "$src: could not create $PREPARE_DIR/$src, which has to be new"
      fetch_patched_source "$src" "$off" "$PREPARE_DIR/$src"
      if [ -z "$STATE_FILE" ]; then
        echo "$src: $off with its patches applied in $TREE"
        continue
      fi
      digest=$(patches_digest "$src")
      reason=$(difference "$src" "$off" "$digest" "$SOURCE_COMMIT")
      version=$off$VERSION_SUFFIX$(next_build_number "$src" "$off")
      add_changelog_entry "$src" "$TREE" "$version"
      write_build_info "$PREPARE_DIR/$src" "$src" "$off" "$version" "$digest" "$SOURCE_COMMIT" "$reason"
      echo "$src: $off with its patches applied in $TREE as $version, ${reason:-equal to the published build}"
    done
    ;;
esac
