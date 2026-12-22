#!/usr/bin/python3 -I
"""Find the newest .deb of packages whose vendors publish no APT repository, for the APT repository of this repository.

For each package in PACKAGES below, find the newest version its vendor offers, and when it is not the one the
published repository has, download it and verify it. The CI of this repository runs this in its vendor job, which
ci/apt-repository.py vendor then adds to the repository, see .gitlab-ci.yml. A package packed here, a GitHubBinary, is
hosted in the repository. Any other is only indexed there, with a path the repository redirects to the vendor's own
download, so that its .deb is not hosted by this repository. apt verifies the download against the SHA256 the index
records, so a file the vendor changes under the same URL is refused.

The repository is pinned at 1001 by lockdown-apt-sources.sh, which makes apt downgrade an installed package to the
version there. A version which is not higher than the published one is therefore never fetched, it is only reported.

The kind of a download's source decides how it is verified:

  SignedRedirect   a fixed URL which redirects to the newest .deb, signed by the vendor in the format of dpkg-sig: a
                   member named _gpgbuilder holds the checksums of the other members, signed with the vendor's key.
                   The key is kept in this repository in vendor-debs/, so that a download signed with another key is
                   refused. When the vendor changes its key, the fetch fails naming the new key, until the new key
                   replaces the old one there.
  GitHubRelease    a release asset on GitHub, checked against the SHA256 GitHub publishes for it. That catches a
                   download corrupted or altered on its way, but not a release published by whoever controls the
                   project's account.
  GitHubBinary     an executable as a release asset on GitHub, verified as a GitHubRelease, and packed into a .deb here
                   for a vendor which publishes no .deb. dpkg-shlibdeps derives the package's dependencies from the
                   executable without running it, so that a release linking another library depends on its package.

A downloaded package has to carry the package name it is fetched as, so that a vendor cannot replace another package
through the repository.

Whether a package is current is decided from the state of the published repository, which ci/apt-repository.py state
writes and the Pages site of the repository serves as state.json: a package is fetched again only when its vendor
offers it from another URL than the published version was fetched from.


Usage
-----
  ./fetch-vendor-debs.py --state=FILE [package...]                     report what would be fetched, change nothing
  ./fetch-vendor-debs.py --state=FILE --fetch --output=DIR [package...]  fetch whatever is newer into DIR

Naming packages limits the run to them, and without names every package is included. --fetch writes, for each
package it fetched, DIR/<package>.deb and DIR/<package>.json with the package's name, its version, the URL it was
downloaded from and whether it is hosted, which ci/apt-repository.py vendor reads.

The state of the published repository can be read from its Pages site:

  ./fetch-vendor-debs.py --state=<(curl -sf https://ubuntu-config.gitlab.io/ubuntu-config/state.json)

Failures are reported on stderr. One package failing does not stop the others, and makes the run exit with 1.


Adding a package
----------------
Add it to PACKAGES below, keyed by its Debian package name: a GitHubRelease for a project which publishes its .deb as
a release asset, a GitHubBinary for one which publishes only an executable, or a SignedRedirect for a vendor which
redirects a fixed URL to its newest .deb and signs it, with its key in vendor-debs/. Add the package to the CHECKS of
lockdown-apt-sources.sh as coming from the repository of ubuntu-config.sources when Ubuntu or another repository has it
too.
"""

import argparse
import base64
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

SCRIPT = os.path.realpath(__file__)
REPO_DIR = os.path.dirname(SCRIPT)
KEY_DIR = os.path.join(REPO_DIR, 'vendor-debs')

# A generic client name, since GitHub's API refuses requests without one.
USER_AGENT = 'ubuntu-config-fetch-vendor-debs'
TIMEOUT_S = 60
CHUNK_BYTES = 1024 * 1024
SIGNATURE_MEMBER = '_gpgbuilder'
# The largest _gpgbuilder accepted. It holds three lines of checksums and a signature, so anything near this is not one.
SIGNATURE_MAX_BYTES = 64 * 1024
REQUIRED_COMMANDS = ['dpkg', 'dpkg-deb', 'gpgv']
# The Debian revision of a package GitHubBinary packs, with a suffix Debian and Ubuntu do not use, so that its version
# never equals one they publish of the same package.
BINARY_REVISION = '-0github1'


def os_release(field):
    """Returns the value of a field of /etc/os-release, or an empty string when it has none."""
    with open('/etc/os-release') as file:
        for line in file:
            key, _, value = line.strip().partition('=')
            if key == field:
                return value.strip('"\'')
    return ''


