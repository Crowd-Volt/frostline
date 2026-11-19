"""lab 4 t89: invited visitors and a public name for `frostline view` (the demo's private "try it live" link).

--public-origin adds exactly one Host name to the loopback names (any other is still 421); visitor keys are stored as hashes
(0600), bound to one device and an expiry; a redeemed key gives one browser a cookie scoped to that device (no open, close,
other devices, agent or stats); a second browser gets 409 while the first is active; failed login/visit attempts are
rate-limited per client (CF-Connecting-IP only from a loopback peer with --trust-proxy cloudflare); /visit may be framed only by
--public-page; --new-token --token-file hands a token over in a new mode-600 file.
Run (from canon/stack/tools): python3 -m unittest tests/test_view_visitors.py"""
from _scratch import scratch_dir
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.test_view import V, fake_frames

PUB = 'live.test'


class Rules(unittest.TestCase):
    def test_host_ok_public_name(self):
        pub = {PUB}
        self.assertTrue(V.host_ok('127.0.0.1:7447', 7447, True, pub))
        self.assertTrue(V.host_ok('LIVE.test', 7447, True, pub))
        self.assertFalse(V.host_ok('live.test', 7447, True))            # not configured: refused as before
        self.assertFalse(V.host_ok('evil.test', 7447, True, pub))       # every other name is still refused
        self.assertFalse(V.host_ok('live.test.evil.test', 7447, True, pub))
        self.assertFalse(V.host_ok('live.test:8443', 7447, True, pub))  # the exact Host, port included
        self.assertFalse(V.host_ok('', 7447, True, pub))

    def test_parse_origin_and_duration(self):
        self.assertEqual(V.parse_origin('https://Live.Example.com'), ('https://live.example.com', 'live.example.com'))
        self.assertEqual(V.parse_origin('http://live.test:8443/'), ('http://live.test:8443', 'live.test:8443'))
        for bad in ('live.test', 'ftp://live.test', 'https://live.test/x', 'https://u@live.test', 'https://live.test/#k'):
            with self.assertRaises(ValueError):
                V.parse_origin(bad)
        self.assertEqual([V.parse_duration(s) for s in ('3d', '12h', '30m', '90')], [259200, 43200, 1800, 90])
        with self.assertRaises(ValueError):
            V.parse_duration('soon')

    def test_add_stores_only_a_hash(self):
        with tempfile.TemporaryDirectory() as d:
            key, rec = V.visitor_add(d, 'd1', 3600, 'T3 author')
            p = V.visitors_path(d)
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(key, p.read_text())
            self.assertEqual(V._load_visitors(d)[0]['hash'], V.digest(key))
            self.assertGreaterEqual(len(key), 32)
            for bad in ('', '../d1', 'd1/x'):
                with self.assertRaises(ValueError):
                    V.visitor_add(d, bad, 3600)
            with self.assertRaises(ValueError):
                V.visitor_add(d, 'd1', 31 * 86400)
            self.assertEqual(V.visitor_revoke(d, rec['id']), 1)
            self.assertEqual(V._load_visitors(d), [])
            V.visitor_add(d, 'd1', 3600)
            os.chmod(p, 0o644)
            with self.assertRaises(SystemExit):
                V._load_visitors(d)

    def test_one_browser_per_key(self):
        with tempfile.TemporaryDirectory() as d:
            key, rec = V.visitor_add(d, 'd1', 3600, now=1000)
            vs = V.Visitors(d, idle=60)
            for bad, code in (('', 401), ('x' * 32, 401)):
                with self.assertRaises(V.VisitError) as e:
                    vs.redeem(bad, now=1001)
                self.assertEqual(e.exception.code, code)
            r, c1 = vs.redeem(key, now=1001)
            self.assertEqual(r['device'], 'd1')
            h1 = {'Cookie': 'flvisit=' + c1}
            self.assertEqual(vs.session(h1, now=1030)['id'], rec['id'])
            with self.assertRaises(V.VisitError) as e:      # a forwarded link while the first browser is active
                vs.redeem(key, now=1050)
            self.assertEqual(e.exception.code, 409)
            _, c2 = vs.redeem(key, now=1030 + 61)            # idle: the key works again, and the old browser is out
            self.assertIsNone(vs.session(h1, now=1092))
            self.assertIsNotNone(vs.session({'Cookie': 'flvisit=' + c2}, now=1092))
            self.assertIsNone(vs.session({'Cookie': 'flvisit=' + c2[:-1] + ('0' if c2[-1] != '0' else '1')}, now=1093))
            with self.assertRaises(V.VisitError) as e:
                vs.redeem(key, now=1000 + 3601)
            self.assertEqual(e.exception.code, 410)
            self.assertIsNone(vs.session({'Cookie': 'flvisit=' + c2}, now=1000 + 3601))
            _, c3 = vs.redeem(key, now=1200)
            vs.hold(rec['id'], c3.split('.')[1], +1)         # a stream or input socket in progress
            vs.active[rec['id']]['last'] = 1200
            with self.assertRaises(V.VisitError) as e:      # ... keeps the key busy past the idle time
                vs.redeem(key, now=1200 + 600)
            self.assertEqual(e.exception.code, 409)
            vs.hold(rec['id'], c3.split('.')[1], -1)
            vs.active[rec['id']]['last'] = 1200
            vs.redeem(key, now=1200 + 61)
            V.visitor_revoke(d, rec['id'])                   # revoke ends a live session at its next request
            self.assertIsNone(vs.session({'Cookie': 'flvisit=' + c2}, now=1300))


