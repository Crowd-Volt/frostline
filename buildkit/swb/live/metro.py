"""Metro, the server that hands a React Native or Expo debug build its JavaScript: is one running for this project, one of flb's own, and which files are Metro's to bring.

A debug build holds no JavaScript itself, so it shows a red page or Expo's launcher when nobody answers."""
import ctypes
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import kept

PORTS = (8081, 8082, 8083, 8084)  # Metro's own, and what Expo takes when that one is in use
START_S = 120  # Metro of a large project reads all of node_modules before it answers


def _of_this_account(port):
    """Whether a program of this account listens on PORT of this machine. Another account's server could name any project as its own."""
    for table in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            word = row.split()
            if word[3] == '0A' and int(word[1].rsplit(':', 1)[1], 16) == port and int(word[7]) == os.getuid():
                return True
    return False


def gone(folders, port):
    """Whether the Metro that served one of FOLDERS on PORT is there no more: nobody of this account listens there, or it serves another project now. One that
    is slow to answer is still there."""
    if not _of_this_account(port):
        return True
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:%d/status' % port, timeout=3) as answer:
            root = answer.headers.get('X-React-Native-Project-Root') or ''
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False
    return os.path.realpath(urllib.parse.unquote(root)) not in {os.path.realpath(folder) for folder in folders if folder}


def running(folders, ports=None):
    """The port of a Metro that serves one of FOLDERS (the app's, or the workspace's root), or None. Metro says which project it serves in a header of its
    /status page (Expo, and React Native from 0.74 on); one that does not say it is not taken."""
    own = {os.path.realpath(folder) for folder in folders if folder}
    said = os.environ.get('RCT_METRO_PORT', '')
    ports = ports or ((int(said),) if said.isdigit() and 0 < int(said) < 65536 else PORTS)
    ask = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for port in ports:
        if not _of_this_account(port):
            continue
        try:
            with ask.open('http://127.0.0.1:%d/status' % port, timeout=3) as answer:
                root, text = answer.headers.get('X-React-Native-Project-Root') or '', answer.read(100)
        except (OSError, ValueError, urllib.error.URLError):
            continue
        if text.strip() == b'packager-status:running' and root and os.path.realpath(urllib.parse.unquote(root)) in own:
            return port
    return None


def free_port():
    """A port that nothing on this machine listens on, first those that Metro and Expo take themselves. The phone sees it as 8081 whatever it is."""
    for port in (*PORTS, 0):
        try:
            for family, host in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET, ''), (socket.AF_INET6, '::')):
                with socket.socket(family, socket.SOCK_STREAM) as s:
                    if family == socket.AF_INET6:
                        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind((host, port))
                    port = port or s.getsockname()[1]
            return port
        except OSError as error:
            if error.errno not in (98, 13):
                return port  # no IPv6 here: nothing listens there either
    raise OSError('no free port for Metro')


def environment(env):
    """What the project's Metro needs beside a phone: CI goes, with it Metro watches no file; no Bonjour, which would hold UDP 5353 and keep a phone from
    starting; `localhost` is 127.0.0.1, where the phone reaches it. What is only for flb's own tools goes too: Metro is the person's program."""
    kept = {k: v for k, v in env.items() if k != 'CI' and not k.startswith(('FL_', 'FLB_', 'BKIT', 'FROSTLINE_', 'NODE_CHANNEL_')) and k != 'CONFIG_SITE'}
    return dict(
        kept, EXPO_UNSTABLE_BONJOUR='0', EXPO_NO_TELEMETRY=env.get('EXPO_NO_TELEMETRY', '1'), NODE_OPTIONS=(env.get('NODE_OPTIONS', '') + ' --dns-result-order=ipv4first').strip(), BROWSER='none'
    )


