"""Which Flutter a project is built with, from its own files.

  1. The release that it names: pubspec.yaml (environment: flutter: X.Y.Z), .fvmrc, flutter-version.txt, or Flutter as a Git submodule. Unless its own
     pubspec.lock needs a newer one.
  2. The line of releases that wrote its pubspec.lock: Flutter fixes the versions of some packages exactly, so the lock shows the line. Lines that fix the
     same ones are told apart by rule 3.
  3. A guess, and flb calls it one: the line that was current a month before pubspec.yaml was last changed, never older than what the project asks for. The
     oldest that fits when no day is known, and when the lock file is from before every release that is held.

Of the line in 2 it is the release that the workflows of the project's repository take (.github/workflows), when they name one of it, else the newest. Instead of a
guess it is the one that they name, if it is a single one. For 3 it is the newest release of the line. Asked about 231 public apps whose line rules 1 and 2 know, rule 3 finds the same line for 125 of them, and one
within one line of it for 185. The month was chosen on the same apps, so expect a little less.

releases.json has every stable release from 2.8.0 on with its commit and the sums of what belongs to it; pin_release.py adds a new one."""
import configparser
import datetime
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from listen import Fail

LIST = Path(__file__).with_name('releases.json')
VERSION = re.compile(r'\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?')
OFFICIAL = ('https://github.com/flutter/flutter', 'https://github.com/flutter/flutter.git', 'git@%s:flutter/flutter.git' % 'github.com')
IS_APP = re.compile(r'[ \t]+flutter:\s*\n[ \t]+sdk:\s*flutter\b')
ASKS = {name: re.compile(r'[ \t]+%s:[ \t]*["\']?([^"\'\n#]+)' % name) for name in ('sdk', 'dart', 'flutter')}
NAMES = re.compile(r'[ \t]+flutter:\s*["\']?([^"\'\s#]+)')

WORKFLOW = re.compile(r'''(?mi)^[ \t]*(?:- +)?flutter[-_]version:[ \t]*["']?(\d+\.\d+\.\d+)["']?[ \t]*(?:#.*)?$''')


def held():
    return json.loads(LIST.read_text())


def read(path):
    try:
        return Path(path).read_text(errors='replace')
    except OSError:
        return ''


def in_block(text, key, entry, blank_lines):
    """The first match of ENTRY at the start of a line inside a top-level `KEY:` block: the lines after it that begin with a space or a tab, and with BLANK_LINES
    the empty ones too. In linear time: one pattern for all of it goes back and forth without end over a block of a few dozen lines that has no ENTRY. A walk from
    a line always ends the same way, so no line is walked twice; without that 32,000 blank lines took two minutes."""
    walked = set()
    for head in re.finditer(r'(?m)^' + re.escape(key) + r':(\s*)', text):
        starts = [index + 1 for index in range(head.start(1), head.end(1)) if text[index] == '\n']
        for position in starts:
            while position not in walked:
                walked.add(position)
                found = entry.match(text, position)
                if found:
                    return found
                end = text.find('\n', position)
                if end < 0:
                    break
                line = text[position:end]
                if not (line[:1] in (' ', '\t') or (blank_lines and not line.strip())):
                    break
                position = end + 1
    return None


def is_app(folder):
    """Whether FOLDER is a Flutter project: a pubspec.yaml with `flutter: sdk: flutter` among its dependencies"""
    return in_block(read(folder / 'pubspec.yaml'), 'dependencies', IS_APP, blank_lines=True) is not None


def detect(folder):
    """Whether FOLDER is a Flutter app with an Xcode project for iOS"""
    return is_app(folder) and any((folder / 'ios').glob('*.xcodeproj'))


# ---------------------------------------------------------------- what the project says
def up_to_the_repository(folder):
    """FOLDER and those above it, up to the one with .git"""
    for one in (folder, *folder.parents):
        yield one
        if (one / '.git').exists():
            return


def named(app):
    """The exact release that the project APP names, or None"""
    found = in_block(read(app / 'pubspec.yaml'), 'environment', NAMES, blank_lines=False)
    if found and VERSION.fullmatch(found[1]):
        return found[1]
    for folder in up_to_the_repository(app):
        for name, key in (('.fvmrc', 'flutter'), ('.fvm/fvm_config.json', 'flutterSdkVersion')):
            try:
                version = json.loads(read(folder / name)).get(key)
            except (ValueError, AttributeError):
                continue
            if isinstance(version, str) and VERSION.fullmatch(version):
                return version
        for name in ('flutter-version.txt', '.flutter-version'):
            version = read(folder / name).strip()
            if VERSION.fullmatch(version):
                return version
    return None


def in_workflows(app):
    """The releases that the GitHub workflows of the project's repository name: the author's own builds take them"""
    top = next((one for one in up_to_the_repository(app) if (one / '.git').exists()), app)
    return {found for file in sorted((top / '.github/workflows').glob('*.y*ml')) for found in WORKFLOW.findall(read(file))}


