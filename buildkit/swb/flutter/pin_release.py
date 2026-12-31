#!/usr/bin/env python3
"""pin_release.py X.Y.Z ... | --since X.Y: adds stable Flutter releases to releases.json, beside this file.

Of each release: the commit of its tag, the engine that it names, its Dart, its day and the versions of packages that it fixes exactly, by which releases.py knows
the release that wrote a pubspec.lock, and the version of intl that its flutter_localizations takes; of its engine, the sha256 of the archives that flb lets Flutter's tool fetch. They are about 600 MB, read once and not
kept. All of it comes from github.com/flutter/flutter and storage.googleapis.com. A release that is there is read again and compared, never changed."""
import argparse
import concurrent.futures
import hashlib
import io
import json
import re
import subprocess
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

GIT = 'https://github.com/flutter/flutter.git'
RAW = 'https://raw.githubusercontent.com/flutter/flutter/%s/%s'
STORAGE = 'https://storage.googleapis.com/'
ENGINE = 'flutter_infra_release/flutter/%s/%s'
NEWER = ('flutter_gpu.zip', 'engine_stamp.json')            # older engines have none
ARM, X64 = 'linux-arm64/artifacts.zip', 'linux-x64/artifacts.zip'
SHARED = ('material_fonts', 'gradle_wrapper')
FIXED = re.compile(r'^  ([a-z0-9_]+):\s*"?(\d+\.\d+\.\d+(?:[-+][\w.]+)?)"?\s*(?:#.*)?$', re.M)
KEPT = ('characters', 'collection', 'matcher', 'material_color_utilities', 'meta', 'test_api', 'vector_math')       # those that lock files hold most often

INTL = re.compile(r'^  intl:\s*"?(\^?\d+\.\d+\.\d+)"?\s*(?:#.*)?$', re.M)


def numbers(version):
    return tuple(int(part) for part in re.findall(r'\d+', version)[:3])


def read(url):
    with urllib.request.urlopen(url, timeout=60) as answer:
        return answer.read(4 << 20).decode()


def digest(path, may_lack=False):
    """The sha256 of a file in Flutter's storage; None when it has none and MAY_LACK"""
    found = hashlib.sha256()
    try:
        with urllib.request.urlopen(STORAGE + path, timeout=120) as answer:
            while part := answer.read(1 << 20):
                found.update(part)
    except urllib.error.HTTPError as error:
        if may_lack and error.code in (403, 404):
            return None
        raise SystemExit('%s%s: %s' % (STORAGE, path, error)) from error
    return found.hexdigest()


def shaders(engine):
    """The sha256 of the engine's archive for x64, when the one for arm64 has the shader compiler without the files that it includes and that one has them (3.7), else None"""
    archives = []
    for name in (ARM, X64):
        with urllib.request.urlopen(STORAGE + ENGINE % (engine, name), timeout=120) as answer:
            archives.append(answer.read())
    arm, x64 = (zipfile.ZipFile(io.BytesIO(one)).namelist() for one in archives)

    def has(names):
        return any(name.startswith('shader_lib/') for name in names)
    return hashlib.sha256(archives[1]).hexdigest() if 'impellerc' in arm and has(x64) and not has(arm) else None


def tags():
    """{release: the commit of its tag}"""
    found = {}
    for line in subprocess.run(['git', 'ls-remote', '--tags', GIT], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=120).stdout.splitlines():
        commit, name = line.split('\t')
        name = name.removeprefix('refs/tags/')
        if name.endswith('^{}'):                    # an annotated tag is an object of its own, and this line has its commit
            found[name[:-3]] = commit
        else:
            found.setdefault(name, commit)
    return found


def facts(version, commit, dart, date, archives):
    """(what `releases` holds of VERSION, its engine's sums in the order of ARCHIVES, {path: sum} of the files that engines share)"""
    engine = read(RAW % (commit, 'bin/internal/engine.version')).strip()
    if not re.fullmatch('[0-9a-f]{40}', engine):
        raise SystemExit('%s names no engine: %r' % (version, engine[:80]))
    fixes = {}
    for package in ('flutter', 'flutter_test'):
        fixes.update(FIXED.findall(read(RAW % (commit, 'packages/%s/pubspec.yaml' % package))))
    intl = INTL.search(read(RAW % (commit, 'packages/flutter_localizations/pubspec.yaml')))
    if not intl:
        raise SystemExit('%s: flutter_localizations names no version of intl' % version)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        sums = list(pool.map(lambda name: None if name == X64 else digest(ENGINE % (engine, name), name in NEWER), archives))
    if numbers(version) < (3, 10):
        sums[archives.index(X64)] = shaders(engine)
    shared = [read(RAW % (commit, 'bin/internal/%s.version' % name)).strip() for name in SHARED]
    return ({'commit': commit, 'engine': engine, 'dart': dart, 'date': date, 'intl': intl[1], 'fixes': {name: fixes[name] for name in KEPT if name in fixes}}, sums, shared)


def text(known):
    """releases.json with a line for each release and each engine"""
    def rows(held):
        return ',\n'.join('    %s: %s' % (json.dumps(key), json.dumps(value)) for key, value in held.items())
    return '{\n  "about": %s,\n  "archives": %s,\n  "engines": {\n%s\n  },\n  "others": {\n%s\n  },\n  "releases": {\n%s\n  }\n}\n' % (
        json.dumps(known['about']), json.dumps(known['archives']), rows(known['engines']), rows(known['others']), rows(known['releases']))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('version', nargs='*')
    parser.add_argument('--since', metavar='X.Y', help='all stable releases from this one on')
    parser.add_argument('--list', type=Path, default=Path(__file__).with_name('releases.json'), help='another releases.json')
    asked = parser.parse_args()
    known, stable = json.loads(asked.list.read_text()), {}
    for row in json.loads(read(STORAGE + 'flutter_infra_release/releases/releases_linux.json'))['releases']:
        if row['channel'] == 'stable' and re.fullmatch(r'\d+\.\d+\.\d+', row['version']):
            day = min(row['release_date'][:10], stable.get(row['version'], ('', '9'))[1])           # one row for each processor
            stable[row['version']] = ((row.get('dart_sdk_version') or '').split(' ')[0], day)
    wanted = asked.version + [one for one in stable if asked.since and numbers(one) >= numbers(asked.since + '.0') and one not in asked.version]
    unknown = [one for one in wanted if one not in stable]
    if unknown:
        raise SystemExit("not among Flutter's stable releases: " + ', '.join(unknown))
    commits, others = tags(), []
    for version in sorted(wanted, key=numbers):
        release, sums, shared = facts(version, commits[version], *stable[version], known['archives'])
        engine = release['engine']
        if known['releases'].get(version, release) != release or known['engines'].get(engine, sums) != sums:
            others.append(version)
            continue
        said = 'the same as here' if version in known['releases'] else 'added'
        known['releases'][version], known['engines'][engine] = release, sums
        known['others'].update({path: digest(path) for path in shared if path not in known['others']})
        known['releases'] = dict(sorted(known['releases'].items(), key=lambda one: numbers(one[0])))
        part = asked.list.with_name(asked.list.name + '.part')
        part.write_text(text(known))
        part.replace(asked.list)
        print('%s: %s, engine %s, Dart %s, %s' % (version, said, engine[:10], release['dart'], release['date']), flush=True)
    if others:
        raise SystemExit('it is not what releases.json has, which stays as it was: ' + ', '.join(others))


if __name__ == '__main__':
    main()
