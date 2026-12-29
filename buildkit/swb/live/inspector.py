"""What flb hears of a running React Native or Expo app, and of its Metro: the inspector socket that React Native opens for its developer tools, Metro's answers, and what a
mistake says about its place. refresh.py follows the saves with it."""
import base64
import json
import os
import re
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# Put into the running app: it says which update it ran, what React refreshed, whose state began again, and what was thrown.
HOOK = Path(__file__).with_name('app') / 'refresh.js'
STILL_S = 120  # flb's own thread asks nobody for longer than this: it stands still


class Gone(Exception):
    """The other end of a socket has closed it."""


def fell(error):
    """What went wrong in flb itself, and where in this folder."""
    line, at = None, error.__traceback__
    while at:
        code = Path(at.tb_frame.f_code.co_filename)
        line, at = '%s line %d' % (code.name, at.tb_lineno) if code.parent == Path(__file__).parent else line, at.tb_next
    return 'flb itself ran into an error while it followed the app (%s%s%s)' % (
        type(error).__name__,
        ': ' + str(error).strip().splitlines()[0][:200] if str(error).strip() else '',
        ', ' + line if line else '',
    )


class Socket:
    """A web socket to this machine, for text."""

    def __init__(self, port, path, seconds=5):
        self.lock = threading.Lock()
        try:
            self.s = socket.create_connection(('127.0.0.1', port), seconds)
        except OSError as error:
            raise Gone(str(error))
        host = '127.0.0.1:%d' % port
        key = base64.b64encode(os.urandom(16)).decode()
        try:
            self.s.sendall(
                (
                    'GET %s HTTP/1.1\r\nHost: %s\r\nOrigin: http://%s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n'
                    % (path, host, host, key)
                ).encode()
            )
            self.f = self.s.makefile('rb')
            first = self.f.readline()
            if b' 101 ' not in first:
                raise Gone('%s: %s' % (path.split('?')[0], first.decode('latin-1').strip() or 'no answer'))
            while self.f.readline() not in (b'\r\n', b'\n', b''):
                pass
        except OSError as error:
            self.s.close()
            raise Gone(str(error))
        except Gone:
            self.s.close()
            raise
        self.s.settimeout(None)

    def send(self, what, kind=1):
        data = json.dumps(what).encode() if isinstance(what, dict) else what
        n, mask = len(data), os.urandom(4)
        head = bytes([0x80 | kind]) + (bytes([0x80 | n]) if n < 126 else b'\xfe' + struct.pack('>H', n) if n < 65536 else b'\xff' + struct.pack('>Q', n))
        wide = int.from_bytes(data, 'big') ^ int.from_bytes((mask * (n // 4 + 1))[:n], 'big') if n else 0
        try:
            with self.lock:
                self.s.sendall(head + mask + wide.to_bytes(n, 'big'))
        except OSError as error:
            raise Gone(str(error))

    def _exactly(self, n):
        data = self.f.read(n)
        if len(data) < n:
            raise Gone('closed')
        return data

    def receive(self):
        """The next message as a dict (or None for one that is no JSON)."""
        whole = b''
        try:
            while True:
                a, b = self._exactly(2)
                kind, n = a & 15, b & 127
                if n > 125:
                    n = int.from_bytes(self._exactly(2 if n == 126 else 8), 'big')
                data = self._exactly(n)
                if kind == 8:
                    raise Gone(data[2:].decode('utf-8', 'replace') or 'closed')
                if kind == 9:
                    self.send(data, 10)
                if kind > 7:
                    continue
                whole += data
                if a & 128:
                    break
        except (OSError, ValueError) as error:
            raise Gone(str(error))
        try:
            said = json.loads(whole)
        except ValueError:
            return None
        return said if isinstance(said, dict) else None

    def close(self):
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()


def ask(port, path, body=None, seconds=10):
    """An answer of Metro as JSON, or None. No proxy: it is this machine's own port."""
    request = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (port, path), data=None if body is None else json.dumps(body).encode(), headers={'Content-Type': 'application/json'} if body is not None else {}
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=seconds) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError, urllib.error.URLError):
        return None


def compile_errors(body, find=lambda name: None):
    """The errors of Metro's /hot message `error`, as [{file, line, column, message}]. FIND gives the file of a name below the project's root."""
    said = re.sub(r'\x1b\[[0-9;]*m', '', str(body.get('message') or ''))
    first = (body.get('errors') or [{}])[0] or {}
    path = re.search(r'(/[^\n:*?"<>|]+?\.[A-Za-z]+): ', said) or re.search(r' from (/[^\n:]+): ', said)
    file = body.get('filename') or first.get('filename') or body.get('originModulePath') or path and path[1]
    line = body.get('lineNumber') or first.get('lineNumber')
    column = body.get('column')
    lines = [l for l in said.splitlines() if l.strip()]
    text = lines[0].strip() if lines else str(body.get('type') or 'Metro could not bundle it')
    frame = re.search(r'^\s*> *(\d+) \|', said, re.M)
    at = re.search(r'\((\d+):(\d+)\)\s*$', text)
    if not line and at:
        line, column = int(at[1]), int(at[2])
    if not line and frame:
        line = int(frame[1])
    file = file and (str(file) if os.path.isabs(str(file)) else find(str(file)) or str(file))
    if file:
        for start in ('TransformError ', 'UnableToResolveError ', 'SyntaxError: ', '%s: ' % file):
            text = re.sub(r'^SyntaxError in [^:]+: ', '', text)
            text = text[len(start) :] if text.startswith(start) else text
        text = re.sub(r'^Unable to resolve module (.+?) from .+?:(?= |$)', r'Unable to resolve module \1', text)
    if at:
        text = re.sub(r'\s*\(\d+:\d+\)\s*$', '', text)
    if isinstance(column, int) and column >= 0:
        column += 1
    return [dict(file=file, line=line or None, column=column if line else None, message=text)]


def first_bundle(port, info, bundle_id, seconds=600):
    """Let Metro make the bundle that the app will ask for: the mistakes in it, or []. An app that starts without its JavaScript opens no inspector and takes no
    update when the mistake is mended."""
    root = '.expo/.virtual-metro-entry' if info.get('expo') else 'index.ios' if (Path(info['app_dir']) / 'index.ios.js').is_file() else 'index'
    url = 'http://127.0.0.1:%d/%s.bundle?platform=ios&dev=true&lazy=true&minify=false&inlineSourceMap=false&modulesOnly=false&runModule=true&excludeSource=true&sourcePaths=url-server&app=%s' % (
        port,
        root,
        bundle_id or '',
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=seconds) as answer:
            while answer.read(1 << 20):
                pass
        return []
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read())
        except (OSError, ValueError):
            return []
    except (OSError, ValueError):
        return []
    find = lambda name: next((str(Path(d) / name) for d in (info['app_dir'], info.get('js_root')) if d and (Path(d) / name).is_file()), None)
    # Another entry than ours is no mistake of the person
    return [e for e in compile_errors(body, find) if e['file'] and os.path.isfile(e['file'])] if isinstance(body, dict) else []


