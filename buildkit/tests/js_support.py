"""What the tests of flb dev with JavaScript share: a stand-in for Metro and for the inspector of one app, and a Refresh that listens to it."""
import base64
import contextlib
import hashlib
import json
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from on_time import Timed
from support import load

flb = load('flb')
heard, inspector, metro, refresh = (flb.ours('live.' + name) for name in ('heard', 'inspector', 'metro', 'refresh'))


class Packager:
    """A stand-in for Metro and for the inspector of one app."""

    def __init__(self, root):
        self.root = root
        self.hot = None
        self.debug = None
        self.asked = []
        self.places = {}
        self.there = threading.Condition()
        self.pages, self.evals, self.names = True, 0, {7: 'App.tsx', 8: 'words.ts'}
        self.evaluated = lambda words: 'on'
        # COUNT: what the app has run, by key. TAKES: it runs what flb brings
        self.count = {}
        self.brought = []
        self.takes = True
        self.revision = 1
        self.places_taken = 0
        self.s = socket.create_server(('127.0.0.1', 0))
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        f = c.makefile('rb')
        path = f.readline().split()[1].decode()
        heads = {}
        while (line := f.readline()) not in (b'\r\n', b''):
            k, _, v = line.decode().partition(':')
            heads[k.lower()] = v.strip()
        if 'upgrade' in heads:
            key = base64.b64encode(hashlib.sha1((heads['sec-websocket-key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            c.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n' % key).encode())
            try:
                return self._talk(c, f, path)
            except (BrokenPipeError, ConnectionResetError):         # the other side has closed while it was answered
                return None
        body = f.read(int(heads.get('content-length', 0)))
        answer = b'packager-status:running'
        if path == '/json/list':
            answer = json.dumps([dict(description='dev.bare', webSocketDebuggerUrl='ws://127.0.0.1:%d/inspector/debug?device=new&page=1' % self.port)] if self.pages else []).encode()
        if path == '/symbolicate':
            answer = json.dumps(dict(stack=[self.places.get(x['lineNumber'], dict(file=None)) for x in json.loads(body)['stack']])).encode()
        c.sendall(('HTTP/1.1 200 OK\r\nX-React-Native-Project-Root: %s\r\nContent-Length: %d\r\nConnection: close\r\n\r\n' % (self.root, len(answer))).encode() + answer)
        c.close()

    def _talk(self, c, f, path):
        while True:
            head = f.read(2)
            if len(head) < 2:
                return
            n = head[1] & 127
            n = int.from_bytes(f.read(2), 'big') if n == 126 else int.from_bytes(f.read(8), 'big') if n == 127 else n
            mask, data = f.read(4), f.read(n)
            said = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
            with self.there:
                self.asked.append(said)
                if said.get('type') == 'register-entrypoints':
                    self.hot, first = c, dict(isInitialUpdate=True)
                    self.places_taken += 1
                    self.send(c, dict(type='update-start', body=first))
                    self.send(c, dict(type='update', body=dict(first, revisionId=str(self.revision), added=[], modified=[], deleted=[])))
                    self.send(c, dict(type='update-done', body={}))
                    self.send(c, dict(type='bundle-registered'))
                elif 'method' in said:
                    words = said['params'].get('expression', '') if said['method'] == 'Runtime.evaluate' else None
                    self.debug = c
                    value = self.bring(json.loads(words[len('__flbHook.bring('):-1])) if words and words.startswith('__flbHook.bring(') else self.evaluated(words) if words is not None else None
                    self.send(c, dict(id=said['id'], result=dict(result=dict(value=value))))
                self.there.notify_all()

    def bring(self, codes):
        """The app is handed what Metro sent: it runs the newest text of each module that it has not run."""
        self.brought.append([(number, url) for number, _, _, url in codes])
        newest = {number: key for number, key, _, _ in codes}
        new = [k for k in newest.values() if not self.count.get(k)] if self.takes else []
        if new:
            self.took(*new)
            threading.Timer(0.03, self.draws).start()
        return json.dumps({key: self.count.get(key, 0) for _, key, _, _ in codes})

    def code(self, number, name=None):
        return '__d(function (g) {},%s,[1],"%s",{"%s":[]});' % (number, name or self.names.get(number, 'x.ts'), number)

    def again(self):
        """The JavaScript in the app begins again, and has run nothing."""
        self.count = {}
        self.send(self.debug, dict(method='Runtime.executionContextsCleared'))

    @staticmethod
    def send(c, what):
        data = json.dumps(what).encode()
        n = len(data)
        c.sendall(b'\x81' + (bytes([n]) if n < 126 else b'\x7e' + n.to_bytes(2, 'big') if n < 65536 else b'\x7f' + n.to_bytes(8, 'big')) + data)

    def start(self):
        self.send(self.hot, dict(type='update-start', body=dict(isInitialUpdate=False)))

    def update(self, start=True, **modules):
        """MODULES: number -> name, as Metro's bundler writes them at the end of a module."""
        self.names.update({int(k[1:]): v for k, v in modules.items()})
        self.revision += bool(modules)
        start and self.start()
        self.send(
            self.hot,
            dict(
                type='update',
                body=dict(
                    isInitialUpdate=False,
                    revisionId=str(self.revision),
                    added=[],
                    deleted=[],
                    modified=[dict(module=[int(k[1:]), self.code(k[1:], v)], sourceURL='http://h/%s' % v) for k, v in modules.items()],
                ),
            ),
        )
        self.send(self.hot, dict(type='update-done'))

    def error(self, **body):
        self.start()
        self.send(self.hot, dict(type='error', body=body))

    def ran(self, *ids):
        """The app has run what came for these modules."""
        self.took(*(refresh.Refresh._key(self.code(i)) for i in ids))

    def took(self, *keys):
        all = []
        for key in keys:
            self.evals += 1
            self.count[key] = self.count.get(key, 0) + 1
            all.append([key, self.evals, None])
        self.app(k='took', all=all)

    def thrown(self, name, message, line):
        self.app(k='thrown', evals=self.evals, name=name, message=message, stack='%s\n    at x (http://h/a.bundle:3:9)\n    at App (http://h/a.bundle:%d:9)' % (name, line))

    def app(self, **what):
        self.send(self.debug, dict(method='Runtime.bindingCalled', params=dict(name='__flb', payload=json.dumps(what))))

    def draw(self, empty=False, **root):
        self.app(k='refreshed', evals=self.evals)
        self.app(k='drawn', evals=self.evals, empty=empty, roots=[dict(dict(mounted=True, anew=[], updated=['App']), **root)])

    def draws(self):
        with contextlib.suppress(OSError):                      # the test may be over by then
            self.draw()

    def drawn(self, *ids, **root):
        self.ran(*ids)
        self.draw(**root)

    def printed(self, stack, line):
        self.send(
            self.debug,
            dict(method='Runtime.consoleAPICalled', params=dict(type='error', args=[dict(type='object', subtype='error', description='%s\n    at App (http://h/a.bundle:%d:9)' % (stack, line))])),
        )


class Follow(Timed):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.a, self.b = self.root / 'App.tsx', self.root / 'words.ts'
        for f in (self.a, self.b):
            f.write_text('one')
            os.utime(f, (1, 1))
        self.metro = Packager(self.root)
        self.addCleanup(self.metro.s.close)
        self.said, self.news = [], threading.Condition()
        self.screen = lambda: time.time()

        def evaluated(words):
            return 'http://127.0.0.1:8081/index.bundle?platform=ios' if 'SourceCode' in words else True if 'getFiberRoots(id)' in words else 'on'

        self.metro.evaluated = evaluated
        self.r = refresh.Refresh(self.metro.port, lambda: self.screen(), self.tell, [self.root], 'dev.bare', poll=0.005)
        self.addCleanup(self.r.close)
        self.cleared = 0
        takes = self.r._app

        def app(what, when):
            takes(what, when)
            self.cleared += what.get('k') == 'cleared'

        self.r._app = app
        self.r.started()
        # flb's first look at the page writes down how long the app has needed: what a test sets before that is lost
        self.until(lambda: not self.r.unseen)
        self.assertEqual([s['state'] for s in self.said], ['on'])
        self.said.clear()

    def tell(self, what):
        with self.news:
            self.said.append(what)
            self.news.notify_all()

    def wait(self, *states, seconds=5):
        seconds *= 3 if seconds >= 2 else 1                     # a machine that has much to do
        with self.news:
            self.assertTrue(self.news.wait_for(lambda: [s['state'] for s in self.said][-len(states) :] == list(states), seconds), self.said)
        return self.said[-1]

    def until(self, so, seconds=5):
        end = time.monotonic() + seconds
        while not so():
            self.assertLess(time.monotonic(), end, self.said)
            time.sleep(0.001)

    def save(self, *files):
        with self.news:
            self.said.clear()
        for f in files:
            f.write_text('%s' % time.time())
        return max(os.stat(f).st_mtime for f in files)

    def restart(self, seconds=0.3):
        """The app begins again, React is there after SECONDS, and the screen shows the page then."""
        there = time.time() + seconds
        was = self.metro.evaluated
        hooked = []

        def evaluated(words):
            if time.time() < there:
                return None
            if words == inspector.HOOK.read_text():
                hooked.append(1)
            return bool(hooked) if words == '!!globalThis.__flbHook' else was(words)

        self.metro.evaluated = evaluated
        self.screen = lambda: min(time.time(), there + 0.05)
        heard = self.cleared
        self.metro.again()
        time.sleep(0.03)
        # on a busy machine flb can hear what Metro says next before it hears this, and then it asks for one more restart
        self.until(lambda: self.cleared > heard)
        return there

    def begins(self, seconds, hooked=False):
        """The JavaScript begins again and answers nothing for SECONDS (or, HOOKED, nothing about its page), as one that hangs and as one that needs long."""
        until = [None]
        run = inspector.App.run
        call = inspector.App.call
        self.tried = []

        def quiet():
            return until[0] and time.time() < until[0]

        def runs(app, words, seconds=5):
            if quiet() and (words == '1' or 'getFiberRoots(id)' in words):
                time.sleep(0.05)
                raise inspector.Gone('not answered')
            return run(app, words, seconds)

        def calls(app, method, seconds=5, **params):
            if quiet():
                self.tried += [method]
                time.sleep(0.05)
                raise inspector.Gone('not answered')
            return call(app, method, seconds, **params)

        one = patch.object(inspector.App, 'run', runs) if hooked else patch.object(inspector.App, 'call', calls)
        one.start()
        self.addCleanup(one.stop)
        until[0] = time.time() + seconds
        self.metro.again()
        self.screen = lambda: min(time.time(), until[0] + 0.1)

    def reloads(self):
        return sum(x.get('method') == 'Page.reload' for x in self.metro.asked)

    def reloaded(self, times=1, seconds=4):
        with self.metro.there:
            self.assertTrue(self.metro.there.wait_for(lambda: self.reloads() == times, seconds), (self.reloads(), self.said))

    def nobody_uses(self, name):
        """The app says that it has no file of this name."""
        was = self.metro.evaluated
        self.metro.evaluated = lambda words: '"%s"' % name not in words if 'names.indexOf' in words else was(words)

    def put_back(self, name='App.tsx', number=7):
        """Metro 0.87.4 does this: a listener comes while a change is being bundled. The change goes out, and then everybody who stands there is put back to the
        state before it, which is gone."""
        before = str(self.metro.revision)
        self.metro.update(**{'m%d' % number: name})
        first = dict(isInitialUpdate=True)
        self.metro.send(self.metro.hot, dict(type='update-start', body=first))
        self.metro.send(self.metro.hot, dict(type='update', body=dict(first, revisionId=before, added=[], modified=[], deleted=[])))
        self.metro.send(self.metro.hot, dict(type='update-done', body={}))

    def follows_again(self):
        """The slow way: flb starts the app again, and what is saved then goes the quick way."""
        self.r.before()
        self.r.started()
        self.wait('on')
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.assertEqual(self.wait('working', 'shown')['changed'], ['App.tsx'])
