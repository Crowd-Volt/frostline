"""A release of Flutter, ready to build iOS simulator apps on this machine, in a folder of flb's own.

It is a clone of the release's tag, checked against the commit in releases.json before anything in it runs. A Flutter of the user's own is never used or changed.
Flutter's own tool then brings the rest by itself: Dart, the programs of its engine for this machine, fonts. It asks for them here (Store) and gets only what has
the sum in releases.json. On Linux it leaves out the engine for iOS, which install() puts where a Mac's Flutter has it. All of it comes from Flutter's own addresses.

What is not checked against a list of ours: the Dart packages of Flutter's tool and of the app, which `dart pub` fetches from pub.dev and compares with the sums that
pub.dev and the project's pubspec.lock name."""
import collections
import contextlib
import fcntl
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path
from urllib.parse import unquote

from flutter import releases
from listen import Fail, run, say

HERE = Path(__file__).resolve().parent
GIT = 'https://github.com/flutter/flutter.git'
STORAGE = 'https://storage.googleapis.com'
SERVED, ENGINE = 'flutter_infra_release/', 'flutter_infra_release/flutter/%s/%s'
IOS = ('ios', 'ios-profile', 'ios-release')
# Flutter's tool runs as if on a Mac and looks for sysctl only on PATH, and the folder where Linux has it is not on everybody's.
SYSTEM = ('/usr/local/sbin', '/usr/sbin', '/sbin')
Sdk = collections.namedtuple('Sdk', 'root version engine')


def call(what, command, log, **more):
    """Run COMMAND; when it fails say WHAT did not work"""
    try:
        run(command, log, **more)
    except Fail as failure:
        raise Fail(str(failure).replace('the build failed.', '%s did not work.' % what, 1)) from failure


def digest(path):
    found = hashlib.sha256()
    with open(path, 'rb') as stream:
        while part := stream.read(1 << 20):
            found.update(part)
    return found.hexdigest()


# ---------------------------------------------------------------- downloads
class Store:
    """Flutter's storage, on this machine: what flutter/releases.json has a sum for, fetched and compared, and nothing else"""
    def __init__(self, folder, engine, log):
        known = releases.held()
        self.sums = {**known['others'], **{ENGINE % (engine, name): one for name, one in zip(known['archives'], known['engines'][engine]) if one}}
        self.folder, self.log, self.refused, self.one_at_a_time = Path(folder), log, [], threading.Lock()
        self.source = (os.environ.get('FLUTTER_STORAGE_BASE_URL') or STORAGE).rstrip('/')

    def file(self, path):
        """The file for PATH with the right sum, or None when no sum is known. It is fetched only once."""
        if path not in self.sums:
            self.refused.append(path)
            return None
        kept = self.folder / path.replace('/', '-')
        with self.one_at_a_time:
            if not kept.is_file():
                self.folder.mkdir(parents=True, exist_ok=True)
                part = kept.with_name(kept.name + '.part')
                call('fetching %s/%s' % (self.source, path), ['curl', '-fsSL', '--retry', '3', '-o', part, '%s/%s' % (self.source, path)], self.log)
                found = digest(part)
                if found != self.sums[path]:
                    part.unlink()
                    raise Fail('%s/%s has the sha256 %s, and swb/flutter/releases.json has %s' % (self.source, path, found, self.sums[path]))
                part.replace(kept)
        return kept

    def __enter__(self):
        store = self

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    file, why = store.file(unquote(self.path).lstrip('/').partition('?')[0]), 'flb has no sum for this file'
                except Fail as failure:
                    file, why = None, str(failure)
                    store.refused.append(why)
                if not file:
                    self.send_error(404, why.splitlines()[0][:200])
                    return
                self.send_response(200)
                self.send_header('Content-Length', str(file.stat().st_size))
                self.end_headers()
                if self.command != 'HEAD':
                    with open(file, 'rb') as stream:
                        shutil.copyfileobj(stream, self.wfile, 1 << 20)
            do_HEAD = do_GET

            def log_message(self, *_):
                pass
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Answer)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = 'http://127.0.0.1:%d' % self.server.server_port
        return self

    def __exit__(self, kind, error, _):
        self.server.shutdown()
        self.server.server_close()
        if kind and issubclass(kind, Fail) and self.refused:            # Flutter's tool says only that a download failed
            raise Fail('%s\nFlutter asked for something that flb did not give it: %s' % (error, '; '.join(dict.fromkeys(self.refused)))) from error


# ---------------------------------------------------------------- a release
def git(root, *words):
    return subprocess.run(['git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', '-C', str(root), *words], stdin=subprocess.DEVNULL, capture_output=True, text=True)


def check(root, commit):
    """Stop unless ROOT is a clone at COMMIT in which no file of Flutter's was changed"""
    head, changed = git(root, 'rev-parse', 'HEAD'), git(root, 'status', '--porcelain', '--untracked-files=no')
    if head.returncode or head.stdout.strip() != commit:
        raise Fail('%s is at the commit %s and not at %s, the one of this release; delete it and build again' % (root, head.stdout.strip() or '?', commit))
    if changed.returncode or changed.stdout.strip():
        raise Fail('files in %s were changed (%s); delete it and build again' % (root, (changed.stdout or changed.stderr).strip()[:300]))


