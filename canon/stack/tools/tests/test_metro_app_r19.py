"""lab 5 r19 (DJ trace audit 11-18, L5-1 / L5-2): `up` says whether the app loaded its JavaScript, the front remembers what
the app's bundle request came to and prewarms the manifest's launchAsset, and `logs` shows the Metro side."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading

_TEMP_DIRS = []
def _tmpdir(prefix='tmp'):
    d = tempfile.mkdtemp(prefix=prefix)
    _TEMP_DIRS.append(d)
    return d
import atexit as _atexit


@_atexit.register
def _clean_tmp_dirs():
    import shutil as _sh
    for d in _TEMP_DIRS:
        _sh.rmtree(d, ignore_errors=True)
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, '..')
sys.path.insert(0, TOOLS)
sys.path.insert(0, HERE)
from test_metro_front_r18 import FakeMetro, free_port  # noqa: E402


class ErrMetro(FakeMetro):
    """a Metro whose bundle cannot be built: a multipart answer whose bundle part says 500 with Metro's JSON error"""
    def serve(self, c):
        try:
            data = b''
            while b'\r\n\r\n' not in data:
                d = c.recv(65536)
                if not d:
                    return
                data += d
            path = data.split(b' ')[1]
            host = [l.split(b':', 1)[1].strip() for l in data.split(b'\r\n') if l.lower().startswith(b'host:')][0]
            if path.startswith(b'/index.bundle'):
                err = json.dumps({'type': 'UnableToResolveError', 'message': 'Unable to resolve module ./nope from App.tsx: \n\nNone of these\n\x1b[31m> 1 |\x1b[39m import'}).encode()
                part = b'--x\r\nX-Http-Status: 500\r\nContent-Type: application/json\r\n\r\n' + err + b'\r\n--x--\r\n'
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: multipart/mixed; boundary="x"\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n'
                          + b'%x\r\n%s\r\n0\r\n\r\n' % (len(part), part))
            elif path == b'/plain':
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: 2\r\n\r\nhi')
            else:
                m = json.dumps({'launchAsset': {'url': 'http://%s/index.bundle?platform=ios&transform.bytecode=1&unstable_transformProfile=hermes-stable'
                                                       % host.decode()}}).encode()
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(m) + m)
        except OSError:
            pass
        finally:
            c.close()