class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = Path(scratch_dir(cls.addClassCleanup))
        frames = cls.state / 'frames'
        fake_frames(frames)
        (cls.state / 'devices' / 'd1').mkdir(parents=True)
        (cls.state / 'devices' / 'd1' / 'session.json').write_text(json.dumps({'state': 'ready', 'frames': str(frames), 'id': 's1'}))

        def fake_cli(args, binary=False, timeout=600):
            if args[-1:] == ['devices']:
                return 0, {'devices': [{'device': 'd1', 'state': 'ready', 'app': 'Settings'},
                                       {'device': 'd3', 'state': 'ready', 'app': 'Settings'}]}
            if binary:
                return 0, b'\x89PNG...', ''
            return 0, {'ok': True}
        cls.tok = 't' * 43
        cls.view = V.View(cls.state, cls.tok, '127.0.0.1', 0, True, fps=60, cli_fn=fake_cli)
        cls.view.public = {PUB}
        cls.view.page_origin = 'https://demo.test'

        class S(ThreadingHTTPServer):
            daemon_threads = True
        cls.srv = S(('127.0.0.1', 0), V.make_handler(cls.view))
        cls.view.port = cls.srv.server_address[1]
        cls.base = 'http://127.0.0.1:%d' % cls.view.port
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.view.fails.clear()
        self.view.visitors.active.clear()
        self.view.trust_proxy = None
        try:
            V.visitors_path(self.state).unlink()
        except OSError:
            pass

    def req(self, path, method='GET', body=None, host=PUB, origin='http://' + PUB, headers=None):
        h = {'Host': host}
        if origin:
            h['Origin'] = origin
        h.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h['Content-Type'] = 'application/json'
        try:
            r = urllib.request.urlopen(urllib.request.Request(self.base + path, data=data, headers=h, method=method), timeout=10)
            return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def visit(self, key, **kw):
        code, hdr, body = self.req('/v1/visit', 'POST', {'key': key}, **kw)
        cookie = (hdr.get('Set-Cookie') or '').split(';')[0]
        return code, cookie, body

    def test_public_name_and_unknown_host(self):
        auth = {'Authorization': 'Bearer ' + self.tok}
        self.assertEqual(self.req('/v1/host', headers=auth)[0], 200)
        self.assertEqual(self.req('/v1/host', host='evil.test', headers=auth)[0], 421)
        self.assertEqual(self.req('/', host='evil.test')[0], 421)
        self.assertEqual(self.req('/v1/visit', 'POST', {'key': 'x'}, host='evil.test')[0], 421)
        csp = self.req('/')[1]['Content-Security-Policy']
        self.assertIn("frame-ancestors 'none'", csp)                     # the owner page is never framed
        self.assertIn('frame-ancestors https://demo.test', self.req('/visit')[1]['Content-Security-Policy'])

    def test_visitor_scope(self):
        key, _ = V.visitor_add(self.state, 'd1', 3600)
        code, cookie, body = self.visit(key)
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)['device'], 'd1')
        self.assertTrue(cookie.startswith('flvisit='))
        c = {'Cookie': cookie}
        devs = json.loads(self.req('/v1/devices', headers=c)[2])['devices']
        self.assertEqual([d['id'] for d in devs], ['d1'])                # only its own device
        self.assertEqual(self.req('/v1/host', headers=c)[0], 200)
        self.assertEqual(self.req('/v1/devices/d1/screenshot.png', headers=c)[2][:4], b'\x89PNG')
        for path in ('/v1/devices/d3/screenshot.png', '/v1/devices/d1/agent', '/v1/stats', '/v1/ops/x'):
            self.assertEqual(self.req(path, headers=c)[0], 403, path)
        for leaf in ('open', 'close'):
            self.assertEqual(self.req('/v1/devices/d1/' + leaf, 'POST', {}, headers=c)[0], 403, leaf)
        self.assertEqual(self.req('/v1/devices/d3/attach', 'POST', {}, headers=c)[0], 403)
        self.assertEqual(self.req('/v1/devices/d1/attach', 'POST', {}, headers=c)[0], 200)
        self.assertEqual(self.req('/v1/devices/d1/attach', 'POST', {}, headers=c, origin='https://evil.test')[0], 403)
        self.assertEqual(self.visit(key)[0], 409)                         # a second browser cannot take it over
        self.assertEqual(self.req('/v1/devices/d1/screenshot.png', headers=c)[0], 200)   # the first one keeps it
        auth = {'Authorization': 'Bearer ' + self.tok}
        self.assertEqual(self.req('/v1/devices/d3/screenshot.png', headers=auth)[0], 200)   # the owner keeps full control

    def test_visit_needs_same_origin(self):
        key, _ = V.visitor_add(self.state, 'd1', 3600)
        self.assertEqual(self.visit(key, origin='https://evil.test')[0], 403)
        self.assertEqual(self.visit(key)[0], 200)

    def test_failed_attempts_rate_limited(self):
        key, _ = V.visitor_add(self.state, 'd1', 3600)
        for _ in range(V.FAIL_MAX):
            self.assertEqual(self.visit('wrong-key')[0], 401)
        self.assertEqual(self.visit(key)[0], 429)                         # even a good key waits out the window
        self.assertEqual(self.req('/v1/login', 'POST', {}, headers={'Authorization': 'Bearer ' + self.tok})[0], 429)

    def test_rate_limit_per_cloudflare_client(self):
        self.view.trust_proxy = 'cloudflare'
        for _ in range(V.FAIL_MAX):
            self.visit('wrong-key', headers={'CF-Connecting-IP': '203.0.113.7'})
        self.assertEqual(self.visit('wrong-key', headers={'CF-Connecting-IP': '203.0.113.7'})[0], 429)
        key, _ = V.visitor_add(self.state, 'd1', 3600)
        self.assertEqual(self.visit(key, headers={'CF-Connecting-IP': '198.51.100.9'})[0], 200)   # another visitor is not blocked
        self.view.trust_proxy = None                                      # without the flag the header is ignored
        self.view.fails.clear()
        for _ in range(V.FAIL_MAX):
            self.visit('wrong-key', headers={'CF-Connecting-IP': '203.0.113.%d' % _})
        self.assertEqual(self.visit('wrong-key', headers={'CF-Connecting-IP': '198.51.100.10'})[0], 429)

    def test_expired_key(self):
        key, rec = V.visitor_add(self.state, 'd1', 3600, now=time.time() - 7200)
        self.assertEqual(self.visit(key)[0], 410)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = scratch_dir(self.addCleanup)
        self.res = mock.patch.object(V.FC, 'resolve', return_value=mock.Mock(agent=self.d))
        self.res.start()
        self.addCleanup(self.res.stop)

    def test_new_token_file(self):
        out = os.path.join(self.d, 'tok')
        with redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['--new-token', '--token-file', out]), 0)
        tok = Path(out).read_text().strip()
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)
        self.assertTrue(V.Credential(path=V.token_path(self.d)).bearer_ok(tok))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['--new-token', '--token-file', out]), 1)   # never replaces a file
            self.assertEqual(V.main(['--token-file', out]), 2)
        self.assertEqual(Path(out).read_text().strip(), tok)

    def test_new_token_json_to_a_pipe(self):
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['--new-token', '--json']), 0)
        tok = json.loads(buf.getvalue())['token']
        self.assertTrue(V.Credential(path=V.token_path(self.d)).bearer_ok(tok))
        with mock.patch.object(V.sys.stdout, 'isatty', return_value=True), redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['--new-token', '--json']), 2)   # never onto a terminal
        with redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['--json']), 2)

    def test_visitor_add_out_and_json(self):
        out = os.path.join(self.d, 'link.json')
        with redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['visitor', 'add', '--device', 'd1', '--expires', '2d', '--label', 'guest',
                                     '--link', 'https://demo.test/', '--out', out]), 0)
        doc = json.loads(Path(out).read_text())
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)
        self.assertEqual(doc['url'], 'https://demo.test/#k=' + doc['key'])
        self.assertEqual(V._load_visitors(self.d)[0]['hash'], V.digest(doc['key']))
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['visitor', 'add', '--device', 'd2', '--json']), 0)
        self.assertEqual(json.loads(buf.getvalue())['device'], 'd2')
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(V.main(['visitor', 'list']), 0)
        self.assertNotIn(doc['key'], buf.getvalue())
        self.assertIn('guest', buf.getvalue())
        with redirect_stderr(io.StringIO()):
            self.assertEqual(V.main(['visitor', 'revoke', doc['id']]), 0)
            self.assertEqual(V.main(['visitor', 'revoke', doc['id']]), 1)


if __name__ == '__main__':
    unittest.main()