UBUNTU_VERSION = os_release('VERSION_ID')

# tag is the name of the release's tag, for a download from a GitHub release.
Offer = collections.namedtuple('Offer', ['url', 'sha256', 'tag'], defaults=[None])


class FetchError(Exception):
    """A package could not be located, downloaded, verified or published."""


def request(url, method='GET', accept=None):
    """Returns a urllib request for url which identifies this client.

    A request to GitHub's API is authenticated with the token in the environment variable GITHUB_TOKEN when it is set,
    since GitHub allows a client without one only 60 requests an hour, counted by its address, which the shared
    runners of GitLab CI share with other projects.
    """
    headers = {'User-Agent': USER_AGENT}
    if accept:
        headers['Accept'] = accept
    if os.environ.get('GITHUB_TOKEN') and url.startswith('https://api.github.com/'):
        headers['Authorization'] = f'Bearer {os.environ["GITHUB_TOKEN"]}'
    return urllib.request.Request(url, method=method, headers=headers)


def read_json(url):
    """Returns the JSON document at url, decoded.

    Raises FetchError when it cannot be downloaded or is not JSON.
    """
    try:
        with urllib.request.urlopen(request(url, accept='application/vnd.github+json'), timeout=TIMEOUT_S) as response:
            return json.load(response)
    except (OSError, ValueError) as error:
        raise FetchError(f'cannot read {url}: {error}') from error


def download(url, path):
    """Downloads url into the new file path and returns the SHA256 of what was written, as hex.

    Raises FetchError when the download fails.
    """
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(request(url), timeout=TIMEOUT_S) as response, open(path, 'xb') as file:
            while chunk := response.read(CHUNK_BYTES):
                digest.update(chunk)
                file.write(chunk)
    except OSError as error:
        raise FetchError(f'cannot download {url}: {error}') from error
    return digest.hexdigest()


class GitHubRelease:
    """A package published as an asset of the releases of a GitHub repository.

    The newest release is the newest one which is not a draft, and not a pre-release unless prereleases is true. Its
    asset whose name matches the regular expression asset in full is the package, and there has to be exactly one.
    """

    def __init__(self, repository, asset, prereleases=False):
        self.repository = repository
        self.asset = asset
        self.prereleases = prereleases

    def locate(self):
        """Returns the Offer of the newest release, with the SHA256 GitHub publishes for the asset.

        Raises FetchError when there is no such release, or its assets do not include exactly one matching asset with
        a SHA256.
        """
        releases = read_json(f'https://api.github.com/repos/{self.repository}/releases?per_page=10')
        # GitHub orders releases by the date of the commit they tag, so a fix released from an older commit can be
        # listed below a release made before it. The publication date says which is newest.
        release = max((r for r in releases if not r['draft'] and (self.prereleases or not r['prerelease'])),
                      key=lambda r: r['published_at'] or '', default=None)
        if release is None:
            raise FetchError(f'{self.repository} has no release to download')
        # A newest release without the asset is reported rather than skipped for an older one, so that a project which
        # stops publishing it, or renames it, is noticed instead of being silently frozen at its last version.
        assets = [a for a in release['assets'] if re.fullmatch(self.asset, a['name'])]
        if len(assets) != 1:
            raise FetchError(f'release {release["tag_name"]} of {self.repository} has {len(assets)} assets matching '
                             f'{self.asset} instead of one')
        digest = assets[0].get('digest') or ''
        if not digest.startswith('sha256:'):
            raise FetchError(f'GitHub publishes no SHA256 for {assets[0]["browser_download_url"]}')
        return Offer(assets[0]['browser_download_url'], digest.removeprefix('sha256:').lower(), release['tag_name'])

    def verify(self, path, offer, sha256):
        """Raises FetchError unless the downloaded file, whose SHA256 is sha256, is the asset GitHub describes."""
        if sha256 != offer.sha256:
            raise FetchError(f'{offer.url} has SHA256 {sha256}, but GitHub publishes {offer.sha256} for it')

    def deb(self, package, path, offer, directory):
        """Returns the path of the .deb which the verified download at path is, path itself."""
        return path


