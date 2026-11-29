#!/usr/bin/env python3
"""Maintain the APT repository the CI of this repository publishes.

The repository serves the patched packages of patches/, built by the build jobs, and the packages of vendors without
an APT repository, which fetch-vendor-debs.py finds. Its package files are kept in the generic package registry of the
GitLab project, and its index is published with GitLab Pages, whose _redirects rules send requests for package files
on to the registry. Both are public, so apt reads them without credentials.

Layout of the registry:

  generic/<source>/<job id>/<file>  the files of one build of a source package: its .deb, .ddeb, source package and
                                    .buildinfo files, or the .deb fetch-vendor-debs.py packs for a vendor

The index of the repository is the Pages site the newest successful pages job wrote, which that job keeps in its
artifacts, and which never expire: its state.json and its Packages and Sources files, which list every version ever
published. The pages job publishes: it starts from that index, adds what the jobs of its pipeline uploaded, and writes
the new site as its own artifacts, which GitLab Pages then deploys. The pages job and the build jobs find the index by
walking the pipelines of the default branch from the newest to the first one whose pages job succeeded, through the
API and without a token, as the project and its pipelines are public. The pages jobs run one at a time, and each
uploads its artifacts before it ends, so the next one always finds them. Deleting the pipeline of the newest successful
pages job, or its artifacts, makes the next publish start from the index of the publish before it, and dropping the
versions only that one added. Once no successful pages job is left, the next publish starts from an empty index.

The jobs of a pipeline tell its pages job what they uploaded with a manifest in their artifacts: build/<source>.json
for a build, with its version, base, digest, job and its Packages and Sources stanzas, and vendor.json for the vendor
packages. The pages job lists the jobs of its pipeline and downloads only these files of their artifacts, through
the API, without a token, as the project and its pipelines are public. A build job which uploaded nothing leaves no
manifest.

Layout of the Pages site:

  dists/<suite>/InRelease                     signed with the key in the APT_SIGNING_KEY variable
  dists/<suite>/main/binary-amd64/Packages    the patched packages, every version ever published
  dists/<suite>/main/source/Sources           their source packages
  dists/<suite>/debug/binary-amd64/Packages   their debug symbols, .ddeb files
  dists/<suite>/vendor/binary-amd64/Packages  the vendor packages
  pool/<source>/<job id>/<file>               redirected to generic/<source>/<job id>/<file>
  vendor/<package>/<version>/<file>           redirected to the vendor's own download, for a vendor package which is
                                              not packed here, so that its .deb is not hosted here
  key.asc                                     the public key the repository is signed with, exported from the
                                              secret key, for checking it and its fingerprint
  state.json                                  the state, for reading the repository's content without apt

The state records, for each source package, the version, the upstream version it was rebuilt from (the base) and the
digest of its patches of the newest published build, from which rebuild-patched-packages.sh --prepare numbers the next
build and decides whether a build differs from the published one, and for each vendor package the version and URL of
the newest one published.


Commands
--------
  state OUTPUT       write the state of the published repository to OUTPUT, {} when nothing is published yet
  upload SOURCE      upload the build in build/SOURCE, which rebuild-patched-packages.sh --prepare prepared and
                     dpkg-buildpackage built, unless it equals the published build
  vendor DIRECTORY   upload what fetch-vendor-debs.py --fetch wrote to DIRECTORY
  publish            add the uploads of this pipeline to the index and write the Pages site into public/

upload leaves out a build equal to the published one unless the variable FORCE_PUBLISH names its source, which a
pipeline run by hand can set, separated by spaces, to publish a build of the same version and patches again, like
after a fix to the build environment.

Each command reads the location of the project and the job from the predefined variables of GitLab CI. upload, vendor
and publish authenticate with CI_JOB_TOKEN. publish signs with the key APT_SIGNING_KEY holds, the base64 encoding of
the secret key as gpg --export-secret-keys writes it, and refuses a key other than the one sources.list.d/
ubuntu-config.sources embeds, which is the key apt verifies the repository with.

publish adds builds only in the pipeline of the newest commit of the default branch. Another pipeline exits with
status 3, so that the publish of an older commit cannot add its builds after the builds of a newer one. The job allows
that exit status as a failure, so that the pipeline passes with a warning, and as it fails, it keeps no artifacts:
GitLab Pages deploys nothing from it, and no later publish reads an index from it.
"""