class Metro:
    """The project's own Metro; FRESH: without what it kept, since it does not notice a changed Babel configuration. It runs the project's code as the person who typed `flb dev`, as on a Mac, and ends with flb."""

    def __init__(self, folder, above, expo, env, log, seconds=START_S, fresh=False):
        self.app = Path(folder)
        self.log = Path(log)
        self.port = free_port()
        self.since = time.time()
        node = shutil.which('node', path=env['PATH']) or 'node'
        env = environment(env)

        def where(package):
            r = subprocess.run(
                [node, '-e', "console.log(require('path').dirname(require.resolve(process.argv[1] + '/package.json', {paths: [process.cwd()]})))", package],
                cwd=str(self.app),
                env=env,
                capture_output=True,
                text=True,
            )
            if r.returncode:
                raise OSError('%s is not installed in %s' % (package, self.app))
            return Path(r.stdout.strip().splitlines()[-1])

        root = where('expo') if expo else where('react-native')
        self.log.parent.mkdir(parents=True, exist_ok=True)
        began, folders = time.monotonic(), [self.app, above]
        for tries in range(4):
            if expo:
                command = [node, str(root / 'bin' / 'cli'), 'start', '--localhost', '--port', str(self.port)] + (['--dev-client'] if self._has('expo-dev-client') else []) + ['--clear'] * fresh
            else:
                command = [node, str(root / 'cli.js'), 'start', '--host', '127.0.0.1', '--port', str(self.port)] + ['--reset-cache'] * fresh
            started = threading.Event()
            self.waits = threading.Thread(target=self._run, args=(command, env, started), daemon=True)
            self.waits.start()
            started.wait()
            if self.p is None:
                raise self.why
            while (there := running(folders, (self.port,))) is None and self.p.poll() is None:
                if time.monotonic() - began > seconds:
                    self.end()
                    raise OSError('the project\'s Metro did not answer within %d s: %s' % (seconds, self.trouble()))
                time.sleep(0.1)
            if there and self.p.poll() is None:
                break
            if tries == 3 or not self._port_was_taken():
                raise OSError('the project\'s Metro ended while it started: %s' % self.trouble())
            # Another Metro began in the same moment and was faster
            self.end()
            self.port = free_port()
        self.took = time.monotonic() - began

    def _has(self, package):
        try:
            own = json.loads((self.app / 'package.json').read_text())
        except (OSError, ValueError):
            return False
        return any(package in (own.get(k) or {}) for k in ('dependencies', 'devDependencies'))

    def _run(self, command, env, started):
        """In a thread that lives as long as Metro does: the kernel's promise of _ends_with_flb is for the thread that started it."""
        self.p = self.why = None
        try:
            with kept.private(self.log, 'wb') as out:
                self.p = subprocess.Popen(command, cwd=str(self.app), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=_ends_with_flb)
        except OSError as error:
            self.why = error
        started.set()
        if self.p:
            self.p.wait()

    def trouble(self):
        try:
            lines = [re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', l).strip() for l in self.log.read_text(errors='replace').splitlines()]
        except OSError:
            lines = []
        lines = [l for l in lines if l]
        return next((l for l in lines if re.search(r'error|cannot|not found|EADDR', l, re.I)), lines[-1] if lines else 'it said nothing') + ' (%s)' % self.log

    def _port_was_taken(self):
        try:
            said = self.log.read_text(errors='replace')
        except OSError:
            return False
        # "Another process is running on port 8081": React Native 0.88.2
        return bool(re.search(r'EADDRINUSE|address already in use|running on port {0}\b|port {0} is (running|being used|already)'.format(self.port), said, re.I))

    def runs(self):
        return self.p.poll() is None

    def end(self):
        """Metro and its workers, and wait until none is left."""
        for number, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 2)):
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                self.p.poll()
                try:
                    os.killpg(self.p.pid, number)
                except (ProcessLookupError, PermissionError):
                    self.waits.join(2)
                    return  # the other thread has seen its end, too
                number = 0
                time.sleep(0.02)


def _ends_with_flb():
    """In the new process, before Metro: the kernel ends it when flb is killed without a chance to do it (its workers end with it)."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)


CONFIGS = re.compile(r'(babel|metro)\.config\.(js|cjs|mjs|json|ts)|\.babelrc(\.(js|cjs|json))?')          # Metro reads them once, when it starts
NATIVE = {'.swift', '.m', '.mm', '.h', '.hpp', '.c', '.cc', '.cpp', '.cxx', '.s', '.metal', '.plist', '.entitlements', '.storyboard', '.xib', '.strings', '.xcstrings', '.json', '.podspec', '.xcconfig', '.pbxproj',
          '.png', '.pdf', '.svg', '.ttf', '.otf', '.lock', '.rb', '.modulemap', '.xcprivacy', '.caf', '.wav', '.mp3', '.patch'}
NATIVE_NAMES = {'Podfile', 'Gemfile', 'package.json', 'pnpm-lock.yaml', 'bun.lockb', 'react-native.config.js', 'app.plugin.js'}


def native(folder, file, named=()):
    """Whether the native build reads FILE, or may: then Metro alone cannot bring its change. NAMED: the files that the native project itself names, wherever they lie"""
    path, name = os.path.abspath(str(file)), os.path.basename(str(file))
    inside = os.path.relpath(path, os.path.abspath(str(folder))).split(os.sep)
    if inside[0] == 'ios':
        return not {'Pods', 'build'} & set(inside[1:-1])
    if path in named or inside[0] == 'plugins' or any(part.endswith(('.xcassets', '.icon')) for part in inside):
        return True
    return os.path.splitext(name)[1] in NATIVE or name in NATIVE_NAMES or name.startswith(('app.config.', '.env')) or name.endswith('.plugin.js')


BUNDLED = ('.json', '.png', '.svg', '.ttf', '.otf', '.wav', '.mp3', '.caf', '.pdf')


def only_tools_read(file):
    """What TypeScript and editors read, and Expo writes when it starts: neither the native build nor the bundle has it."""
    return bool(re.fullmatch(r'(ts|js)config(\..+)?\.json|expo-env\.d\.ts|eas\.json', os.path.basename(str(file))))


def written_by_tools(file, metro=None):
    """Whether FILE is one that Expo writes itself when it starts: nobody has saved it. Expo makes expo-env.d.ts anew each time, and says in its words when it
    completed a tsconfig.json."""
    name = os.path.basename(str(file))
    if name == 'expo-env.d.ts':
        return True
    if not metro or not only_tools_read(file):
        return False
    try:
        return metro.since - 1 <= os.stat(file).st_mtime <= metro.since + metro.took + 5 and name in metro.log.read_text(errors='replace')
    except OSError:
        return False


def may_be_bundled(folder, file):
    """A picture, a font or a table that flb's own rule counts as native, and that JavaScript may as well have asked for: Metro is asked first. Not what the
    native project or the app's configuration names."""
    p = os.path.abspath(str(file))
    name = os.path.basename(p)
    if only_tools_read(p):
        return True
    if not name.endswith(BUNDLED) or name in ('package.json', 'app.json', 'package-lock.json') or name.startswith(('app.config.', 'expo-module.')):
        return False
    if p.startswith(os.path.join(os.path.abspath(str(folder)), 'ios') + os.sep) or any(part.endswith(('.xcassets', '.icon')) for part in p.split(os.sep)):
        return False
    for config in ('app.json', 'app.config.js', 'app.config.ts', 'react-native.config.js', 'package.json'):
        try:
            if name in (Path(folder) / config).read_text():
                return False
        except (OSError, UnicodeDecodeError):
            continue
    return True