def frames(stack):
    """Hermes' and V8's words for a stack as Metro takes them."""
    out = []
    for line in str(stack).splitlines():
        m = re.match(r'\s*at (?:(.*?) \()?(?:address at )?(.*?):(\d+)(?::(\d+))?\)?\s*$', line)
        if m and '://' in m[2]:
            out.append(dict(methodName=m[1] or 'anonymous', file=m[2], lineNumber=int(m[3]), column=max(int(m[4] or 1) - 1, 0)))
    return out[:40]


def place(port, folders, *traces):
    """(file, line, column, elsewhere) of the first line in TRACES that is code of the project: Metro knows where each came from. When there is none, ELSEWHERE
    is the first line of all, in words. The trace of a thrown value that is no Error begins in React Native, which made an error of it; the components above it,
    a trace of their own, name the person's file."""
    asked = [f for trace in traces for f in frames(trace)]
    said = ask(port, '/symbolicate', dict(stack=asked), 10) if asked else None
    first = None
    for f in (said or {}).get('stack') or []:
        file, line = f.get('file'), f.get('lineNumber')
        if not file or not line or '://' in file or not os.path.isabs(file):
            continue
        if '/node_modules/' not in file and any(os.path.realpath(file).startswith(os.path.realpath(d) + os.sep) for d in folders if d):
            return file, line, f['column'] + 1 if isinstance(f.get('column'), int) else None, None
        first = first or '%s:%s' % (re.sub(r'.*/node_modules/', 'node_modules/', file), line)
    return None, None, None, first