import argparse
import base64
import json
import lzma
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ORIGIN = 'ubuntu-config'
LABEL = 'ubuntu-config'
ARCHITECTURE = 'amd64'
COMPONENTS = ('main', 'vendor', 'debug')
# The names of the job which publishes and whose artifacts hold the index.
# TODO: Drop publish from SITE_JOBS once a pages job has published.
#       Until then the newest index is in the artifacts of the job named publish, which the pages job replaced.
SITE_JOBS = ('pages', 'publish')
# The directory the pages job writes the Pages site into, and keeps as its artifacts, which GitLab Pages deploys.
SITE_DIR = 'public'
VENDOR_MANIFEST = 'vendor.json'
# The names the jobs of the build matrices have, like "build_large: [mutter]", with the source package in brackets.
BUILD_JOB = re.compile(r'build\w*: \[([^\]]+)\]')
# The files of the index besides state.json, each holding stanzas separated by empty lines.
INDEX_STANZAS = ('main.Packages', 'debug.Packages', 'vendor.Packages', 'main.Sources')
SOURCES_FILE = 'sources.list.d/ubuntu-config.sources'
PATCH_DIR = 'patches'
SUFFIX = '+patched'
SUPERSEDED_EXIT = 3
TIMEOUT_S = 300
ATTEMPTS = 4


class NotFound(Exception):
    """The registry answered a request with 404 Not Found."""


def environment(name):
    """Returns the value of the environment variable name, exiting with a message when it is not set."""
    value = os.environ.get(name)
    if not value:
        sys.exit(f'apt-repository: the environment variable {name} is not set, this runs in GitLab CI only')
    return value


def registry_url(package, version, name):
    """Returns the URL of the file name of version of package in the generic package registry of the project."""
    return (f'{environment("CI_API_V4_URL")}/projects/{environment("CI_PROJECT_ID")}/packages/generic/'
            f'{package}/{version}/{urllib.parse.quote(name, safe="")}')


def request(method, url, data=None, length=None, token=False):
    """Makes an HTTP request and returns the body of the response.

    data is bytes or the path of a file to send. A file is opened again for each attempt. token sends CI_JOB_TOKEN,
    which only writes need: the project is public, and a read without it is never forwarded with the token to the
    object storage the registry redirects downloads to. A failure of the connection or a 5xx response is tried again
    ATTEMPTS times, waiting longer before each. Raises NotFound for 404 and exits with a message for other errors.
    """
    for attempt in range(1, ATTEMPTS + 1):
        headers = {'User-Agent': 'ubuntu-config-apt-repository'}
        if token:
            headers['JOB-TOKEN'] = environment('CI_JOB_TOKEN')
        body = None
        try:
            if isinstance(data, str):
                body = open(data, 'rb')
                headers['Content-Length'] = str(os.path.getsize(data))
            elif data is not None:
                body = data
                headers['Content-Length'] = str(len(data))
            with urllib.request.urlopen(urllib.request.Request(url, data=body, method=method, headers=headers),
                                        timeout=TIMEOUT_S) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise NotFound(url) from error
            if error.code < 500 or attempt == ATTEMPTS:
                detail = error.read().decode(errors='replace').strip()[:500]
                sys.exit(f'apt-repository: {method} {url} failed with {error.code} {error.reason}: {detail}')
        except OSError as error:
            if attempt == ATTEMPTS:
                sys.exit(f'apt-repository: {method} {url} failed: {error}')
        finally:
            if hasattr(body, 'close'):
                body.close()
        time.sleep(5 * attempt)
    raise AssertionError('unreachable')


def upload(package, version, name, data):
    """Uploads data, bytes or the path of a file, as the file name of version of package in the registry."""
    request('PUT', registry_url(package, version, name), data=data, token=True)


