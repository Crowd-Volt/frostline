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
from unittest import mock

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
        port = free_port()
        self.events = os.path.join(self.tmp.name, 'metro-events.jsonl')
        self.prewarm = os.path.join(self.tmp.name, 'metro-prewarm.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_EVENTS_FILE=self.events)
        if prewarm:
            env.update(FRONT_PREWARM_FILE=self.prewarm, FRONT_PREWARM_S='20')
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, 'metro-ws-front.py'), str(port), '127.0.0.1:%d' % upstream_port,
                              os.path.join(self.tmp.name, 'front.log'), '60'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 10
        while time.time() < end:
            try:
                socket.create_connection(('127.0.0.1', port), timeout=1).close()
                return port
            except OSError:
                time.sleep(0.05)
        self.fail('the front did not start')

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
        self.assertTrue(any(r['level'] == 'info' and 'loaded the JavaScript bundle' in r['message'] for r in self.rows()))

    def test_a_dead_metro_is_an_error_row_and_a_failed_bundle(self):
        dead = free_port()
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
        class SlowSecondFirstFast(FakeMetro):
            n = 0
            release = None
            app_seen = None

            def serve(self, c):
                head = c.recv(65536, socket.MSG_PEEK)
                if head.split(b' ')[1] == b'/':
                    type(self).n += 1
                    if type(self).n == 1:
                        self.release.wait(timeout=15)   # the front's own fetch: held until the app's request is in
                    elif type(self).n == 2:
                        self.app_seen.set()             # the app's relay: parked; the front's fallback answers it
                        time.sleep(30)                        # Metro never starts answering the app's request
                super().serve(c)
        m = SlowSecondFirstFast()
        m.release, m.app_seen = threading.Event(), threading.Event()
        os.environ['FRONT_MANIFEST_WAIT_S'] = '3'
        self.addCleanup(lambda: os.environ.pop('FRONT_MANIFEST_WAIT_S', None))
        port = self.start(m.port, prewarm=True)
        t0, result = time.time(), {}

        def app_request():
            req = urllib.request.Request('http://127.0.0.1:%d/' % port, headers={'Host': '127.0.0.1:%d' % m.port,
                                                                                 'Expo-Platform': 'ios',
                                                                                 'Accept': 'application/expo+json,application/json'})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    result['d'] = json.loads(r.read())
            except Exception as e:   # noqa: BLE001
                result['error'] = repr(e)

        th = threading.Thread(target=app_request)
        th.start()
        self.assertTrue(m.app_seen.wait(timeout=15), 'the app request never reached the front\'s relay')
        m.release.set()                                          # the front's fetch lands, inside its wait by seconds
        th.join(30)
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


class UpCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['FROSTLINE_HOME'] = os.path.dirname(os.path.dirname(os.path.abspath(TOOLS)))
        os.environ.setdefault('FROSTLINE_STATE', _tmpdir(prefix='metro-app-'))
        sys.argv = ['frostline']
        import frostline_core as F
        cls.F = F

    def check(self, trees, fronts, route='front', deadline=60.0):
        clock = [0.0]
        trees, fronts = list(trees), list(fronts)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.mkdir(os.path.join(tmp.name, 'run'))
        self.run_dir = tmp.name
        m = {'route': route, 'front_port': 1, 'upstream': '127.0.0.1:8097'} if route == 'front' else {'route': 'direct', 'url': 'http://100.64.0.9:8081'}
        return self.F.metro_app_check({}, tmp.name, m, deadline,
                                      read_tree=lambda: trees.pop(0) if len(trees) > 1 else trees[0],
                                      front=lambda: fronts.pop(0) if len(fronts) > 1 else fronts[0],
                                      sleep=lambda d: clock.__setitem__(0, clock[0] + d), clock=lambda: clock[0])

    def test_screens(self):
        S = self.F.metro_screen
        self.assertEqual(S(LAUNCHER), {'launcher': True})
        self.assertEqual(S(LAUNCHER + ALERT), {'launcher': True, 'alert': 'Error loading app: Failed to connect to http://127.0.0.1:18471'})
        self.assertEqual(S(APP), {})                               # an app's own "failed" text is not a bundle failure
        self.assertEqual(S([node(0, 'Could not connect to development server.')]), {'alert': 'Could not connect to development server.'})
        own = [node(5, 'Delete it?', '_UIAlertControllerPhoneTVMacView'), node(6, 'Delete it?', p=5)]
        self.assertEqual(S(APP + own), {})                         # the app's own alert is the app, loaded

    def test_the_app_on_screen_is_loaded(self):
        r = self.check([APP], [{'bundle_active': 0, 'bundle': {'state': 'loaded', 'bytes': 9, 'seconds': 3.0, 'status': 200}, 'manifest': None}])
        self.assertEqual((r['loaded'], r['metro']['app'], r['metro']['bundle']['bytes']), (True, 'loaded', 9))

    def test_the_launcher_after_a_failed_start_url_is_not_ok(self):
        dead = {'bundle_active': 0, 'bundle': None, 'manifest': {'state': 'failed', 'error': 'nothing answers at 127.0.0.1:8097 (Connection refused)'}}
        r = self.check([LAUNCHER], [dead])
        self.assertFalse(r['loaded'])
        self.assertIn('is on the dev launcher', r['message'])
        self.assertIn('nothing answers at 127.0.0.1:8097', r['message'])
        self.assertIn('frostline relaunch', r['next'])
        rows = [json.loads(l) for l in open(os.path.join(self.run_dir, 'run', 'metro-events.jsonl'))]
        self.assertEqual((rows[0]['level'], rows[0]['kind']), ('error', 'dev-launcher'))

    def test_the_apps_own_error_text_is_the_message(self):
        r = self.check([LAUNCHER + ALERT], [{'bundle_active': 0, 'bundle': None, 'manifest': {'state': 'failed', 'error': 'x'}}])
        self.assertFalse(r['loaded'])
        self.assertIn('"Error loading app: Failed to connect to http://127.0.0.1:18471"', r['message'])
        self.assertEqual(r['shows'], 'Error loading app: Failed to connect to http://127.0.0.1:18471')

    def test_a_download_in_progress_is_waited_for(self):
        busy = {'bundle_active': 1, 'bundle': {'state': 'loading', 'seconds': 5}, 'manifest': {'state': 'loaded'}}
        done = {'bundle_active': 0, 'bundle': {'state': 'loaded', 'bytes': 5, 'seconds': 40, 'status': 200}, 'manifest': {'state': 'loaded'}}
        r = self.check([LAUNCHER] * 20 + [APP], [busy] * 20 + [done])
        self.assertTrue(r['loaded'])
        r = self.check([LAUNCHER], [busy], deadline=30.0)          # never finishes: said as still downloading, not as ok
        self.assertEqual((r['loaded'], r['metro']['app']), (False, 'loading'))

    def test_a_launcher_gets_a_moment_before_its_first_request(self):
        none = {'bundle_active': 0, 'bundle': None, 'manifest': None}
        busy = {'bundle_active': 1, 'bundle': {'state': 'loading', 'seconds': 1}, 'manifest': {'state': 'loaded'}}
        done = {'bundle_active': 0, 'bundle': {'state': 'loaded', 'bytes': 5, 'seconds': 4, 'status': 200}, 'manifest': {'state': 'loaded'}}
        r = self.check([LAUNCHER] * 12 + [APP], [none] * 6 + [busy] * 6 + [done])
        self.assertTrue(r['loaded'])
        r = self.check([LAUNCHER], [none])                         # no request ever: not ok after the grace
        self.assertFalse(r['loaded'])

    def test_metro_refusing_the_bundle_is_not_ok_on_the_red_screen(self):
        red = [node(0, 'Unable to resolve module ./nope from App.tsx'), node(1, 'Dismiss (ESC)', button=True)]
        bad = {'bundle_active': 0, 'manifest': {'state': 'loaded'},
               'bundle': {'state': 'failed', 'status': 500, 'error': 'Metro answered 500: UnableToResolveError: Unable to resolve module ./nope'}}
        r = self.check([red], [bad])
        self.assertFalse(r['loaded'])
        self.assertIn('it shows "Unable to resolve module ./nope from App.tsx"', r['message'])
        self.assertIn('UnableToResolveError', r['message'])

    def test_metro_requires_a_live_forward_on_the_requested_port(self):
        forward = mock.Mock()
        forward.listing.return_value = [{'address': '127.150.1.2', 'port': 8081}]
        with mock.patch.dict(sys.modules, frostline_forward=forward):
            with mock.patch.object(self.F, '_metro_is_forward', return_value=True):
                with self.assertRaises(self.F.Fail) as error:
                    self.F._require_metro_forward('127.150.1.2:8097')
                self.assertEqual(error.exception.kind, 'metro-forward-missing')
                self.F._require_metro_forward('127.150.1.2:8081')

    def test_the_direct_route_goes_by_the_screen(self):
        self.assertTrue(self.check([APP], [None], route='direct')['loaded'])
        r = self.check([LAUNCHER], [None], route='direct')
        self.assertFalse(r['loaded'])
        self.assertIn('http://100.64.0.9:8081', r['message'])


if __name__ == '__main__':
    unittest.main()