def git(folder, *words):
    """What Git answers in the repository of FOLDER, or ''. The repository's own settings are not read: some of them name a program, and there is no list of all of those. An
    empty repository of ours stands in for it, with the objects, the index and the commit of the real one."""
    env = {name: value for name, value in os.environ.items() if name not in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR')}

    def ask(*command, **more):
        done = subprocess.run(['git', *command], cwd=folder, env=dict(env, **more), stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace')
        return done.stdout if done.returncode == 0 else ''
    # `rev-parse` starts none of those programs.
    places = ask('rev-parse', '--path-format=absolute', '--show-toplevel', '--git-path', 'objects', '--git-path', 'index', '--git-path', 'shallow').splitlines()
    if len(places) != 4:
        return ''
    top, objects, index, shallow = places
    with tempfile.TemporaryDirectory(prefix='flb-git-') as empty:
        ask('init', '-q', '--bare', '--template=', empty)
        Path(empty, 'objects/info').mkdir(parents=True, exist_ok=True)
        Path(empty, 'objects/info/alternates').write_text(objects + '\n')
        head = ask('rev-parse', '-q', '--verify', 'HEAD')
        if head:
            Path(empty, 'HEAD').write_text(head)
        if Path(shallow).is_file():                              # a clone with --depth
            shutil.copyfile(shallow, Path(empty, 'shallow'))
        return ask('-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', '-c', 'log.showSignature=false', *words, GIT_DIR=empty, GIT_WORK_TREE=top, GIT_INDEX_FILE=index)


def submodule(app):
    """The release whose commit the project's repository has as its submodule Flutter, or None. The submodule need not be checked out."""
    top = next((one for one in up_to_the_repository(app) if (one / '.git').exists()), None)
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read_string(read(top / '.gitmodules') if top else '')
    except configparser.Error:
        return None
    paths = [config[one]['path'] for one in config.sections() if one.startswith('submodule "') and config[one].get('path') and config[one].get('url') in OFFICIAL]
    commits = {line.split()[1] for path in paths for line in git(top, 'ls-files', '--stage', '--', path).splitlines() if line.startswith('160000 ')}
    versions = [version for version, one in held()['releases'].items() if one['commit'] in commits]
    return versions[0] if len(versions) == len(commits) == 1 else None


def numbers(version):
    return tuple(int(part) for part in re.findall(r'\d+', re.split(r'[-+]', version)[0])[:3])


def bound(constraint, sign):
    """The version after SIGN in a constraint like '>=3.4.0 <4.0.0' or '^3.4.0', as numbers, or None"""
    found = re.search((r'(?:\^|>=?|^)' if sign == '>' else '<') + r'\s*(\d+\.\d+\.\d+)', (constraint or '').strip())
    return numbers(found[1]) if found else None


def where_pub_writes(app):
    """APP, and for a member of a pub workspace the folders above it: one of those has the pubspec.lock and the list of packages of all members"""
    member = re.search(r'(?m)^resolution:\s*workspace\b', read(app / 'pubspec.yaml'))
    return [*up_to_the_repository(app)] if member else [app]


def lock(app):
    """The project's pubspec.lock"""
    for folder in where_pub_writes(app):
        text = read(folder / 'pubspec.lock')
        if text:
            return text
    return ''


def asked(app):
    """What the project's files ask for: at least this Flutter and this Dart, less than that Dart, and the versions in the lock"""
    pubspec, locked = read(app / 'pubspec.yaml'), lock(app)

    def said(text, block, name):
        found = in_block(text, block, ASKS[name], blank_lines=False)
        return found[1] if found else ''

    def least(texts):
        return max((one for one in (bound(text, '>') for text in texts) if one), default=(0,))
    flutter = [said(locked, 'sdks', 'flutter'), said(pubspec, 'environment', 'flutter')]
    own = said(pubspec, 'environment', 'sdk')
    below = bound(own, '<')
    if below == (3, 0, 0) and (bound(own, '>') or (0,)) >= (2, 12, 0):
        below = None                    # Dart 3 reads "<3.0.0" of a package with null safety as "<4.0.0" itself
    return {'flutter': least(flutter), 'dart': least([said(locked, 'sdks', 'dart'), own]), 'below': below, 'lock_flutter': bound(flutter[0], '>'),
            'locked': dict(re.findall(r'(?m)^  "?(\w+)"?:\n(?:    .*\n)*?    version: "([^"]+)"', locked))}


# ---------------------------------------------------------------- the choice
def line_of(version):
    return version.rsplit('.', 1)[0]


def dots(version):
    return '.'.join(map(str, version))


def current(lines, releases, day):
    """Of LINES, oldest first, the newest that had been out for a month on DAY ('2024-10-02'), or None"""
    before = (datetime.date.fromisoformat(day) - datetime.timedelta(days=30)).isoformat() if day else ''
    came = {line: min(one['date'] for version, one in releases.items() if line_of(version) == line) for line in lines}
    return next((line for line in reversed(lines) if came[line] <= before), None)


def last_change(app):
    """The day of the last commit that changed pubspec.yaml, or None"""
    day = git(app, 'log', '-1', '--format=%cs', '--', 'pubspec.yaml').strip()
    return day if re.fullmatch(r'\d{4}-\d\d-\d\d', day) else None


def span(constraint):
    """(the first version, the first one after it that does not fit) of a constraint: 0.20.2, ^0.20.2, '>=0.19.0 <0.21.0'. None for one that is not known here"""
    text = (constraint or '').strip()
    found = re.fullmatch(r'(\^?)(\d+)\.(\d+)\.(\d+)(?:\+\w+)?', text)
    if found:
        first = tuple(map(int, found.groups()[1:]))
        return first, ((0, first[1] + 1, 0) if first[0] == 0 else (first[0] + 1, 0, 0)) if found[1] else (*first, 0)
    if re.fullmatch(r'(?:[<>]=?\s*\d+\.\d+\.\d+\s*)+', text):
        return bound(text, '>') or (0,), bound(text, '<') or (float('inf'),)
    return None


def with_its_intl(app, versions):
    """Of VERSIONS those whose flutter_localizations takes the intl that the project APP asks for: `pub get` refuses any other. All, when the project does not say or none fits."""
    pubspec = read(app / 'pubspec.yaml')
    asks = re.findall(r'''(?m)^  intl:[ \t]*["']?([^"'#\n]+)''', pubspec)
    wanted = span(asks[0]) if len(asks) == 1 and re.search(r'(?m)^  flutter_localizations:', pubspec) else None      # two: an override, which pub follows
    if not wanted:
        return versions
    held_ones = held()['releases']
    spans = {version: span(held_ones[version]['intl']) for version in versions}
    return [version for version in versions if max(wanted[0], spans[version][0]) < min(wanted[1], spans[version][1])] or versions


def choose(app):
    """(release, why) for the project APP"""
    releases = held()['releases']
    order = sorted(releases, key=numbers)
    newest = {line_of(version): version for version in order}
    wants, name, note = asked(app), named(app) or submodule(app), ''
    if name and wants['lock_flutter'] and numbers(name) < wants['lock_flutter']:
        note = '. The project names %s, but its pubspec.lock needs %s or newer' % (name, dots(wants['lock_flutter']))
    elif name:
        return name, 'the project names it'
    asks = in_block(read(app / 'pubspec.yaml'), 'environment', NAMES, blank_lines=False)
    if not name and asks and re.search(r'\d-', asks[1]):
        raise Fail('%s asks for a Flutter from the main or beta channel (flutter: %s), and flb has the stable releases only. If the app builds with one of them, name it: --flutter X.Y.Z' % (app, asks[1]))
    able = [version for version in order if numbers(version) >= wants['flutter'] and numbers(releases[version]['dart']) >= wants['dart']
            and (wants['below'] is None or numbers(releases[version]['dart']) < wants['below'])]
    if not able:
        raise Fail('%s asks for Flutter %s and Dart %s or newer%s; flb knows Flutter %s to %s, and none of them fits. --flutter X.Y.Z takes one all the same'
                   % (app, dots(wants['flutter']), dots(wants['dart']), ', and a Dart below %s' % dots(wants['below']) if wants['below'] else '', order[0], order[-1]))
    able = with_its_intl(app, able)
    alike = {}
    for version in able:
        fixed = {package: at for package, at in releases[version]['fixes'].items() if package in wants['locked']}
        share = sum(wants['locked'][package] == at for package, at in fixed.items()) / len(fixed) if len(fixed) >= 3 else 0
        if share >= 0.7:
            alike[line_of(version)] = max(share, alike.get(line_of(version), 0))
    wrote = [line for line in alike if alike[line] == max(alike.values())]
    checks = [version for version in able if version in in_workflows(app) and (not wrote or line_of(version) in wrote)]
    if len(checks) == 1:
        if not wrote:
            return checks[0], 'the workflows of its repository take it' + note
        return checks[0], 'its pubspec.lock was written by Flutter %s%s, and the workflows of its repository take %s%s' % (
            ' or '.join(wrote), ', which fix the same versions' if len(wrote) > 1 else '', checks[0], note)
    if len(wrote) == 1:
        return newest[wrote[0]], 'its pubspec.lock was written by Flutter %s%s' % (wrote[0], note)
    first = {package: at for package, at in releases[order[0]]['fixes'].items() if wants['locked'].get(package)}
    older = len(first) >= 3 and all(numbers(wants['locked'][package]) <= numbers(at) for package, at in first.items())
    day = last_change(app)
    lines = wrote or list(dict.fromkeys(map(line_of, able)))
    line = None if older else current(lines, releases, day)
    if wrote:
        return newest[line or lines[0]], 'its pubspec.lock was written by Flutter %s, which fix the same versions%s' % (' or '.join(wrote), note)
    because = 'It was current when pubspec.yaml was last changed (%s)' % day if line else 'It is the oldest that has what pubspec.yaml asks for' + (', because pubspec.lock is from a still older one' if older else '')
    return newest[line or lines[0]], ('this is a GUESS, right in about half of the cases: the project names no Flutter release, and no pubspec.lock shows one. %s%s. '
                                      'To name one: --flutter X.Y.Z, or a file .fvmrc with {"flutter": "X.Y.Z"}' % (because, note))