def run(arguments, **kwargs):
    """Runs a command and returns its standard output as text, exiting with its standard error when it fails."""
    result = subprocess.run(arguments, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        sys.exit(f'apt-repository: {" ".join(arguments)} failed: {result.stderr.strip()}')
    return result.stdout


def stanzas(text):
    """Splits text in the format of a Packages or Sources file into its stanzas, each without its final newline."""
    return [stanza.strip('\n') for stanza in re.split(r'\n\s*\n', text) if stanza.strip()]


def field(stanza, name):
    """Returns the value of the field name of stanza, without its continuation lines, or None when it has none."""
    match = re.search(rf'^{re.escape(name)}:[ \t]*(.*)$', stanza, re.MULTILINE)
    return match.group(1).strip() if match else None


def join(parts):
    """Joins stanzas into the text of a Packages or Sources file."""
    return ''.join(part + '\n\n' for part in parts)


def compare_versions(a, relation, b):
    """Returns whether the Debian versions a and b are in relation, as dpkg --compare-versions decides."""
    return subprocess.run(['dpkg', '--compare-versions', a, relation, b]).returncode == 0


def api_url(path):
    """Returns the URL of path in the API of the project."""
    return f'{environment("CI_API_V4_URL")}/projects/{environment("CI_PROJECT_ID")}/{path}'


def paged(path):
    """Yields the items of a listing of the API of the project, from all its pages."""
    page = 1
    while True:
        separator = '&' if '?' in path else '?'
        batch = json.loads(request('GET', api_url(f'{path}{separator}per_page=100&page={page}')))
        yield from batch
        if len(batch) < 100:
            return
        page += 1


def job_artifact(job, path):
    """Returns the file at path in the artifacts of job, as bytes. Raises NotFound when the job has no such file."""
    return request('GET', api_url(f'jobs/{job["id"]}/artifacts/{urllib.parse.quote(path)}'))


def published_job():
    """Returns the pages job whose artifacts hold the index, see the module description, or None when there is none.

    The pages job of this pipeline is still running, so it is never the one returned.
    """
    branch = urllib.parse.quote(environment('CI_DEFAULT_BRANCH'), safe='')
    for pipeline in paged(f'pipelines?ref={branch}'):
        # Earlier attempts of retried jobs are included, since a retry which failed, like the publish of a pipeline
        # superseded meanwhile, leaves the attempt before it as the one whose artifacts hold the index.
        published = [job for job in paged(f'pipelines/{pipeline["id"]}/jobs?scope%5B%5D=success&include_retried=true')
                     if job['name'] in SITE_JOBS]
        if published:
            return max(published, key=lambda job: job['id'])
    return None


def site_path(name, suite):
    """Returns the path in the Pages site of the stanza file name of the index, like main.Packages."""
    component, kind = name.split('.')
    return f'dists/{suite}/{component}/' + ('source' if kind == 'Sources' else f'binary-{ARCHITECTURE}') + f'/{kind}'


def load_index(suite, stanzas=True):
    """Returns the state and the stanza files of the published index, as a dict and a dict of each file's text.

    Returns an empty state and empty files when nothing has been published yet, and no stanza files when stanzas is
    false. Exits with a message when the artifacts of the pages job which holds the index lack one of its files.
    """
    job = published_job()
    if job is None:
        return {'sources': {}, 'vendor': {}, 'redirects': {}}, {name: '' for name in INDEX_STANZAS}
    paths = {'state.json': 'state.json'}
    if stanzas:
        paths.update({name: site_path(name, suite) for name in INDEX_STANZAS})
    files = {}
    for name, path in paths.items():
        try:
            files[name] = job_artifact(job, f'{SITE_DIR}/{path}').decode()
        except NotFound:
            sys.exit(f'apt-repository: the artifacts of job {job["id"]}, which holds the index, lack {SITE_DIR}/{path}')
    print(f'read the index from the artifacts of job {job["id"]} of pipeline {job["pipeline"]["id"]}')
    return json.loads(files.pop('state.json')), files


def command_state(args):
    """Writes the state of the published repository to args.output."""
    state, _ = load_index(None, stanzas=False)
    with open(args.output, 'w') as file:
        json.dump(state, file, indent=2, sort_keys=True)
        file.write('\n')
    return 0


def scan(paths, scanner, scanner_arguments):
    """Returns the stanzas the dpkg-dev scanner writes for the files paths, with their names as file names.

    The files are linked into an empty directory, so that the scanner sees only them, under their own names.
    """
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(paths[0]))) as directory:
        for path in paths:
            os.link(path, os.path.join(directory, os.path.basename(path)))
        return stanzas(run([scanner] + scanner_arguments + ['.', '/dev/null'], cwd=directory))