def with_place(text, file, line, column, elsewhere):
    """An error as the feed has it. It says so when no line of the project is in the trace."""
    return dict(file=file, line=line, column=column, message=text + ('. No line of this project is in its trace, which begins in %s' % elsewhere if elsewhere else ''))


OTHER_HOOKS = re.compile(r'Rendered (more|fewer) hooks than|Should have a queue|change in the order of Hooks')


class App:
    """The running app, through the inspector socket that React Native keeps open to Metro. HEARD gets what the hook says, and 'cleared' when the JavaScript
    begins again."""

    def __init__(self, port, bundle_id, known, heard, seconds=20):
        self.port = port
        self.heard = heard
        self.answers = {}
        self.number = 0
        self.changed = threading.Condition()
        self.gone = None
        self.hooked = False
        until = time.monotonic() + seconds
        while True:
            ours = [p for p in reversed(self.pages(port)) if p.get('webSocketDebuggerUrl') and bundle_id in (p.get('appId'), p.get('description'), None)]
            # A phone that starts again comes back under its old name
            page = next((p for p in ours if self._key(p) not in known), None) or (ours[0] if ours and time.monotonic() > until - seconds + 2 else None)
            if page:
                break
            if time.monotonic() > until:
                raise Gone('the app has not opened its inspector')
            time.sleep(0.1)
        self.socket = Socket(port, '/' + page['webSocketDebuggerUrl'].split('://', 1)[1].partition('/')[2])
        threading.Thread(target=self._listen, daemon=True).start()
        self.call('Runtime.enable')
        self.call('Runtime.addBinding', name='__flb')

    @staticmethod
    def _key(page):
        return re.sub(r'.*[?&]device=([^&]*).*', r'\1', page['webSocketDebuggerUrl'])

    @staticmethod
    def pages(port):
        return [p for p in ask(port, '/json/list', seconds=3) or [] if isinstance(p, dict)]

    @classmethod
    def known(cls, port):
        return {cls._key(p) for p in cls.pages(port) if p.get('webSocketDebuggerUrl')}

    def _listen(self):
        try:
            while True:
                said = self.socket.receive() or {}
                method, p = said.get('method'), said.get('params') or {}
                if 'id' in said:
                    with self.changed:
                        self.answers[said['id']] = said
                        self.changed.notify_all()
                elif method == 'Runtime.bindingCalled' and p.get('name') == '__flb':
                    try:
                        self.heard(json.loads(p.get('payload') or ''))
                    except ValueError:
                        pass
                elif method == 'Runtime.executionContextsCleared' or method == 'Runtime.executionContextDestroyed':
                    self.hooked = False
                    self.heard(dict(k='cleared'))
                # Before the hook: React Native keeps what was printed for whoever comes later
                elif method == 'Runtime.consoleAPICalled' and p.get('type') == 'error' and not self.hooked:
                    one = (p.get('args') or [{}])[0]
                    if one.get('subtype') == 'error':
                        self.heard(dict(k='printed', stack=str(one.get('description') or '')))
                elif method == 'Runtime.executionContextCreated':
                    self.heard(dict(k='created'))
        except Gone as error:
            with self.changed:
                self.gone = str(error)
                self.changed.notify_all()
            self.heard(dict(k='gone', why=str(error)))
        except Exception as error:  # nobody hears the app any more: without a word every question would wait for nothing
            with self.changed:
                self.gone = fell(error)
                self.changed.notify_all()
            self.heard(dict(k='fell', error=error))

    def call(self, method, seconds=5, **params):
        with self.changed:
            self.number += 1
            number = self.number
        self.socket.send(dict(id=number, method=method, params=params))
        with self.changed:
            if not self.changed.wait_for(lambda: number in self.answers or self.gone, seconds) or self.gone:
                raise Gone(self.gone or '%s was not answered in %d s' % (method, seconds))
            return self.answers.pop(number)

    def run(self, words, seconds=5):
        return ((self.call('Runtime.evaluate', seconds, expression=words, returnByValue=True).get('result') or {}).get('result') or {}).get('value')

    def hook(self, seconds=60):
        """Put the hook in, as soon as React is there."""
        until = time.monotonic() + seconds
        while not self.try_hook():
            if time.monotonic() > until:
                raise Gone(self.NO_REACT % seconds)
            time.sleep(0.05)

    NO_REACT = 'React has not started in the app within %d s'

    def try_hook(self, seconds=5):
        self.hooked = self.run(HOOK.read_text(), seconds) == 'on'
        return self.hooked

    def speaks(self):
        """Whether the app says anything at all."""
        try:
            self.run('1', 1)
            return True
        except Gone:
            if self.gone:
                raise
            return False

    def begins(self, long):
        """Whether the bundle is there and runs. A large one takes many seconds, in which nothing is answered; after LONG no answer is no sign of it any
        more."""
        try:
            return self.run("typeof globalThis.__d === 'function'", 1) is True
        except Gone:
            return not (self.gone or long)

    def bring(self, codes, seconds=30):
        """The app runs what Metro sent while it could not hear: CODES, [[number, key, code, url]]. How often it has run each by now, by key."""
        said = self.run('__flbHook.bring(%s)' % json.dumps(codes), seconds)
        try:
            return {str(k): int(n) for k, n in json.loads(said).items()}
        except (TypeError, ValueError, AttributeError):
            return {}

    BUNDLE = """(function () { var m = globalThis.nativeModuleProxy && nativeModuleProxy.SourceCode || globalThis.__turboModuleProxy && __turboModuleProxy('SourceCode'), c = m && (m.getConstants ? m.getConstants() : m); return c && c.scriptURL || null; })()"""

    # Whether React has put a page of the app on the screen. The error page is a root of its own and does not count: one of the first children has one of these names, in React Native and in Expo's own one.
    # (React Native's notes at the bottom of a page stand beside the page in the app's root, never in front of it.)
    UP = """(function () {
      var D = globalThis.__REACT_DEVTOOLS_GLOBAL_HOOK__; if (!D || !D.getFiberRoots) return true;
      var errors = function (f) {
        for (var i = 0; f && i < 200; f = f.child, i++) { var t = f.type; if (typeof t === 'function' && /^(_?LogBox(InspectorContainer|PolyfillDOM)|ErrorToastContainer)$/.test(t.displayName || t.name || '')) return true; }
        return false;
      };
      return [...D.renderers.keys()].some(function (id) { return [...D.getFiberRoots(id)].some(function (r) { return r.current.child && r.current.child.child && !errors(r.current); }); });
    })()"""

    def has_hook(self):
        """Whether the JavaScript that runs now has the hook. React Native says one restart in two words (executionContextDestroyed, then
        executionContextsCleared): the second one comes when the hook is in already."""
        for _ in range(3):
            try:
                self.hooked = self.run('!!globalThis.__flbHook', 1) is True
                return self.hooked
            except Gone:
                if self.gone:
                    break
        self.hooked = False
        return False

    def up(self):
        return self._true(self.UP, 1)  # asked again at the next look: between two JavaScripts nothing is answered

    def down(self):
        """The app says itself that no page of it is there. One that is busy has said nothing."""
        try:
            return self.run(self.UP, 3) is False
        except Gone:
            return False

    def begun(self, names):
        """Whether these files of the app have run."""
        return self._true(
            '(function (names) { var on = {}; __r.getModules().forEach(function (m) { if (m && m.isInitialized) on[m.verboseName] = true; }); return names.every(function (n) { return on[n]; }); })(%s)'
            % json.dumps([n for n in names if n])
        )

    def has(self, names):
        """Whether one of these files is a part of the JavaScript that runs, by the names that Metro gives them. An app that does not answer has not said no."""
        try:
            return (
                self.run(
                    '(function (names) { var there = false; __r.getModules().forEach(function (m) { if (m && names.indexOf(m.verboseName) >= 0) there = true; }); return there; })(%s)'
                    % json.dumps(names),
                    3,
                )
                is not False
            )
        except Gone:
            return True

    def _true(self, words, seconds=3):
        try:
            return self.run(words, seconds) is True
        except Gone:
            return False  # busy, or nothing runs there at this moment. An app that has ended says so in a word of its own

    def bundle(self):
        return self.run(self.BUNDLE)

    def runs_for(self):
        """For how many seconds this JavaScript runs, by the word that Metro writes at the top of each bundle. 0 when it does not say."""
        try:
            said = self.run("(function () { var b = globalThis.__BUNDLE_START_TIME__, n = globalThis.nativePerformanceNow; return typeof b === 'number' ? (n ? n() : Date.now()) - b : 0; })()", 1)
        except Gone:
            return 0
        return said / 1000 if type(said) in (int, float) and 0 < said < 1000 * STILL_S else 0

    def close(self):
        self.gone = self.gone or 'closed'
        self.socket.close()