class GitHubBinary(GitHubRelease):
    """An executable published as an asset of the releases of a GitHub repository, packed into a .deb here.

    The executable is installed as path by a package built with dpkg-deb, whose version is the release's tag without
    its v, followed by BINARY_REVISION. The package depends on the packages providing the shared libraries the
    executable links, as dpkg-shlibdeps finds them by reading the executable, which is never run. description is the
    one-line description of the package. Pre-releases are not fetched.
    """

    def __init__(self, repository, asset, path, description):
        super().__init__(repository, asset)
        self.path = path
        self.description = description

    def locate(self):
        """Returns the Offer of the newest release, as GitHubRelease does.

        Raises FetchError also when the release's tag is not a version, since it becomes the package's version.
        """
        offer = super().locate()
        if not re.fullmatch(r'v?[0-9]+(\.[0-9]+){1,3}', offer.tag):
            raise FetchError(f'the tag {offer.tag!r} of {self.repository} is not a version')
        return offer

    def deb(self, package, path, offer, directory):
        """Packs the verified executable at path into a .deb of package in directory and returns the .deb's path.

        Raises FetchError when the executable is not one for amd64 or the package cannot be built.
        """
        with open(path, 'rb') as file:
            header = file.read(20)
        # An ELF file of 64 bits (class 2), little-endian (data 1), for x86-64 (machine 0x3e at offset 18).
        if header[:6] != b'\x7fELF\x02\x01' or header[18:20] != b'\x3e\x00':
            raise FetchError(f'{offer.url} is not an x86-64 executable')

        root = os.path.join(directory, 'root')
        executable = os.path.join(root, self.path.lstrip('/'))
        control_dir = os.path.join(root, 'DEBIAN')
        os.makedirs(os.path.dirname(executable))
        os.makedirs(control_dir)
        shutil.copyfile(path, executable)
        os.chmod(executable, 0o755)
        # dpkg-deb refuses a control directory which is not 0755 to 0775, and the other directories are installed with
        # the modes they have here, which the umask of whoever runs this would otherwise decide.
        for parent, _, _ in os.walk(root):
            os.chmod(parent, 0o755)

        fields = {
            'Package': package,
            'Version': f'{offer.tag.removeprefix("v")}{BINARY_REVISION}',
            'Architecture': 'amd64',
            'Maintainer': 'fetch-vendor-debs <root@localhost>',
            'Installed-Size': str(-(-os.path.getsize(executable) // 1024)),
            'Depends': shared_library_depends(executable, directory),
            'Section': 'utils',
            'Priority': 'optional',
            'Homepage': f'https://github.com/{self.repository}',
            'Description': f'{self.description}\n Release {offer.tag} of https://github.com/{self.repository}, packed '
                           f'into a .deb by fetch-vendor-debs.',
        }
        with open(os.path.join(control_dir, 'control'), 'w') as file:
            file.write(''.join(f'{name}: {value}\n' for name, value in fields.items()))
        deb = os.path.join(directory, f'{package}.deb')
        run(['dpkg-deb', '--root-owner-group', '--build', root, deb])
        return deb


def shared_library_depends(executable, directory):
    """Returns the Depends field for the shared libraries executable links, as dpkg-shlibdeps finds them.

    dpkg-shlibdeps reads the executable's dynamic section without running it, and requires a debian/control, which is
    written to directory. Raises FetchError when dpkg-shlibdeps is missing or finds no dependencies.
    """
    if shutil.which('dpkg-shlibdeps') is None:
        raise FetchError('dpkg-shlibdeps is missing, it is in the package dpkg-dev')
    os.makedirs(os.path.join(directory, 'debian'))
    with open(os.path.join(directory, 'debian', 'control'), 'w') as file:
        file.write('Source: fetch-vendor-debs\n\nPackage: fetch-vendor-debs\nArchitecture: any\n')
    output = run(['dpkg-shlibdeps', '-O', f'-e{executable}'], cwd=directory)
    for line in output.splitlines():
        if line.startswith('shlibs:Depends='):
            return line.removeprefix('shlibs:Depends=')
    raise FetchError(f'dpkg-shlibdeps found no shared libraries {os.path.basename(executable)} depends on')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Makes urllib raise HTTPError for a redirect instead of following it."""

    def redirect_request(self, *args, **kwargs):
        return None


class SignedRedirect:
    """A package at a fixed URL which redirects to the newest version, signed in the format of dpkg-sig.

    key is the file name, in KEY_DIR, of the ASCII-armored public key the package has to be signed with.
    """

    def __init__(self, url, key):
        self.url = url
        self.key = key

    def locate(self):
        """Returns the Offer of the URL the fixed one redirects to, without a SHA256.

        Raises FetchError when it does not redirect to an HTTPS URL.
        """
        opener = urllib.request.build_opener(NoRedirect)
        try:
            with opener.open(request(self.url, method='HEAD'), timeout=TIMEOUT_S) as response:
                raise FetchError(f'{self.url} answered with status {response.status} instead of a redirect')
        except urllib.error.HTTPError as error:
            location = error.headers.get('Location') if error.code in (301, 302, 303, 307, 308) else None
            if not location:
                raise FetchError(f'{self.url} answered with status {error.code} instead of a redirect') from error
        except OSError as error:
            raise FetchError(f'cannot reach {self.url}: {error}') from error
        target = urllib.parse.urljoin(self.url, location)
        if urllib.parse.urlsplit(target).scheme != 'https':
            raise FetchError(f'{self.url} redirects to {target}, which is not HTTPS')
        return Offer(target, None)

    def verify(self, path, offer, sha256):
        """Raises FetchError unless the .deb at path is signed with the key and every member matches its signature."""
        members, signature = read_ar(path)
        if signature is None:
            raise FetchError(f'{offer.url} is not signed, it has no {SIGNATURE_MEMBER} member')
        signed = verify_signature(signature, os.path.join(KEY_DIR, self.key), offer.url)

        # The signed text lists, under Files:, the MD5, SHA1, size and name of every other member, one per line.
        listed = {}
        in_files = False
        for line in signed.splitlines():
            if line.startswith('Files:'):
                in_files = True
            elif in_files and line[:1] in (' ', '\t'):
                fields = line.split()
                if len(fields) != 4 or fields[3] in listed:
                    raise FetchError(f'the signature of {offer.url} lists files in an unknown form: {line.strip()}')
                listed[fields[3]] = (int(fields[2]), fields[1].lower())
            else:
                in_files = False
        # Every member dpkg could read has to be covered, so the signature has to list exactly the members there are.
        differing = sorted(name for name in listed.keys() | members.keys() if listed.get(name) != members.get(name))
        if differing:
            raise FetchError(f'{offer.url} does not match its signature in {", ".join(differing)}')

    def deb(self, package, path, offer, directory):
        """Returns the path of the .deb which the verified download at path is, path itself."""
        return path


def read_ar(path):
    """Reads the ar archive at path, which a .deb is.

    Returns a dict of each member's name to its size and SHA1 as hex, leaving out the signature member, and the content
    of the signature member, or None when there is none. Raises FetchError when path is not an ar archive or holds a
    name twice.
    """
    members = {}
    signature = None
    with open(path, 'rb') as file:
        if file.read(8) != b'!<arch>\n':
            raise FetchError(f'{path} is not a .deb')
        while header := file.read(60):
            if len(header) != 60 or header[58:60] != b'`\n':
                raise FetchError(f'{path} is not a valid .deb, a member header is damaged')
            try:
                # GNU ar ends names with a slash, and the header pads them with spaces.
                name = header[0:16].decode('ascii').rstrip(' ').rstrip('/')
                size = int(header[48:58].decode('ascii'))
            except ValueError as error:
                raise FetchError(f'{path} is not a valid .deb, a member header is damaged') from error
            if name in members or (name == SIGNATURE_MEMBER and signature is not None):
                raise FetchError(f'{path} holds the member {name} twice')
            if name == SIGNATURE_MEMBER:
                if size > SIGNATURE_MAX_BYTES:
                    raise FetchError(f'{path} has a {SIGNATURE_MEMBER} member of {size} bytes, too large to be one')
                signature = file.read(size)
            else:
                digest = hashlib.sha1()
                remaining = size
                while remaining:
                    chunk = file.read(min(remaining, CHUNK_BYTES))
                    if not chunk:
                        raise FetchError(f'{path} is truncated in member {name}')
                    digest.update(chunk)
                    remaining -= len(chunk)
                members[name] = (size, digest.hexdigest())
            # Members start at even offsets.
            if size % 2:
                file.read(1)
    return members, signature


def dearmor(path):
    """Returns the ASCII-armored OpenPGP public key in path in the binary form gpgv reads.

    Raises FetchError when path cannot be read or holds no armored key.
    """
    try:
        with open(path) as file:
            lines = [line.strip() for line in file]
        body = lines[lines.index('-----BEGIN PGP PUBLIC KEY BLOCK-----') + 1:
                     lines.index('-----END PGP PUBLIC KEY BLOCK-----')]
        # Armor headers, such as Comment:, end at the first empty line. A line starting with = is the checksum.
        if '' in body:
            body = body[body.index('') + 1:]
        return base64.b64decode(''.join(line for line in body if not line.startswith('=')), validate=True)
    except (OSError, ValueError) as error:
        raise FetchError(f'cannot read the key {path}: {error}') from error


def verify_signature(signature, key, url):
    """Verifies the clear-signed signature, as bytes, against the key file key and returns the text it signs.

    Only the text gpgv extracts is returned, never the text around it, which a clear-signed message does not cover.
    Raises FetchError naming the key it was made with when it is not a valid signature by that key.
    """
    with tempfile.TemporaryDirectory(prefix='fetch-vendor-debs-') as directory:
        keyring = os.path.join(directory, 'keyring.gpg')
        signature_file = os.path.join(directory, 'signature.asc')
        signed_file = os.path.join(directory, 'signed.txt')
        with open(keyring, 'wb') as file:
            file.write(dearmor(key))
        with open(signature_file, 'wb') as file:
            file.write(signature)
        result = subprocess.run(['gpgv', '--homedir', directory, '--keyring', keyring, '--status-fd', '1',
                                 '--output', signed_file, signature_file], capture_output=True, text=True)
        status = result.stdout.splitlines()
        if result.returncode != 0 or not any(line.startswith('[GNUPG:] VALIDSIG ') for line in status):
            # ERRSIG ends with the fingerprint of the key the signature was made with, when the signature names it.
            made_with = [line.split()[-1] for line in status if line.startswith('[GNUPG:] ERRSIG ')]
            reason = (result.stderr.strip().splitlines() or ['gpgv found no valid signature'])[-1]
            raise FetchError(f'{url} is not signed with the key {key}'
                             + (f', but with {made_with[0]}' if made_with else '') + f' ({reason})')
        with open(signed_file) as file:
            return file.read()


# The packages to fetch, keyed by their Debian package name.
PACKAGES = {
    # The builds prefixed HRX_ use the HRX runtime of AMD's FastFlow SDK instead of XRT from the Ubuntu archive, and
    # lack the backend for models on the GPU.
    'fastflowlm': GitHubRelease('ROCm/FastFlowLM', rf'fastflowlm_[^_]+_ubuntu{re.escape(UBUNTU_VERSION)}_amd64\.deb'),
    # FreeTube publishes every release as a pre-release.
    'freetube': GitHubRelease('FreeTubeApp/FreeTube', r'freetube_.+_amd64\.deb', prereleases=True),
    # The key in zoom.asc is 84C3 65D6 CC9A 4886 CA92 6BCC 4F21 9739 9706 AC24, created 2026-01-15. Zoom's download
    # center links its current key as https://zoom.us/linux/download/pubkey?version=<version>, 6-7-5 for this one.
    'zoom': SignedRedirect('https://zoom.us/client/latest/zoom_amd64.deb', 'zoom.asc'),
    # Framework publishes framework_tool only as an executable. It replaces Ubuntu's framework-tool 0.6.2, which flashes
    # EC firmware with an outdated layout of NPCX flash and leaves out the end of the RW image, fixed in 0.6.6.
    'framework-tool': GitHubBinary('FrameworkComputer/framework-system', r'framework_tool', '/usr/bin/framework_tool',
                                   'Tool to control Framework Computer systems'),
}


def report(message):
    """Reports message on stderr."""
    print(f'fetch-vendor-debs: {message}', file=sys.stderr)


def run(arguments, **kwargs):
    """Runs a command and returns its standard output as text, raising FetchError when it fails."""
    result = subprocess.run(arguments, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        raise FetchError(f'{arguments[0]} failed: {result.stderr.strip()}')
    return result.stdout


def deb_fields(path):
    """Returns the Package, Version and Architecture fields of the .deb at path, as a dict."""
    output = run(['dpkg-deb', '--field', path, 'Package', 'Version', 'Architecture'])
    fields = dict(line.split(': ', 1) for line in output.splitlines() if ': ' in line)
    if set(fields) != {'Package', 'Version', 'Architecture'}:
        raise FetchError(f'{path} lacks one of the Package, Version and Architecture fields')
    return fields


def compare_versions(a, b):
    """Compares two Debian versions as dpkg does, returning a negative number, zero or a positive number."""
    for relation, result in (('lt', -1), ('gt', 1)):
        if subprocess.run(['dpkg', '--compare-versions', a, relation, b]).returncode == 0:
            return result
    return 0


def read_state(path):
    """Returns the vendor packages of the state of the published repository in path, as a dict by package name.

    Exits with a message when the state cannot be read.
    """
    try:
        with open(path) as file:
            state = json.load(file)
        if not isinstance(state, dict):
            raise ValueError('not an object')
    except (OSError, ValueError) as error:
        sys.exit(f'fetch-vendor-debs: cannot read the state {path}: {error}')
    return state.get('vendor') or {}


def is_current(package, offer, published):
    """Returns whether offer is the one the published version of package was fetched from."""
    recorded = published.get(package)
    return isinstance(recorded, dict) and recorded.get('url') == offer.url


def fetch_one(package, source, offer, published, output):
    """Downloads and verifies offer and writes it into output when it is newer than the published version.

    Returns a line describing what was fetched, or None when nothing was. Raises FetchError when the download fails,
    does not verify or is not package.
    """
    with tempfile.TemporaryDirectory(prefix='fetch-vendor-debs-') as directory:
        path = os.path.join(directory, 'download')
        sha256 = download(offer.url, path)
        source.verify(path, offer, sha256)
        path = source.deb(package, path, offer, directory)
        fields = deb_fields(path)
        if fields['Package'] != package:
            raise FetchError(f'{offer.url} is the package {fields["Package"]}, not {package}')
        if fields['Architecture'] not in ('all', 'amd64'):
            raise FetchError(f'{offer.url} is for the architecture {fields["Architecture"]}, not amd64')
        version = fields['Version']

        recorded = published.get(package) or {}
        if recorded.get('version') and compare_versions(version, recorded['version']) <= 0:
            report(f'{package}: {offer.url} is version {version}, not higher than the published '
                   f'{recorded["version"]}, which is kept')
            return None

        shutil.copyfile(path, os.path.join(output, f'{package}.deb'))
    with open(os.path.join(output, f'{package}.json'), 'w') as file:
        json.dump({'package': package, 'version': version, 'url': offer.url,
                   'hosted': isinstance(source, GitHubBinary)}, file, indent=2)
        file.write('\n')
    return f'{package}: fetched {version} from {offer.url}'


def check(packages, published):
    """Reports what --fetch would download, without changing anything. Returns the exit status."""
    pending = 0
    failed = False
    for package in packages:
        try:
            offer = PACKAGES[package].locate()
        except FetchError as error:
            report(f'{package}: {error}')
            failed = True
            continue
        if not is_current(package, offer, published):
            print(f'{package}: would download {offer.url}')
            pending += 1
    if not pending and not failed:
        print('every published package is current, nothing to download')
    return 1 if failed else 0


def fetch(packages, published, output):
    """Fetches whatever is newer into output, printing what was fetched. Returns the exit status."""
    missing = [command for command in REQUIRED_COMMANDS if shutil.which(command) is None]
    if missing:
        report(f'cannot fetch, these commands are missing: {" ".join(missing)}')
        return 1
    os.makedirs(output, exist_ok=True)
    failed = False
    for package in packages:
        try:
            offer = PACKAGES[package].locate()
            if is_current(package, offer, published):
                continue
            line = fetch_one(package, PACKAGES[package], offer, published, output)
            if line:
                print(line)
        # Writing into the output directory fails with OSError.
        except (FetchError, OSError) as error:
            report(f'{package}: {error}')
            failed = True
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(
        description='Find the newest .deb of packages whose vendors publish no APT repository.')
    parser.add_argument('--state', required=True, metavar='FILE', help='the state of the published repository')
    parser.add_argument('--fetch', action='store_true', help='fetch whatever is newer')
    parser.add_argument('--output', metavar='DIR', help='the directory --fetch writes into')
    parser.add_argument('packages', nargs='*', metavar='package',
                        help=f'limit the run to these packages, out of {", ".join(sorted(PACKAGES))}')
    args = parser.parse_args()
    unknown = [package for package in args.packages if package not in PACKAGES]
    if unknown:
        parser.error(f'unknown package {", ".join(unknown)}, known are {", ".join(sorted(PACKAGES))}')
    if args.fetch and not args.output:
        parser.error('--fetch needs --output')
    packages = args.packages or sorted(PACKAGES)
    published = read_state(args.state)
    sys.exit(fetch(packages, published, args.output) if args.fetch else check(packages, published))


if __name__ == '__main__':
    main()