def relocate(stanza, name, value):
    """Returns stanza with the value of its field name replaced by value."""
    return re.sub(rf'^{re.escape(name)}:.*$', f'{name}: {value}', stanza, count=1, flags=re.MULTILINE)


def dsc_files(path):
    """Returns the names of the files the source package description path lists, which belong to its package."""
    names = []
    listing = False
    with open(path) as file:
        for line in file:
            if line.startswith('Files:'):
                listing = True
            elif listing and line[:1] == ' ':
                names.append(line.split()[2])
            else:
                listing = False
    return names


def command_upload(args):
    """Uploads the build of args.source in build/<source> to the registry, unless it equals the published build.

    Exits with a message when the build lacks its source package or binary packages.
    """
    source = args.source
    directory = os.path.join('build', source)
    with open(os.path.join(directory, 'build.json')) as file:
        build = json.load(file)
    forced = source in os.environ.get('FORCE_PUBLISH', '').split()
    if not build['changed'] and not forced:
        print(f'{source}: {build["version"]} equals the published build ({build["reason"]}), not uploaded')
        return 0

    debs = sorted(os.path.join(directory, name) for name in os.listdir(directory) if name.endswith('.deb'))
    ddebs = sorted(os.path.join(directory, name) for name in os.listdir(directory) if name.endswith('.ddeb'))
    # The .dsc is named after the version without its epoch.
    dsc = os.path.join(directory, f'{source}_{build["version"].partition(":")[2] or build["version"]}.dsc')
    if not debs or not os.path.isfile(dsc):
        sys.exit(f'apt-repository: {directory} lacks the binary packages or the source package {dsc}')
    source_files = [dsc] + [os.path.join(directory, name) for name in dsc_files(dsc)]
    buildinfo = sorted(os.path.join(directory, name) for name in os.listdir(directory) if name.endswith('.buildinfo'))

    job = environment('CI_JOB_ID')
    pool = f'pool/{source}/{job}'
    packages = [relocate(s, 'Filename', f'{pool}/{field(s, "Filename").removeprefix("./")}')
                for s in scan(debs, 'dpkg-scanpackages', ['--multiversion', '--type', 'deb'])]
    debug = [relocate(s, 'Filename', f'{pool}/{field(s, "Filename").removeprefix("./")}')
             for s in scan(ddebs, 'dpkg-scanpackages', ['--multiversion', '--type', 'ddeb'])] if ddebs else []
    sources = [relocate(s, 'Directory', pool) for s in scan(source_files, 'dpkg-scansources', [])]

    for path in debs + ddebs + source_files + buildinfo:
        print(f'{source}: uploading {os.path.basename(path)} ({os.path.getsize(path)} bytes)')
        upload(source, job, os.path.basename(path), path)

    manifest = dict(build, job=int(job), pipeline=int(environment('CI_PIPELINE_ID')),
                    packages=join(packages), debug=join(debug), sources=join(sources))
    manifest.pop('changed', None)
    manifest.pop('reason', None)
    with open(os.path.join('build', f'{source}.json'), 'w') as file:
        json.dump(manifest, file, indent=2)
        file.write('\n')
    print(f'{source}: uploaded {build["version"]}, {len(packages)} binary and {len(debug)} debug package(s), and '
          f'wrote build/{source}.json for the pages job')
    return 0