def environment(root, store=None):
    """What Flutter's tool gets: the release in ROOT and nothing of another one"""
    env = {name: value for name, value in os.environ.items() if not name.startswith('FLUTTER_') or name in ('FLUTTER_STORAGE_BASE_URL',)}
    path = [str(root / 'bin'), str(root / 'bin/cache/dart-sdk/bin'), *filter(None, env.get('PATH', os.defpath).split(os.pathsep))]
    env.update(FLUTTER_ROOT=str(root), PATH=os.pathsep.join(path + [one for one in SYSTEM if one not in path]))
    for name, value in (('PUB_CACHE', str(Path.home() / '.pub-cache')), ('FLUTTER_SUPPRESS_ANALYTICS', 'true'), ('CI', '1'), ('LANG', 'C.UTF-8')):
        env.setdefault(name, value)
    if store:
        env['FLUTTER_STORAGE_BASE_URL'] = store.address
    return env


def answer(root, env):
    """(version, engine) that the release in ROOT says it is. Its first start brings Dart and may say more before and after."""
    said = subprocess.run([str(root / 'bin/flutter'), '--version', '--machine'], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, cwd=root)
    try:
        found, _ = json.JSONDecoder().raw_decode(said.stdout[said.stdout.index('{'):])
        return found['frameworkVersion'], found['engineRevision']
    except (ValueError, KeyError) as error:
        raise Fail('Flutter in %s does not start:\n%s' % (root, '\n'.join((said.stdout + said.stderr).strip().splitlines()[-15:]))) from error


def unpack(archive, folder):
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    with zipfile.ZipFile(archive) as packed:
        for one in packed.infolist():
            made = packed.extract(one, folder)
            mode = (one.external_attr >> 16) & 0o777
            if mode:
                os.chmod(made, mode)


def ios_engine(root, engine, store):
    """The engine for iOS, which Flutter's tool fetches only on a Mac. Debug is what is built; podhelper.rb looks into the other two while it writes the pods' project."""
    stamp, folder = root / 'bin/cache/ios-sdk.stamp', root / 'bin/cache/artifacts/engine'
    if stamp.is_file() and stamp.read_text().strip() == engine and all((folder / one / 'Flutter.xcframework').is_dir() for one in IOS):
        return
    for one in IOS:
        unpack(store.file(ENGINE % (engine, one + '/artifacts.zip')), folder / one)
    stamp.write_text(engine)


def shader_files(root, engine, store):
    """The text files that the engine's shader compiler includes, beside it. The archive of Flutter 3.7 for arm64 Linux came without them and was right in all else; the
    one for x64 has them. Flutter's tool has unpacked the compiler by now."""
    path = ENGINE % (engine, 'linux-x64/artifacts.zip')
    for compiler in (root / 'bin/cache/artifacts/engine').glob('linux-*/impellerc'):
        if path in store.sums and not (compiler.parent / 'shader_lib').is_dir():
            with zipfile.ZipFile(store.file(path)) as packed:
                packed.extractall(compiler.parent, [one for one in packed.namelist() if one.startswith('shader_lib/')])


def libraries_of_arm(root):
    """vector_graphics_compiler, which makes an app's SVG pictures small while it is built, opens two libraries of the engine in the folder linux-x64 on every Linux.
    Flutter's tool puts those of an arm64 machine into linux-arm64, so the names lead there. The tool brings them during the build: a link may come before its file."""
    if os.uname().machine == 'aarch64':
        folder = root / 'bin/cache/artifacts/engine/linux-x64'
        folder.mkdir(parents=True, exist_ok=True)
        for name in ('libpath_ops.so', 'libtessellator.so'):
            if not os.path.lexists(folder / name):
                (folder / name).symlink_to('../linux-arm64/' + name)


def size(folder):
    return sum(os.lstat(os.path.join(place, name)).st_size for place, _, names in os.walk(folder) for name in names)


def others(folder, version):
    """A release takes over a gigabyte: say which others lie in FOLDER, and how long nobody used them"""
    rows = [one for one in sorted(folder.glob('[0-9]*'), key=lambda one: releases.numbers(one.name)) if one.name != version and (one / 'bin/cache').is_dir()]
    if rows:
        say('Flutter releases for other projects lie in %s and may be deleted; one that is needed is fetched again: %s' % (folder, ', '.join('%s (%.1f GB)' % (one.name, size(one) / 1e9) for one in rows)))


