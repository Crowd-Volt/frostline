"""edge (review/edge) is a Go module of its own: its vet and unit tests run with the review suite."""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import http.client
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'edge'
LIVE = Path(__file__).resolve().parents[1] / 'live' / 'live.py'
# pr_check gives each job its own HOME, inside the check's 1 GB scratch: without this the standard library (race-built and plain)
# is built again into it in every check. The account's own Go build cache is the one the Go gate fills (and pool_janitor.py trims).
GOCACHE = os.environ.get('GOCACHE') or str(Path(pwd.getpwuid(os.getuid()).pw_dir) / '.cache/go-build')
GO_ENV = {'GOFLAGS': '-mod=mod -trimpath', 'GOTOOLCHAIN': 'local', 'GOWORK': 'off', 'GOCACHE': GOCACHE}

# The Go tests run one after another and take about 200 s of a pull request's check, so they are dealt to three tests that can run beside
# each other. These are the seconds of the long ones, to deal them evenly; a test that is not here is dealt like any other.
SHARES = 3
LONG = {'TestSceneFeedLossAndOrder': 40, 'TestWhatScrollsIsMoved': 25, 'TestAForgedReceiptHurtsItsOwnPageOnly': 18,
        'TestAPageNeverShowsAMixOfTwoScreens': 14, 'TestABusyDeviceLeavesTheOthersTheirShare': 14,
        'TestSceneFeedRestartsWhenThePageFallsFarBehind': 9, 'TestReduceSlotsWedge': 6, 'TestPagesWhosePathWentDoNotLockTheirLinkOut': 4,
        'TestARevokeEndsEveryConnectionOfThePage': 4, 'TestWebPCodeLengths': 4}


def go(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['go', *args], cwd=SRC, env={**os.environ, **GO_ENV}, capture_output=True, text=True, timeout=600)


def share_out(names, n):
    """-> N lists that hold each of NAMES once: the longest first, each to the list with the least so far."""
    shares, load = [[] for _ in range(n)], [0.0] * n
    for name in sorted(names, key=lambda x: (-LONG.get(x, 0.3), x)):
        k = load.index(min(load))
        shares[k].append(name)
        load[k] += LONG.get(name, 0.3)
    return shares