def command_vendor(args):
    """Uploads what fetch-vendor-debs.py --fetch wrote to args.directory, and writes VENDOR_MANIFEST for the pages job.

    A package fetch-vendor-debs.py packed itself is hosted in the registry. Any other is indexed with a path under
    vendor/, which the Pages site redirects to the URL it was downloaded from. VENDOR_MANIFEST is written also when
    nothing was fetched, listing nothing.
    """
    job = environment('CI_JOB_ID')
    entries = {}
    for name in sorted(os.listdir(args.directory)):
        if not name.endswith('.json'):
            continue
        with open(os.path.join(args.directory, name)) as file:
            fetched = json.load(file)
        package, version = fetched['package'], fetched['version']
        deb = os.path.join(args.directory, f'{package}.deb')
        stanza, = scan([deb], 'dpkg-scanpackages', ['--type', 'deb'])
        file_name = f'{package}_{version.partition(":")[2] or version}_{field(stanza, "Architecture")}.deb'
        if fetched['hosted']:
            filename = f'pool/{package}/{job}/{file_name}'
            upload(package, job, file_name, deb)
            redirect = None
        else:
            filename = f'vendor/{package}/{version.partition(":")[2] or version}/{os.path.basename(fetched["url"])}'
            redirect = fetched['url']
        entries[package] = {'version': version, 'url': fetched['url'], 'filename': filename, 'redirect': redirect,
                            'stanza': relocate(stanza, 'Filename', filename)}
        print(f'{package}: {version} ' + (f'uploaded as {filename}' if redirect is None else f'indexed as {filename}, '
                                          f'redirected to {redirect}'))
    with open(VENDOR_MANIFEST, 'w') as file:
        json.dump(entries, file, indent=2)
        file.write('\n')
    return 0


def superseded():
    """Returns the newest commit of the default branch when it is not the commit of this pipeline, else None."""
    output = run(['git', 'ls-remote', environment('CI_REPOSITORY_URL'),
                  f'refs/heads/{environment("CI_DEFAULT_BRANCH")}'])
    newest = output.split()[0] if output.strip() else None
    return newest if newest and newest != environment('CI_COMMIT_SHA') else None


def pipeline_jobs():
    """Returns the jobs of this pipeline as the API describes them, the newest attempt of each retried job only."""
    return list(paged(f'pipelines/{environment("CI_PIPELINE_ID")}/jobs'))


def job_manifest(job, path):
    """Returns the manifest at path in the artifacts of job, decoded, or None when the job wrote none."""
    try:
        return json.loads(job_artifact(job, path))
    except NotFound:
        return None


def add_builds(state, files, jobs):
    """Adds the builds the build jobs among jobs uploaded to the state and the stanza files.

    A build equal to the published one of its source, by base and digest, is left out, as a build a newer pipeline
    published while this pipeline ran. Returns the lines describing what was added. Exits with a message when a
    build has a version which is not higher than the published one, which apt could never install.
    """
    added = []
    build_jobs = {match.group(1): job for job in jobs if (match := BUILD_JOB.fullmatch(job['name']))}
    for source in sorted(os.listdir(PATCH_DIR)):
        if not os.path.isfile(os.path.join(PATCH_DIR, source, 'series')) or source not in build_jobs:
            continue
        build = job_manifest(build_jobs[source], f'build/{source}.json')
        if build is None:
            continue
        published = state['sources'].get(source)
        forced = source in os.environ.get('FORCE_PUBLISH', '').split()
        if published and not forced and (published['base'], published['digest'], published.get('commit')) == \
                (build['base'], build['digest'], build.get('commit')):
            added.append(f'{source}: {build["version"]} left out, {published["version"]} is the same build')
            continue
        if published and not compare_versions(build['version'], 'gt', published['version']):
            sys.exit(f'apt-repository: {source}: {build["version"]} is not higher than the published '
                     f'{published["version"]}, rebuild it in a new pipeline, which numbers it after the published one')
        files['main.Packages'] += build['packages']
        files['debug.Packages'] += build['debug']
        files['main.Sources'] += build['sources']
        state['sources'][source] = {key: build.get(key) for key in ('version', 'base', 'digest', 'commit', 'job',
                                                                     'pipeline')}
        added.append(f'{source}: added {build["version"]}')
    return added