class BareMetro(FakeMetro):
    """a bare React Native packager: no Expo manifest at /"""
    def serve(self, c):
        try:
            c.recv(65536)
            c.sendall(b'HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
        finally:
            c.close()


class FrontApp(unittest.TestCase):
    def start(self, upstream_port, prewarm=False):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # The front binds the first free port of a range and names it in FRONT_PORT_FILE. One port from free_port() was free
        # only when it was looked up: another test could bind it before the front did, and the front then exited at once
        # ("the front did not start" after 10 s with the rest of the file at its usual pace, #2510's check).
        first = free_port()
        while first + 15 > 65535 or first <= upstream_port < first + 16:   # the front refuses a range holding its upstream
            first = free_port()
        port_file = os.path.join(self.tmp.name, 'front.port')
        self.events = os.path.join(self.tmp.name, 'metro-events.jsonl')
        self.prewarm = os.path.join(self.tmp.name, 'metro-prewarm.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_EVENTS_FILE=self.events, FRONT_PORT_FILE=port_file)
        if prewarm:
            env.update(FRONT_PREWARM_FILE=self.prewarm, FRONT_PREWARM_S='20')
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), f'{first}-{first + 15}',
                              f'127.0.0.1:{upstream_port}', os.path.join(self.tmp.name, 'front.log'), '60'],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 10
        while time.time() < end:
            try:
                with open(port_file) as f:
                    port = int(f.read())
                socket.create_connection(('127.0.0.1', port), timeout=1).close()
                return port
            except (OSError, ValueError):
                if p.poll() is not None:
                    self.fail(f'the front exited ({p.returncode}): {self.front_log()}')
                time.sleep(0.05)
        self.fail(f'the front did not start: {self.front_log()}')

    def front_log(self) -> str:
        try:
            with open(os.path.join(self.tmp.name, 'front.log')) as f:
                return f.read()[-2000:]
        except OSError as e:
            return str(e)

    def app(self, port):
        with urllib.request.urlopen('http://127.0.0.1:%d/__frostline/app' % port, timeout=5) as r:
            return json.loads(r.read())

    def rows(self):
        try:
            return [json.loads(l) for l in open(self.events)]
        except OSError:
            return []

    def wait(self, cond, what, s=10):
        end = time.time() + s
        while time.time() < end:
            v = cond()
            if v:
                return v
            time.sleep(0.05)
        self.fail(what)

    def test_a_loaded_bundle_is_remembered(self):
        port = self.start(FakeMetro().port)
        urllib.request.urlopen('http://127.0.0.1:%d/index.bundle?platform=ios' % port, timeout=10).read()
        b = self.wait(lambda: (self.app(port)['bundle'] or {}).get('state') == 'loaded' and self.app(port), 'bundle not loaded')
        self.assertEqual((b['bundle']['status'], b['bundle_active']), (200, 0))
        self.assertGreater(b['bundle']['seconds'], 1.0)
        # the front flips the state first and writes the event row just after (Track.end): wait for the row, do not read it once
        self.wait(lambda: any(r['level'] == 'info' and 'loaded the JavaScript bundle' in r['message'] for r in self.rows()),
                  'no "loaded the JavaScript bundle" event')

    def test_a_dead_metro_is_an_error_row_and_a_failed_bundle(self):
        # bound and never listening: a connection to it is refused, and no other socket (the front's own included) gets its port
        held = socket.socket()
        self.addCleanup(held.close)
        held.bind(('127.0.0.1', 0))
        dead = held.getsockname()[1]
        port = self.start(dead)
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen('http://127.0.0.1:%d/index.bundle?platform=ios' % port, timeout=10)
        b = self.app(port)
        self.assertEqual((b['bundle']['state'], b['bundle_active']), ('failed', 0))
        self.assertIn('nothing answers at 127.0.0.1:%d' % dead, b['bundle']['error'])
        row = self.rows()[-1]
        self.assertEqual((row['level'], row['kind']), ('error', 'metro'))
        self.assertIn('did not get the JavaScript bundle', row['message'])

    def test_metros_own_error_is_kept(self):
        port = self.start(ErrMetro().port)
        urllib.request.urlopen('http://127.0.0.1:%d/index.bundle?platform=ios' % port, timeout=10).read()
        b = self.wait(lambda: (self.app(port)['bundle'] or {}).get('state') == 'failed' and self.app(port)['bundle'], 'no failure')
        self.assertEqual(b['status'], 500)
        self.assertTrue(b['error'].endswith('UnableToResolveError: Unable to resolve module ./nope from App.tsx:'), b['error'])

    def test_the_app_closing_early_is_said(self):
        port = self.start(FakeMetro().port)
        c = socket.create_connection(('127.0.0.1', port), timeout=10)
        c.sendall(b'GET /index.bundle?platform=ios HTTP/1.1\r\nHost: x\r\nAccept: multipart/mixed\r\n\r\n')
        while b'progress' not in c.recv(65536):
            pass
        c.close()                                                  # the DJ client: gone while Metro was still building
        b = self.wait(lambda: (self.app(port)['bundle'] or {}).get('state') == 'failed' and self.app(port)['bundle'], 'no failure')
        self.assertTrue(b['closed_by_app'])
        self.assertIn('the app closed the download', b['error'])

    def test_prewarm_builds_the_launch_asset_variant(self):
        m = FakeMetro()
        port = self.start(m.port, prewarm=True)
        pw = self.wait(lambda: os.path.exists(self.prewarm) and json.load(open(self.prewarm)).get('state') == 'done' and json.load(open(self.prewarm)),
                       'prewarm did not finish')
        self.assertEqual(pw['path'], '/index.bundle?platform=ios')
        self.assertEqual(pw['status'], 200)
        self.assertGreater(pw['seconds'], 1.0)                     # it waited for the slow bundle
        self.assertIsNone(self.app(port)['bundle'])                # the prewarm is not the app's request

    def test_prewarm_names_the_variant_and_metros_error(self):
        self.start(ErrMetro().port, prewarm=True)
        pw = self.wait(lambda: os.path.exists(self.prewarm) and json.load(open(self.prewarm)).get('state') == 'failed' and json.load(open(self.prewarm)),
                       'prewarm did not fail')
        self.assertEqual(pw['variant'], {'transform.bytecode': '1', 'unstable_transformProfile': 'hermes-stable'})
        self.assertIn('Unable to resolve module ./nope', pw['error'])
        self.wait(lambda: any('cannot build the bundle' in r['message'] for r in self.rows()),
                  'prewarm failure event was not recorded')

    def test_a_slow_manifest_is_answered_from_the_held_copy(self):
        class SlowSecond(FakeMetro):
            n = 0

            def serve(self, c):
                head = c.recv(65536, socket.MSG_PEEK)
                if head.split(b' ')[1] == b'/':
                    type(self).n += 1
                    if type(self).n > 1:
                        time.sleep(8)                # busy: slower than the wait
                super().serve(c)
        m = SlowSecond()
        os.environ['FRONT_MANIFEST_WAIT_S'] = '1'
        self.addCleanup(lambda: os.environ.pop('FRONT_MANIFEST_WAIT_S', None))
        port = self.start(m.port, prewarm=True)
        self.wait(lambda: os.path.exists(self.prewarm) and json.load(open(self.prewarm)).get('state') == 'done', 'prewarm did not finish')
        t0 = time.time()
        req = urllib.request.Request('http://127.0.0.1:%d/' % port, headers={'Host': '127.0.0.1:%d' % m.port,
                                                                             'Expo-Platform': 'ios', 'Accept': 'application/expo+json,application/json'})
        with urllib.request.urlopen(req, timeout=6) as r:
            d = json.loads(r.read())
        self.assertLess(time.time() - t0, 3.0)                      # r24: at once, not after MANIFEST_WAIT_S
        self.assertIn(':%d/' % m.port, d['launchAsset']['url'])     # r26: the copy carries Metro's own address, untouched
        req = urllib.request.Request('http://127.0.0.1:%d/' % port, method='HEAD',
                                     headers={'Host': '127.0.0.1:%d' % m.port,
                                              'Expo-Platform': 'ios', 'Accept': 'application/expo+json,application/json'})
        with urllib.request.urlopen(req, timeout=6) as r:
            self.assertEqual(r.status, 200)
        # the front records the request's end after it has sent the answer: wait for the record (a loaded box read it too early)
        self.wait(lambda: self.app(port).get('manifest', {}).get('from_manifest_copy'), 'the manifest request was not recorded as answered from the copy')
        self.wait(lambda: any(r['level'] == 'info' and 'got the held manifest' in r['message'] for r in self.rows()), 'no "got the held manifest" event')

    def test_no_held_copy_still_falls_back_to_one_that_appears_in_the_wait(self):
        """the request arrives before the front's own fetch finished; the request's own Metro answer is slower than
        MANIFEST_WAIT_S while the front's fetch lands inside it: the app gets the copy instead of giving up (r19's
        promise, now keyed)"""
        # r27 re-read fix: the sleeps had a 0.5 s margin (the front's fetch at 2.5 s vs the 3 s wait) and flaked under
        # load. Deterministic: Metro's own fetch is HELD until the app's request is provably in the front's relay, then
        # released (its copy lands seconds before the front's own MANIFEST_WAIT_S); Metro never answers the app's relay,
        # so the fallback fires on the front's own constant, with no clock margin of the test's.
        # r19 flake fix (11-25): the test also depended on the ORDER of the arrivals. (1) The app's request was started as
        # soon as the front listened, so on a loaded box it could reach Metro before the front's own fetch: the roles
        # swapped, the app was answered by Metro and not from the copy. The app's request now starts only once the
        # front's own fetch is in. (2) The front's kick fetch (r24) runs after the app's request was relayed, so it fires
        # only while no copy is held: the release came too soon on a loaded box and `n` stayed 2. The release now waits
        # until the kick's fetch is in too. The two later requests (the app's and the kick's) are interchangeable, so both
        # are parked and neither is told apart by order.
        WAIT = 60       # every wait below is a condition, not a delay: a loaded box only makes it longer, never fail-prone
        class SlowSecondFirstFast(FakeMetro):
            n = 0
            release = threading.Event()
            fetch_seen = threading.Event()
            parked = threading.Event()
            lock = threading.Lock()

            def serve(self, c):
                head = c.recv(65536, socket.MSG_PEEK)
                if head.split(b' ')[1] == b'/':
                    with self.lock:
                        type(self).n += 1
                        n = type(self).n
                    if n == 1:
                        self.fetch_seen.set()
                        self.release.wait(timeout=WAIT)   # the front's own fetch: held until the app's request and the kick are in
                    else:
                        if n == 3:
                            self.parked.set()           # the app's relay and the kick are both in
                        time.sleep(WAIT + 30)           # Metro never starts answering either: the front's fallback answers the app
                super().serve(c)
        m = SlowSecondFirstFast()
        # the front's wait must outlast the kick's arrival at Metro (a thread and a connect after the relay): 6 s, not 3, so that
        # a box at load 100 still has seconds to spare; the test takes that long because the fallback is the front's own timer
        os.environ['FRONT_MANIFEST_WAIT_S'] = '6'
        self.addCleanup(lambda: os.environ.pop('FRONT_MANIFEST_WAIT_S', None))
        port = self.start(m.port, prewarm=True)
        self.assertTrue(m.fetch_seen.wait(timeout=WAIT), 'the front never fetched the manifest itself; its log:\n'
                        + open(os.path.join(self.tmp.name, 'front.log'), errors='replace').read()[-3000:])
        result = {}

        def app_request():
            req = urllib.request.Request('http://127.0.0.1:%d/' % port, headers={'Host': '127.0.0.1:%d' % m.port,
                                                                                 'Expo-Platform': 'ios',
                                                                                 'Accept': 'application/expo+json,application/json'})
            try:
                with urllib.request.urlopen(req, timeout=WAIT) as r:
                    result['d'] = json.loads(r.read())
            except Exception as e:   # noqa: BLE001
                result['error'] = repr(e)

        th = threading.Thread(target=app_request)
        th.start()
        self.assertTrue(m.parked.wait(timeout=WAIT), 'the app request and the front\'s kick fetch never both reached Metro')
        m.release.set()                                          # the front's fetch lands, inside the app's wait by seconds
        th.join(WAIT + 10)
        self.assertIn('d', result, result.get('error'))
        d = result['d']
        self.assertEqual(m.n, 3)                                    # the front's fetch, the app's relay, and r24's own kick fetch
        self.assertIn(':%d/' % m.port, d['launchAsset']['url'])     # r26: the copy carries Metro's own address, untouched
        # the front records the request's end just after it has sent the answer: on a busy box the app's state is read before that
        self.wait(lambda: self.app(port).get('manifest', {}).get('from_manifest_copy'), 'the manifest request was not recorded as answered from the copy')
        self.assertTrue(self.app(port)['manifest']['from_manifest_copy'])
        self.assertTrue(any(r['level'] == 'warn' and 'had not answered the app manifest' in r['message'] for r in self.rows()))

    def test_prewarm_skips_a_bare_packager_and_a_dead_one_fails_fast(self):
        self.start(BareMetro().port, prewarm=True)
        pw = self.wait(lambda: os.path.exists(self.prewarm) and json.load(open(self.prewarm)).get('state') == 'skipped' and json.load(open(self.prewarm)),
                       'prewarm did not skip')
        self.assertIn('nothing to prewarm', pw['reason'])
        self.start(free_port(), prewarm=True)
        pw = self.wait(lambda: os.path.exists(self.prewarm) and json.load(open(self.prewarm)).get('state') == 'failed' and json.load(open(self.prewarm)),
                       'prewarm did not fail')
        self.assertIn('nothing answers', pw['error'])


def node(i, label, cls='UILabel', p=-1, button=False):
    return {'i': i, 'p': p, 'cls': cls, 'label': label, 'vis': True, 'c': [1, 1], 'button': button}


LAUNCHER = [node(0, 'fwdrn'), node(1, 'Development Build'), node(2, 'DEVELOPMENT SERVERS'), node(3, 'No development servers found'),
            node(4, 'Enter URL manually', button=True)]
ALERT = [node(24, 'Error loading app', '_UIAlertControllerPhoneTVMacView'), node(25, 'Error loading app', p=24),
         node(26, 'Failed to connect to http://127.0.0.1:18471', p=24), node(27, None, '_UIInterfaceActionGroupView', p=24),
         node(28, 'OK', '_UIAlertControllerActionView', p=27, button=True)]
APP = [node(0, 'Big bundle r18'), node(1, 'backend error: TypeError: Network request failed')]


if __name__ == '__main__':
    unittest.main()