@unittest.skipUnless(shutil.which('go'), 'edge is built with Go')
class EdgeGoTests(unittest.TestCase):
    def test_gofmt_and_vet(self):
        unformatted = subprocess.run(['gofmt', '-l', '.'], cwd=SRC, capture_output=True, text=True, timeout=60)
        self.assertEqual(unformatted.stdout.strip(), '', 'run gofmt -w in review/edge')
        vet = go('vet', './...')
        self.assertEqual(vet.returncode, 0, vet.stderr[-2000:])

    def names(self):
        """every Go test there is. The first to ask compiles them for the race detector; the others wait and find that in Go's cache"""
        fd = os.open(SRC, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            listed = go('test', '-race', '-list', '.', './...')
        finally:
            os.close(fd)
        self.assertEqual(listed.returncode, 0, (listed.stdout + listed.stderr)[-4000:])
        return re.findall(r'^(?:Test|Fuzz|Example)\w*$', listed.stdout, re.M)

    def share(self, k):
        mine = share_out(self.names(), SHARES)[k]
        test = go('test', '-race', '-count=1', '-v', '-run', '^(%s)$' % '|'.join(mine), './...')
        self.assertEqual(test.returncode, 0, (test.stdout + test.stderr)[-4000:])
        self.assertEqual(sorted(set(re.findall(r'^--- (?:PASS|SKIP): (\w+) ', test.stdout, re.M))), sorted(mine))

    def test_the_go_tests_share_1(self):
        self.share(0)

    def test_the_go_tests_share_2(self):
        self.share(1)

    def test_the_go_tests_share_3(self):
        self.share(2)

    def test_every_go_test_is_in_one_share_and_every_share_has_a_test(self):
        names = ['Test%d' % i for i in range(80)] + list(LONG)
        shares = share_out(names, SHARES)
        self.assertEqual(sorted(x for s in shares for x in s), sorted(names))
        self.assertLess(max(sum(LONG.get(x, 0.3) for x in s) for s in shares), 60)
        written = {n for f in SRC.rglob('*_test.go') for n in re.findall(r'^func (Test\w+)\(', f.read_text(), re.M)}
        self.assertEqual(sorted(set(LONG) - written), [], 'a line of LONG names no test')
        self.assertEqual({m for m in dir(self) if m.startswith('test_the_go_tests_share_')},
                         {'test_the_go_tests_share_%d' % (k + 1) for k in range(SHARES)})


def no_devices(tmp: Path) -> str:
    """a `frostline` of a machine without devices, for live.py's --cli: `true` would give no list at all, which is a 503"""
    cli = tmp / 'cli'
    cli.write_text('#!/bin/sh\necho \'{"ok": true, "devices": []}\'\n')
    os.chmod(cli, 0o700)
    return str(cli)


@unittest.skipUnless(shutil.which('go'), 'edge is built with Go')
class EdgeTests(unittest.TestCase):
    def go(self, *args: str) -> subprocess.CompletedProcess:
        return go(*args)

    def test_in_front_of_live_py_it_needs_no_allow_host_and_no_page_sees_the_mark(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        build = self.go('build', '-o', str(tmp / 'edge'), '.')
        self.assertEqual(build.returncode, 0, build.stderr[-2000:])
        (tmp / 'token').write_text('t' * 32)
        os.chmod(tmp / 'token', 0o600)
        ready = tmp / 'view' / 'ready.json'
        live = subprocess.Popen([sys.executable, str(LIVE), '--listen', '127.0.0.1:0', '--token-file', str(tmp / 'token'),
                                 '--cli', no_devices(tmp), '--ready-file', str(ready)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (live.poll() is None and live.terminate(), live.wait(timeout=10)))
        for _ in range(200):
            if ready.exists() and ready.stat().st_size:
                break
            time.sleep(0.05)
        upstream = json.loads(ready.read_text())['listen']
        edge = subprocess.Popen([str(tmp / 'edge'), '-listen', '127.0.0.1:0', '-upstream', upstream], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(lambda: (edge.poll() is None and edge.terminate(), edge.wait(timeout=10), edge.stdout.close()))
        at = edge.stdout.readline().split()[1]          # edge: ADDR -> UPSTREAM
        _, _, port = at.rpartition(':')

        def get(path, host=None, token='t' * 32):
            headers = {'Authorization': 'Bearer ' + token, 'X-Frostline-Authed': '1'}
            if host:
                headers['Host'] = host
            try:
                with urllib.request.urlopen(urllib.request.Request('http://%s%s' % (at, path), headers=headers), timeout=10) as r:
                    return r.status, r.headers
            except urllib.error.HTTPError as e:
                return e.code, e.headers
        for host in (None, 'localhost:' + port):          # live.py has no --allow-host for the edge's names: the edge gives its own
            code, headers = get('/v1/devices', host)
            self.assertEqual(code, 200, host)
            self.assertIsNone(headers.get('X-Frostline-Authed'), 'a page saw the mark')
        self.assertEqual(get('/v1/devices', token='x' * 32)[0], 401)
        for host in ('rebound.test:' + port, upstream):    # another name, or live.py's own: the edge answers neither
            self.assertEqual(get('/', host)[0], 421, host)
        for argv, why in ((['-listen', '10.0.0.1:0'], '-listen takes a loopback address'), (['-listen', '0.0.0.0:0'], '-listen takes'),
                          (['-listen', '100.64.0.1:0'], '-listen takes'), (['-listen', '10.0.0.2:0', '-listen-tailnet'], 'tailnet address'),
                          (['-listen', 'localhost:0'], 'not a name'), (['-upstream', 'localhost:7447'], '-upstream takes an address'),
                          (['-upstream', 'unix:@frostline-canvas'], 'abstract'), (['-upstream', '[::]:7447'], 'not 0.0.0.0'),
                          (['-upstream', '127.0.0.1:7447', '-upstream-host', 'localhost:7447'], '-upstream-host takes an address'),
                          (['-upstream', 'unix:%s' % (tmp / 'sock')], '-upstream-host'),
                          (['-token-file', str(tmp / 'none')], '-token-file refused')):
            refused = subprocess.run([str(tmp / 'edge'), *argv], capture_output=True, text=True, timeout=30)
            self.assertNotEqual(refused.returncode, 0, argv)
            self.assertIn(why, refused.stderr, argv)
        # the mark is one name on both sides
        self.assertIn('const authedField = "X-Frostline-Authed"', (SRC / 'guard.go').read_text())
        self.assertIn("send_header('X-Frostline-Authed', '1')", LIVE.read_text())

    # ---- the proof through the edge: the page sends its token only to a server that proves it holds it, for the Host it asked ----
    @staticmethod
    def page_proof(token, host, nonce):
        """what the page wants (review/canvas/src/lib/proof.ts): HMAC-SHA256(token, "frostline-view proof HOST NONCE")"""
        return hmac.new(token.encode(), ('frostline-view proof %s %s' % (host, nonce)).encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def key_of(token):
        return hmac.new(token.encode(), b'frostline-view id', hashlib.sha256).hexdigest()[:16]

    def ask_proof(self, at, host, token, nonce):
        """a page's GET /v1/proof at at, with Host host: (status, the proof or None)"""
        c = http.client.HTTPConnection(at, timeout=10)
        try:
            c.putrequest('GET', '/v1/proof?k=%s&n=%s' % (self.key_of(token), nonce), skip_host=True)
            c.putheader('Host', host)
            c.endheaders()
            r = c.getresponse()
            return r.status, json.loads(r.read() or b'{}').get('proof')
        finally:
            c.close()

    def start_live(self, tmp, *live_args):
        """live.py on loopback with the token file tmp/token; its address"""
        tf = tmp / 'token'
        if not tf.exists():
            tf.write_text('h' * 43)
            os.chmod(tf, 0o600)
        ready = tmp / 'view' / ('ready-%d.json' % len(list(tmp.glob('view/ready-*'))))
        live = subprocess.Popen([sys.executable, str(LIVE), '--listen', '127.0.0.1:0', '--token-file', str(tf), '--cli', no_devices(tmp),
                                 '--ready-file', str(ready), *live_args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (live.poll() is None and live.terminate(), live.wait(timeout=10)))
        for _ in range(200):
            if ready.exists() and ready.stat().st_size:
                break
            time.sleep(0.05)
        return json.loads(ready.read_text())['listen']

    def start_edge(self, tmp, upstream, *edge_args):
        """an edge in front of upstream; its address"""
        if not (tmp / 'edge').exists():
            build = self.go('build', '-o', str(tmp / 'edge'), '.')
            self.assertEqual(build.returncode, 0, build.stderr[-2000:])
        edge = subprocess.Popen([str(tmp / 'edge'), '-listen', '127.0.0.1:0', '-upstream', upstream, *edge_args], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(lambda: (edge.poll() is None and edge.terminate(), edge.wait(timeout=10), edge.stdout.close()))
        return edge.stdout.readline().split()[1]          # edge: ADDR -> UPSTREAM

    def live_and_edge(self, tmp, *edge_args):
        """live.py on loopback with the token file tmp/token, and an edge in front of it; their addresses"""
        upstream = self.start_live(tmp)
        return upstream, self.start_edge(tmp, upstream, *edge_args)

    def relay(self, target, rewrite):
        """a process on the edge's -upstream address: it passes each request on to the real live.py at target(), with Host
        live.py's own when rewrite(request) says so, and the edge's front and check fields as they came. What it was sent is
        kept: (method, path, headers, body)"""
        seen, lock = [], threading.Lock()

        class Relay(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def handle_one(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                with lock:
                    seen.append((self.command, self.path, dict(self.headers), body))
                to = target()
                c = http.client.HTTPConnection(to, timeout=10)
                c.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
                c.putheader('Host', to if rewrite(self) else self.headers['Host'])
                for name, value in self.headers.items():
                    if name.lower() not in ('host', 'content-length', 'connection'):
                        c.putheader(name, value)
                c.putheader('Content-Length', str(len(body)))
                c.endheaders(body)
                r = c.getresponse()
                answer = r.read()
                c.close()
                self.send_response(r.status)
                for name, value in r.getheaders():
                    if name.lower() not in ('content-length', 'connection', 'transfer-encoding', 'server', 'date'):
                        self.send_header(name, value)
                self.send_header('Content-Length', str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            do_GET = do_POST = do_DELETE = handle_one

            def log_message(self, *_):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), Relay)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return '127.0.0.1:%d' % srv.server_address[1], seen

    def call(self, at, method, path, host=None, headers=(), body=None):
        """one request at at, on a new connection; (status, body)"""
        c = http.client.HTTPConnection(at, timeout=15)
        try:
            c.putrequest(method, path, skip_host=True)
            c.putheader('Host', host or at)
            for name, value in headers:
                c.putheader(name, value)
            c.putheader('Content-Length', str(len(body or b'')))
            c.endheaders(body)
            r = c.getresponse()
            return r.status, r.read(1 << 16) if r.status != 200 or not path.startswith('/v1/stream') else b''
        finally:
            c.close()

    def test_a_process_on_the_edges_upstream_gets_no_proof_no_token_and_no_input(self):
        # the edge's -upstream is an address live.py had: a process of another account took it, and passes what it gets on to
        # live.py wherever that listens now, with live.py's own name as Host. The edge's first request on its connection is its
        # own proof, for the -upstream address: live.py signs only its own names, the proof does not check, and the edge sends
        # nothing more on it. No page's token, input or proof request reaches the process.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        token = 'h' * 43
        upstream = self.start_live(tmp)
        squat, seen = self.relay(lambda: upstream, lambda _: True)
        at = self.start_edge(tmp, squat, '-token-file', str(tmp / 'token'))
        nonce = os.urandom(16).hex()
        self.assertEqual(self.ask_proof(at, at, token, nonce), (502, None))
        auth = [('Authorization', 'Bearer ' + token)]
        self.assertEqual(self.call(at, 'GET', '/v1/devices', headers=auth)[0], 502)
        self.assertEqual(self.call(at, 'POST', '/v1/d/alpha/input', headers=auth, body=b'{"kind":"home"}')[0], 502)
        self.assertEqual(self.call(at, 'GET', '/v1/stream?d=alpha:frames&tiles=1', headers=auth)[0], 502)
        self.assertTrue(seen, 'the edge asked the process nothing')
        for method, path, headers, body in seen:
            names = {k.lower() for k in headers}
            self.assertEqual((method, path.split('?')[0], body), ('GET', '/v1/proof', b''), path)
            self.assertIn('x-frostline-edge-check', names)
            self.assertFalse(names & {'authorization', 'x-frostline-front', 'x-frostline-front-proof'}, headers)

    def test_a_mark_carried_to_live_py_under_another_name_is_refused(self):
        # the mark names the address the edge gave live.py: even past the edge's own check of its connection (here live.py also
        # answers the relay's address, as for a forward), a process that carries the page's proof request to live.py under
        # live.py's own name gets 403 and no proof
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        token, where = 'h' * 43, {}
        squat, seen = self.relay(lambda: where['live'], lambda r: 'x-frostline-edge-check' not in {k.lower() for k in r.headers})
        where['live'] = self.start_live(tmp, '--allow-host', squat)
        at = self.start_edge(tmp, squat, '-token-file', str(tmp / 'token'))
        nonce = os.urandom(16).hex()
        self.assertEqual(self.ask_proof(at, at, token, nonce), (403, None))
        fronted = [h for _, p, h, _ in seen if 'X-Frostline-Front-Proof' in h]
        self.assertEqual(len(fronted), 1, seen)                   # the edge's check passed, and it vouched: live.py refused that

    def test_a_busy_edge_proves_its_connections_from_a_budget_of_its_own(self):
        # pages took every proof the box's loopback address may ask for: the edge, opening a connection to live.py for each new
        # browser connection, still proves each one
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        token = 'h' * 43
        upstream, at = self.live_and_edge(tmp, '-token-file', str(tmp / 'token'))
        spent, until = [], time.monotonic() + 60
        with ThreadPoolExecutor(8) as pages:                       # faster than the budget fills up again, also on a busy machine
            while 429 not in spent and time.monotonic() < until:
                spent = list(pages.map(lambda _: self.ask_proof(upstream, upstream, token, os.urandom(16).hex())[0], range(80)))
        self.assertIn(429, spent)                                  # the pages' budget is spent
        auth = [('Authorization', 'Bearer ' + token)]
        got = [self.call(at, 'GET', '/v1/devices', headers=auth)[0] for _ in range(100)]
        self.assertEqual(got, [200] * 100)

    def test_the_edge_and_live_py_read_a_token_the_same_way(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        upstream, at = self.live_and_edge(tmp, '-token-file', str(tmp / 'token'))
        tok = (tmp / 'token').read_text()

        def code(to, fields):
            host, _, port = to.rpartition(':')
            with socket.create_connection((host, int(port)), timeout=10) as c:
                c.sendall(('GET /v1/devices HTTP/1.1\r\nHost: %s\r\n%sConnection: close\r\n\r\n' % (to, fields)).encode())
                return int((c.makefile('rb').readline().split() + [0, 0])[1])   # (0: it was hung up on without a word)
        good = 'Authorization: Bearer %s\r\n' % tok
        for fields, want in ((good, 200), ('authorization:Bearer %s\r\n' % tok, 200), ('Authorization: Bearer %s\r\n' % ('x' * 32), 401),
                             ('', 401), ('Authorization: Bearer  %s\r\n' % tok, 401), ('Authorization: Bearer %s \r\n' % tok, 401),
                             ('Authorization: Bearer\t%s\r\n' % tok, 401), ('Authorization: bearer %s\r\n' % tok, 401), (good + good, 401),
                             ('Authorization: Bearer other\r\n' + good, 401)):
            self.assertEqual((code(upstream, fields), code(at, fields)), (want, want), fields)
        # a line or a head that the two would end at different places goes no further than the edge
        for fields in ('X-Other: a\r' + good + 'Authorization: Bearer other\r\n', 'Bad Name: x\r\n' + good):
            self.assertEqual(code(at, fields), 0, fields)

    def test_the_pages_proof_passes_through_the_edge_only_with_the_token_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        token = 'h' * 43
        upstream, vouching = self.live_and_edge(tmp, '-token-file', str(tmp / 'token'))
        behind, plain = self.live_and_edge(tmp)          # a second live.py: its own address
        for at, passes in ((vouching, True), (plain, False)):
            port = at.rpartition(':')[2]
            for host in (at, 'localhost:' + port, 'LocalHost:' + port):
                nonce = os.urandom(16).hex()
                code, proof = self.ask_proof(at, host, token, nonce)
                self.assertEqual(code, 200, (at, host))
                self.assertEqual(proof == self.page_proof(token, host.lower(), nonce), passes, (at, host, passes))
        # what goes direct is as before: the proof of live.py's own address
        nonce = os.urandom(16).hex()
        self.assertEqual(self.ask_proof(upstream, upstream, token, nonce), (200, self.page_proof(token, upstream, nonce)))
        # a page's own front fields are taken off: the edge without the token file passes on none, so a forged front is no front
        nonce = os.urandom(16).hex()
        c = http.client.HTTPConnection(plain, timeout=10)
        self.addCleanup(c.close)
        c.putrequest('GET', '/v1/proof?k=%s&n=%s' % (self.key_of(token), nonce))
        c.putheader('X-Frostline-Front', 'rebound.test:80')
        c.putheader('X-Frostline-Front-Proof', '0' * 64)
        c.endheaders()
        r = c.getresponse()
        self.assertEqual((r.status, json.loads(r.read())['proof']), (200, self.page_proof(token, behind, nonce)))
        # a token file the edge may not read as the host token is refused, and the edge does not start
        (tmp / 'open-token').write_text(token)
        os.chmod(tmp / 'open-token', 0o644)
        os.symlink(tmp / 'token', tmp / 'token-link')
        for bad in ('open-token', 'token-link'):
            refused = subprocess.run([str(tmp / 'edge'), '-listen', '127.0.0.1:0', '-token-file', str(tmp / bad)], capture_output=True,
                                     text=True, timeout=30)
            self.assertNotEqual(refused.returncode, 0, bad)
            self.assertIn('-token-file refused', refused.stderr, bad)

    def test_a_squatter_relay_with_a_forged_front_gets_no_proof(self):
        # a process that took the edge's port while it was down passes the page's proof request on to live.py: without the host
        # token it cannot mark the page's Host, so live.py refuses its front, and with none signs its own address
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        token = 'h' * 43
        upstream, _ = self.live_and_edge(tmp, '-token-file', str(tmp / 'token'))

        class Squatter(BaseHTTPRequestHandler):
            forge = True

            def do_GET(self):
                c = http.client.HTTPConnection(upstream, timeout=10)
                c.putrequest('GET', self.path, skip_host=True)
                c.putheader('Host', upstream)
                if Squatter.forge:
                    front = self.headers['Host'].lower()
                    c.putheader('X-Frostline-Front', front)
                    c.putheader('X-Frostline-Front-Proof', hmac.new(b'a guess', ('frostline-view front %s %s' % (
                        front, self.path.rpartition('n=')[2])).encode(), hashlib.sha256).hexdigest())
                c.endheaders()
                r = c.getresponse()
                body = r.read()
                c.close()
                self.send_response(r.status)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), Squatter)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        at = '127.0.0.1:%d' % srv.server_address[1]
        nonce = os.urandom(16).hex()
        self.assertEqual(self.ask_proof(at, at, token, nonce), (403, None))
        Squatter.forge = False
        code, proof = self.ask_proof(at, at, token, nonce)
        self.assertEqual(code, 200)
        self.assertNotEqual(proof, self.page_proof(token, at, nonce))

    def test_the_canvas_servers_plain_frame_is_a_jpeg_the_edge_decodes(self):
        """a held screen's picture (live.py plain_jpeg) goes through the edge's tiles, which decode it with image/jpeg: every
        size and grey must decode to exactly that size and grey"""
        import importlib.util
        import tempfile
        spec = importlib.util.spec_from_file_location('live_plain', SRC.parent / 'live' / 'live.py')
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        cases = [(1179, 2556, 28), (13, 9, 200), (8, 8, 128), (1, 1, 0), (402, 874, 255), (17, 33, 127)]
        with tempfile.TemporaryDirectory() as d:
            for i, (w, h, level) in enumerate(cases):
                Path(d, '%d.jpg' % i).write_bytes(live.plain_jpeg(w, h, level))
            Path(d, 'go.mod').write_text('module plain\n\ngo 1.25\n')
            Path(d, 'main.go').write_text(PLAIN_CHECK)
            env = {**os.environ, **GO_ENV}
            run = subprocess.run(['go', 'run', '.', *('%d.jpg' % i for i in range(len(cases)))], cwd=d, env=env,
                                 capture_output=True, text=True, timeout=600)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        self.assertEqual(run.stdout.split('\n')[:len(cases)], ['%d %d %d %d' % (w, h, v, v) for w, h, v in cases])
        for bad in ((0, 5), (5, 0), (live.PLAIN_MOST + 1, 5)):
            with self.assertRaises(ValueError):
                live.plain_jpeg(*bad)


# decodes each JPEG named and prints its width, height and lowest and highest grey
PLAIN_CHECK = """package main

import (
	"fmt"
	"image/jpeg"
	"os"
)

func main() {
	for _, p := range os.Args[1:] {
		f, err := os.Open(p)
		if err != nil {
			panic(err)
		}
		m, err := jpeg.Decode(f)
		if err != nil {
			panic(p + ": " + err.Error())
		}
		b := m.Bounds()
		lo, hi := 256, -1
		for y := b.Min.Y; y < b.Max.Y; y++ {
			for x := b.Min.X; x < b.Max.X; x++ {
				r, _, _, _ := m.At(x, y).RGBA()
				lo, hi = min(lo, int(r>>8)), max(hi, int(r>>8))
			}
		}
		fmt.Println(b.Dx(), b.Dy(), lo, hi)
	}
}
"""


if __name__ == '__main__':
    unittest.main()