def add_vendor(state, files, jobs):
    """Adds the vendor packages the vendor job among jobs uploaded to the state and the stanza files.

    Returns the lines describing what was added.
    """
    added = []
    manifest = {}
    for job in jobs:
        if job['name'] == 'vendor':
            manifest = job_manifest(job, VENDOR_MANIFEST) or {}
    for package, entry in sorted(manifest.items()):
        published = state['vendor'].get(package)
        if published and published['url'] == entry['url']:
            continue
        if published and not compare_versions(entry['version'], 'gt', published['version']):
            added.append(f'{package}: {entry["version"]} left out, not higher than the published {published["version"]}')
            continue
        files['vendor.Packages'] += join([entry['stanza']])
        if entry['redirect']:
            state['redirects'][entry['filename']] = entry['redirect']
        state['vendor'][package] = {key: entry[key] for key in ('version', 'url', 'filename')}
        added.append(f'{package}: added {entry["version"]}')
    return added


def expected_fingerprint():
    """Returns the fingerprint of the key sources.list.d/ubuntu-config.sources embeds."""
    with open(SOURCES_FILE) as file:
        text = file.read()
    block = re.search(r'^Signed-By:\n((?: .*\n)+)', text, re.MULTILINE)
    if block is None:
        sys.exit(f'apt-repository: {SOURCES_FILE} embeds no key')
    armored = '\n'.join('' if line.strip() == '.' else line.strip() for line in block.group(1).splitlines()) + '\n'
    with tempfile.TemporaryDirectory() as home:
        output = run(['gpg', '--homedir', home, '--batch', '--with-colons', '--show-keys'], input=armored)
    fingerprints = [line.split(':')[9] for line in output.splitlines() if line.startswith('fpr:')]
    if not fingerprints:
        sys.exit(f'apt-repository: the key {SOURCES_FILE} embeds has no fingerprint')
    return fingerprints[0]


def sign(release, inrelease, public_key, home):
    """Writes inrelease, release clear-signed with the key of APT_SIGNING_KEY, and public_key, its public key.

    Uses the gpg home directory home. Exits with a message when the key is not the one sources.list.d/
    ubuntu-config.sources embeds.
    """
    secret = base64.b64decode(environment('APT_SIGNING_KEY'), validate=True)
    result = subprocess.run(['gpg', '--homedir', home, '--batch', '--quiet', '--import'], input=secret,
                            capture_output=True)
    if result.returncode != 0:
        sys.exit(f'apt-repository: gpg cannot import the key of APT_SIGNING_KEY: '
                 f'{result.stderr.decode(errors="replace").strip()}')
    output = run(['gpg', '--homedir', home, '--batch', '--with-colons', '--list-secret-keys'])
    fingerprints = [line.split(':')[9] for line in output.splitlines() if line.startswith('fpr:')]
    expected = expected_fingerprint()
    if expected not in fingerprints:
        sys.exit(f'apt-repository: APT_SIGNING_KEY holds {", ".join(fingerprints) or "no key"}, but {SOURCES_FILE} '
                 f'embeds {expected}, with which apt would refuse the repository')
    run(['gpg', '--homedir', home, '--batch', '--yes', '--pinentry-mode', 'loopback', '--passphrase', '',
         '--local-user', expected, '--digest-algo', 'SHA512', '--clearsign', '--output', inrelease, release])
    run(['gpg', '--homedir', home, '--batch', '--yes', '--armor', '--output', public_key, '--export', expected])