@contextlib.contextmanager
def held_by_one(path):
    """One build at a time in here; the others wait"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def ready(folder, version, log):
    """(the release VERSION in FOLDER, the environment for its tool), fetched when it is not there. Inside, its tool gets its downloads from a Store."""
    known = releases.held()['releases'].get(version)
    if not known:
        raise Fail('flb knows no Flutter %s. For a stable release, `python3 %s %s` adds it (it reads the release\'s archives once and writes down their sums)' % (version, HERE / 'pin_release.py', version))
    root, engine = Path(folder) / version, known['engine']
    with held_by_one(Path(folder) / ('.%s.lock' % version)):
        fresh = not root.is_dir()
        if fresh:
            say('fetching Flutter %s from its own addresses, once (2 GB on the disk)' % version)
            part = root.with_name('.%s.part' % version)
            shutil.rmtree(part, ignore_errors=True)
            call('fetching Flutter %s' % version, ['git', '-c', 'advice.detachedHead=false', 'clone', '-q', '--depth', '1', '--branch', version, GIT, part], log, env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
            check(part, known['commit'])
            part.replace(root)
        check(root, known['commit'])
        with Store(Path(folder) / ('.%s.downloads' % version), engine, log) as store:
            env = environment(root, store)
            found = answer(root, env)
            if found != (version, engine):
                raise Fail('the Flutter in %s says that it is %s with the engine %s; delete it and build again' % (root, *found))
            ios_engine(root, engine, store)
            libraries_of_arm(root)
            yield Sdk(root, version, engine), env
            shader_files(root, engine, store)
        shutil.rmtree(store.folder, ignore_errors=True)         # nothing reads them after they are unpacked
        if fresh:
            others(Path(folder), version)


# ---------------------------------------------------------------- Flutter's tool, as on a Mac
DEBUG = re.compile(r'\bdebug = (?:const )?BuildInfo\(\s*BuildMode\.debug,\s*null,(.*?)\);', re.S)
MIGRATIONS = re.compile(r'^Future<XcodeBuildResult> buildXcodeProject\(\{\n.*?^\}\) async \{\n(.*?)(?=^  if \(!_checkXcodeVersion\(\)\) \{\n)', re.M | re.S)


def tool_source(root):
    """tool.dart for the release in ROOT. The changes that `flutter build ios` makes to an older project first are the beginning of buildXcodeProject in the release's
    own mac.dart, so each release brings its own list."""
    source, place = (HERE / 'tool.dart').read_text(), root / 'packages/flutter_tools/lib/src/ios'
    text = (place / 'mac.dart').read_text()
    body = MIGRATIONS.search(text)
    if not body or 'ProjectMigration(' not in body[1]:
        raise Fail('%s has another form than flb knows: the changes to older projects were not found' % (place / 'mac.dart'))
    here = 'package:flutter_tools/src/ios/'
    imports = ''.join('%s\n' % re.sub(r"^import '(\.\./|)(?!package:|dart:)", lambda found: "import '" + (here if not found[1] else here[:-4]), line) for line in re.findall(r'^import .*;$', text, re.M))
    before, after = source.split('  // FLB: the beginning of buildXcodeProject\n')
    source = before + body[1].replace('!await globals.isRunningOnBot', 'false') + after         # no report of a crash from here
    taken = re.search(r'factory XcodeProjectInterpreter\.test\(\{(.*?)\}\)', (place / 'xcodeproj.dart').read_text(), re.S)
    if taken and not re.search(r'\bbuild\b', taken[1]):
        source = source.replace('      build: build,\n', '')            # before 3.3 the tool asks for the version of Xcode alone
    debug = DEBUG.search(releases.read(place.with_name('build_info.dart')))
    if debug:
        source = source.replace('flbDebug = BuildInfo.debug;', "flbDebug = BuildInfo(\n  BuildMode.debug,\n  io.Platform.environment['FLB_FLAVOR'],%s);" % debug[1])
    before, after = source.split('// FLB: the imports of mac.dart\n')
    return before + imports + after


def tool(folder, root, env, log):
    """tool.dart, compiled with the packages of the release in ROOT, once"""
    source, dart = tool_source(root), root / 'bin/cache/dart-sdk'
    key = hashlib.sha256(source.encode() + (root / 'bin/cache/flutter_tools.stamp').read_bytes() + str(root).encode()).hexdigest()[:16]
    made = Path(folder) / ('.tool-%s.dill' % key)
    if not made.is_file():
        with tempfile.TemporaryDirectory(dir=folder, prefix='.tool-') as work:
            (Path(work) / 'tool.dart').write_text(source)
            part = Path(work) / 'tool.dill'
            # The tool of a release with Dart 2 has packages from before null safety, which `compile kernel` does not take. Flutter's own start script does it so.
            command = ['compile', 'kernel', '-o', part] if releases.numbers((dart / 'version').read_text()) >= (3,) else ['--disable-dart-dev', '--no-sound-null-safety', '--no-enable-mirrors', '--snapshot=%s' % part]
            call("compiling Flutter's tool", [dart / 'bin/dart', *command, '--packages=%s' % (root / 'packages/flutter_tools/.dart_tool/package_config.json'), Path(work) / 'tool.dart'], log, env=env)
            part.replace(made)
    return [dart / 'bin/dart', made]