def write_site(state, files, directory, suite):
    """Writes the Pages site of the repository with the given state and stanza files into directory."""
    dists = os.path.join(directory, 'dists', suite)
    # The components without source packages have an empty Sources, so that a deb-src line naming every component does
    # not warn about a missing one.
    files = dict({f'{component}.Sources': '' for component in COMPONENTS}, **files)
    for name, text in files.items():
        path = os.path.join(directory, site_path(name, suite))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as file:
            file.write(text)
        with lzma.open(path + '.xz', 'wt', preset=9) as file:
            file.write(text)
    release = os.path.join(directory, 'Release')
    with open(release, 'w') as file:
        file.write(run(['apt-ftparchive',
                        '-o', f'APT::FTPArchive::Release::Origin={ORIGIN}',
                        '-o', f'APT::FTPArchive::Release::Label={LABEL}',
                        '-o', f'APT::FTPArchive::Release::Suite={suite}',
                        '-o', f'APT::FTPArchive::Release::Codename={suite}',
                        '-o', f'APT::FTPArchive::Release::Architectures={ARCHITECTURE}',
                        '-o', f'APT::FTPArchive::Release::Components={" ".join(COMPONENTS)}',
                        '-o', 'APT::FTPArchive::Release::Description=Patched packages and vendor packages of '
                              f'{os.environ.get("CI_PROJECT_URL", ORIGIN)}',
                        'release', dists]))
    with tempfile.TemporaryDirectory() as home:
        try:
            sign(release, os.path.join(dists, 'InRelease'), os.path.join(directory, 'key.asc'), home)
        finally:
            # gpg started an agent for the secret key, which would otherwise keep running with its socket removed.
            subprocess.run(['gpgconf', '--homedir', home, '--kill', 'gpg-agent'], capture_output=True)
    os.remove(release)

    # Rules starting with the path of the site, which is the project's path unless the site has a domain of its own.
    # The vendor rules come first, since the first rule which matches is applied.
    prefix = urllib.parse.urlsplit(environment('CI_PAGES_URL')).path.rstrip('/')
    registry = f'{environment("CI_API_V4_URL")}/projects/{environment("CI_PROJECT_ID")}/packages/generic'
    rules = [f'{prefix}/{path} {url} 302' for path, url in sorted(state['redirects'].items())]
    rules.append(f'{prefix}/pool/:source/:build/* {registry}/:source/:build/:splat 302')
    with open(os.path.join(directory, '_redirects'), 'w') as file:
        file.write('\n'.join(rules) + '\n')
    with open(os.path.join(directory, 'state.json'), 'w') as file:
        json.dump(state, file, indent=2, sort_keys=True)
        file.write('\n')


def command_publish(args):
    """Adds the uploads of this pipeline to the published index and writes the Pages site, the new index, into SITE_DIR."""
    newest = superseded()
    if newest:
        print(f'{environment("CI_DEFAULT_BRANCH")} has moved on to {newest}, whose pipeline publishes instead')
        return SUPERSEDED_EXIT
    state, files = load_index(args.suite)
    jobs = pipeline_jobs()
    added = add_builds(state, files, jobs) + add_vendor(state, files, jobs)
    print('\n'.join(added) or 'nothing new to publish')
    if os.path.exists(SITE_DIR):
        shutil.rmtree(SITE_DIR)
    write_site(state, files, SITE_DIR, args.suite)
    return 0


def main():
    parser = argparse.ArgumentParser(description='Maintain the APT repository the CI of this repository publishes.')
    commands = parser.add_subparsers(dest='command', required=True)
    state = commands.add_parser('state', help='write the state of the published repository to OUTPUT')
    state.add_argument('output')
    state.set_defaults(function=command_state)
    build = commands.add_parser('upload', help='upload the build in build/SOURCE')
    build.add_argument('source')
    build.set_defaults(function=command_upload)
    vendor = commands.add_parser('vendor', help='upload what fetch-vendor-debs.py --fetch wrote to DIRECTORY')
    vendor.add_argument('directory')
    vendor.set_defaults(function=command_vendor)
    publish = commands.add_parser('publish', help=f'publish the uploads of this pipeline into {SITE_DIR}/')
    publish.add_argument('--suite', default='resolute', help='the suite of the repository, resolute by default')
    publish.set_defaults(function=command_publish)
    args = parser.parse_args()
    sys.exit(args.function(args))


if __name__ == '__main__':
    main()
