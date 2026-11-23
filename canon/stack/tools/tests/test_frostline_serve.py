"""lab 4: frostline serve, after the security review. Every test runs a real serve on
a loopback socket with a fake `frostline`/`flb` on PATH that logs the argv it got (and, for `frostline mcp`, every MCP message).
The review's exploit inputs are the test inputs; each test fails on the serve before the fix (head 9d9aa591).
Run: python3 -m unittest discover -s canon/stack/tools/tests -p test_frostline_serve.py"""
from _scratch import scratch_dir
import gzip
import hashlib
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import stat
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-serve-test-'))
spec = importlib.util.spec_from_file_location('frostline_serve', TOOLS / 'frostline_serve.py')
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)
S.MIN_FREE = 0   # the box's free space is not this file's subject (under 10 GiB free, 16 tests here answered 507); the tests of the floor set MIN_FREE themselves

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
log = os.environ['FAKE_LOG']
def note(x):
    with open(log, 'a') as f:
        f.write(json.dumps(x) + '\n')
argv = sys.argv[1:]
note({'argv': [os.path.basename(sys.argv[0])] + argv})
RUNS = os.environ.get('FAKE_RUNS')
PS = json.dumps({'ok': True, 'live': 2, 'devices': [{'device': 'd1', 'owner': 'acct'}, {'device': 'd2', 'owner': 'acct'}],
                 'leftover': [{'prefix': '/var/tmp/p-d2', 'pids': [7], 'count': 1}], 'clean': False, 'next': 'kill 7'})
def runlist():
    rows = [{'run': n, 'path': os.path.join(RUNS, n)} for n in sorted(os.listdir(RUNS)) if not n.startswith('.')]
    return json.dumps({'ok': True, 'runs': rows, 'count': len(rows)})
if argv[-2:] == ['--version', '--json'] or argv == ['--version', '--json']:
    print(json.dumps({'release': 'canon test', 'format': '4.12.0'})); sys.exit(0)
if 'mcp' in argv:
    import subprocess
    note({'mcpchild': subprocess.Popen(['sleep', '300']).pid})
    for line in sys.stdin:
        m = json.loads(line)
        note({'mcp': m})
        if 'id' in m:
            name = (m.get('params') or {}).get('name')
            text = PS if name == 'ps' else runlist() if name == 'run_list' else 'ran'
            print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'content': [{'type': 'text', 'text': text}]}}), flush=True)
    sys.exit(0)
if 'bigout' in argv:
    print('x' * 5000); sys.exit(0)
if 'spawn-child' in argv:
    import subprocess, time
    c = subprocess.Popen(['sleep', '300'])
    note({'child': c.pid})
    time.sleep(300)
if 'devices' in argv:
    print(json.dumps({'ok': True, 'live': 2, 'host_cpus': '0-3', 'devices': [{'device': 'd1', 'session': 's-d1'},
                                                                           {'device': 'd2', 'session': 's-d2'}]})); sys.exit(0)
if 'run' in argv and 'show' in argv and '--json' in argv:   # serve's run check: like the CLI, last falls back to the newest
    k = argv.index('show')
    name = argv[k + 1] if k + 1 < len(argv) and not argv[k + 1].startswith('-') else 'last'
    dev = argv[argv.index('--device') + 1] if '--device' in argv else 'default'
    if name == 'last':
        f = os.path.join(RUNS, '.last-' + dev)
        name = open(f).read().strip() if os.path.exists(f) else sorted(os.listdir(RUNS))[-1]
    d = os.path.join(RUNS, name)
    if not os.path.isdir(d):
        print(json.dumps({'ok': False, 'error': 'not-found'})); sys.exit(1)
    print(json.dumps({'ok': True, 'run': name, 'path': d, 'device': dev})); sys.exit(0)
if 'run' in argv and 'list' in argv:
    print(runlist()); sys.exit(0)
if argv[-1:] == ['ps'] or argv[-2:] == ['ps', '--json']:
    print(PS); sys.exit(0)
print(json.dumps({'ok': True, 'argv': argv}))
'''


class Box:
    """a serve on loopback with fake CLI tools; tokens by name"""
    def __enter__(self):
        self.td = tempfile.TemporaryDirectory()
        d = Path(self.td.name)
        self.bin, self.log = d / 'bin', d / 'fake.log'
        self.bin.mkdir()
        for n in ('frostline', 'flb'):
            (self.bin / n).write_text(FAKE); os.chmod(self.bin / n, 0o755)
        # each box starts with its own unauthenticated-line budget: the per-minute counter is module state, and tests that ran
        # before in the same process and minute had used it up (M2Audit lost the line of its unauthenticated request, 2026-11-22)
        self.patches = [mock.patch.dict(S._UNAUTH, {'minute': -1, 'n': 0}),
                        mock.patch.object(S, 'CONF', d / 'conf'), mock.patch.object(S, 'TOKENS', d / 'conf' / 'tokens.json'),
                        mock.patch.object(S, 'AUDIT', d / 'conf' / 'audit.jsonl'), mock.patch.object(S, 'SPOOL', d / 'spool'),
                        mock.patch.dict(os.environ, {'PATH': '%s:%s' % (self.bin, os.environ['PATH']), 'FAKE_LOG': str(self.log),
                                                     'FAKE_RUNS': str(d / 'runs')}),
                        mock.patch.object(S, 'MCP_SESSIONS', {}), mock.patch.object(S, 'RES', {}, create=True),
                        mock.patch.object(S, 'BUILT', {}, create=True)]
        for p in self.patches:
            p.start()
        (d / 'spool').mkdir()   # (the pre-review serve made it only in main)
        self.runs = d / 'runs'   # run records: r1-d1 (device d1), r2-d2 (d2), r3-nodev (no session.json), r4-default (no device)
        for n, sess in (('r1-d1', {'device': 'd1'}), ('r2-d2', {'device': 'd2'}), ('r3-nodev', None), ('r4-default', {'run': 'x'})):
            (self.runs / n).mkdir(parents=True)
            if sess is not None:
                (self.runs / n / 'session.json').write_text(json.dumps(sess))
        self.toks = {}
        self.srv = getattr(S, 'Server', S.ThreadingHTTPServer)(('127.0.0.1', 0), S.H)   # (the pre-review serve had no Server)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]
        return self

    def __exit__(self, *a):
        self.srv.shutdown(); self.srv.server_close()
        for s in list(S.MCP_SESSIONS.values()):
            s.close()
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()

    def token(self, name, scopes, devices=None):
        tok = 'tok-' + name
        d = S._load()
        d[hashlib.sha256(tok.encode()).hexdigest()] = {'name': name, 'scopes': scopes, 'devices': devices, 'created': 0,
                                                       'expires': time.time() + 3600}
        S._save(d)
        self.toks[name] = tok
        return tok

    def req(self, method, path, tok=None, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        h = dict(headers or {})
        if tok:
            h['Authorization'] = 'Bearer ' + tok
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode(); h.setdefault('Content-Type', 'application/json')
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data), dict(r.getheaders())
        except ValueError:
            return r.status, data, dict(r.getheaders())

    def cli(self, tok, argv, device=None, **kw):
        return self.req('POST', '/v1/cli', tok, dict({'argv': argv, 'device': device}, **kw))

    def ran(self):
        try:
            return [json.loads(l) for l in self.log.read_text().splitlines()]
        except OSError:
            return []

    def argvs(self):
        return [x['argv'] for x in self.ran() if 'argv' in x and x['argv'][1:3] != ['--version', '--json']]

    def raw(self, data, wait=3.0):
        s = socket.create_connection(('127.0.0.1', self.port), timeout=wait)
        try:
            s.sendall(data)
        except OSError:
            pass   # the server answered and closed before the whole body went
        out = b''
        try:
            while True:
                b = s.recv(65536)
                if not b:
                    break
                out += b
        except socket.timeout:
            pass
        s.close()
        return out

    def audit(self):
        return [json.loads(l) for l in S.AUDIT.read_text().splitlines()]


def mcp(box, tok, msg, sid=None):
    return box.req('POST', '/mcp', tok, msg, {'Mcp-Session-Id': sid} if sid else None)


class C1Mcp(unittest.TestCase):
    def test_tools_call_without_id_is_refused_and_audited(self):
        with Box() as b:
            t = b.token('p', ['drive'], ['d1'])
            st, _, h = mcp(b, t, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            sid = h['Mcp-Session-Id']
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'method': 'tools/call',
                                    'params': {'name': 'flow', 'arguments': {'file': '/etc/passwd', 'device': 'd2'}}}, sid)
            self.assertEqual(st, 400)
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                    'params': {'name': 'flow', 'arguments': {'file': '/etc/passwd'}}}, sid)
            self.assertTrue(ans['result']['isError'])
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 3, 'method': 'resources/read', 'params': {}}, sid)
            self.assertEqual(st, 400)
            st, _, _ = mcp(b, t, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, sid)
            self.assertEqual(st, 202)
            time.sleep(0.3)
            sent = [x['mcp'] for x in b.ran() if 'mcp' in x]
            self.assertEqual([m.get('method') for m in sent], ['initialize', 'notifications/initialized'])
            verbs = [a['verb'] for a in b.audit()]
            self.assertIn('mcp:tools/call', verbs)
            self.assertIn('mcp:flow', verbs)

    def test_checked_tool_call_reaches_the_child_with_the_pinned_device(self):
        with Box() as b:
            t = b.token('p', ['drive'], ['d1'])
            sid = mcp(b, t, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'tap', 'arguments': {'x': 1, 'y': 2}}}, sid)
            self.assertFalse(ans['result'].get('isError'))
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
                                    'params': {'name': 'tap', 'arguments': {'x': 1, 'y': 2, 'device': 'd2'}}}, sid)
            self.assertTrue(ans['result']['isError'])
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
                                    'params': {'name': 'push_file', 'arguments': {'app': 'X', 'source': '/etc/shadow'}}}, sid)
            self.assertTrue(ans['result']['isError'])
            time.sleep(0.3)
            calls = [x['mcp'] for x in b.ran() if 'mcp' in x and x['mcp'].get('method') == 'tools/call']
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]['params']['arguments']['device'], 'd1')


DRIVE_VERBS = ['up', 'down', 'relaunch', 'tap', 'double-tap', 'swipe', 'pinch', 'multitouch', 'hold', 'type', 'key', 'back',
               'restart-app', 'snapshot', 'rotate', 'screenshot', 'record', 'ui-tree', 'find', 'tap-label', 'wait-for', 'wait-stable',
               'ocr', 'status', 'control', 'devices', 'logs', 'motion', 'strip', 'report', 'doctor', 'audio', 'apps', 'version',
               'ps', 'look', 'stats', 'wait', 'expect', 'run', 'appearance', 'posture', 'open-url']
INSTALL_VERBS = ['add', 'remove', 'push-file', 'data']

# The table is checked against this tree's CLI. Verbs and options whose CLI PR has not reached this tree yet (the tooling stack
# #695-#714, lab 5 #685 #703) are skipped while missing here; FROSTLINE_SERVE_TEST_TREE=<a checkout with them> checks them all.
TREE = os.environ.get('FROSTLINE_SERVE_TEST_TREE')
AHEAD_VERBS = {'ps', 'look', 'stats', 'wait', 'expect', 'run', 'appearance'}
AHEAD_OPTS = {('logs', o) for o in ('--run', '--service', '--launcher', '--all')} | {('swipe', '--curve'), ('swipe', '--no-kick'),
              ('wait-stable', '--whole'), ('up', '--framestats'), ('ui-tree', '--text')} | \
    {(v, o) for v in getattr(S, 'EXPECT_ACTIONS', ()) for o in getattr(S, '_EXPECT_OPTS', ())} | \
    {(v, o) for v in getattr(S, 'SETTLE_ACTIONS', ()) for o in ('--no-wait', '--settle-timeout', '--strict')}


def ahead(verb, opt):
    return not TREE and (verb in AHEAD_VERBS or (verb, opt) in AHEAD_OPTS)


def cli_calls():
    """{(verb, --option): the rest of its add_argument line} from frostline.py's argparse calls (sub.add_parser +
    VAR.add_argument; tap-label/find share a loop; option helpers applied to a tuple of verbs: add_expect_args, add_settle_args)"""
    import re
    tools = Path(TREE) / 'canon/stack/tools' if TREE else TOOLS
    src = (tools / 'frostline.py').read_text()
    for path in (tools / 'frostline_open_url.py', tools / 'frostline_posture.py'):
        if path.is_file():
            src += '\n' + re.sub(r"\(\s*'", "('", path.read_text().replace('"', "'"))
    calls = {}
    starts = [(m.start(), m.group(1), [m.group(2)]) for m in re.finditer(r"^\s+(\w+) = sub\.add_parser\('([\w-]+)'", src, re.M)]
    starts += [(m.start(), 'tl', ['tap-label', 'find']) for m in re.finditer(r"for name in \('tap-label', 'find'\):", src)]
    starts.sort()
    for i, (pos, var, verbs) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else pos + 6000
        for m in re.finditer(r"\b%s\.add_argument\('(--[\w-]+)'([^\n]*)" % re.escape(var), src[pos:end]):
            for v in verbs:
                calls.setdefault((v, m.group(1)), m.group(2))
    for m in re.finditer(r"\bg\.add_argument\('(--[\w-]+)'([^\n]*)", src):   # the logs source group
        calls.setdefault(('logs', m.group(1)), m.group(2))
    for helper, tup in (('add_expect_args', 'EXPECT_ACTIONS'), ('add_settle_args', 'SETTLE_ACTIONS')):
        m = re.search(r"^%s = \(([^)]*)\)" % tup, src, re.M)
        f = re.search(r"^def %s\(p\):\n(.*?)(?=^\S)" % helper, src, re.M | re.S)
        if m and f and re.search(r"%s\(sub\.choices" % helper, src):
            for o in re.finditer(r"\bg\.add_argument\('(--[\w-]+)'([^\n]*)", f.group(1)):
                for v in re.findall(r"'([\w-]+)'", m.group(1)):
                    calls[(v, o.group(1))] = o.group(2)
    return calls


def cli_options():
    """{verb: set of --options} (see cli_calls)"""
    out = {}
    for (v, o) in cli_calls():
        out.setdefault(v, set()).add(o)
    return out


class TableGuard(unittest.TestCase):
    """review residual: the table is only as good as its match with the CLI; every option it allows must exist for that verb"""
    def test_every_allowed_option_exists_in_the_cli(self):
        cli = cli_options()
        missing = {v: sorted(o for o in set(opts) - cli.get(v, set()) if not ahead(v, o)) for v, (_, _, opts) in S.VERBS.items()}
        missing = {v: m for v, m in missing.items() if m}
        self.assertEqual(missing, {})


class H1Devices(unittest.TestCase):
    def test_the_table_covers_the_listed_verbs(self):
        self.assertEqual(set(S.VERBS), set(DRIVE_VERBS + INSTALL_VERBS))

    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_every_scoped_verb_forces_the_pinned_device(self):
        with Box() as b:
            tok = {'drive': b.token('dr', ['drive'], ['d1']), 'install': b.token('in', ['install'], ['d1'])}
            for verb in DRIVE_VERBS + INSTALL_VERBS:
                t = tok['install' if verb in INSTALL_VERBS else 'drive']
                self.assertEqual(b.cli(t, [verb], device='d2')[0], 403, verb)
                self.assertEqual(b.cli(t, [verb, '--device=d2'])[0], 400, verb)
                self.assertEqual(b.cli(t, [verb, '--device', 'd2'])[0], 400, verb)
            n = len(b.argvs())
            st, r, _ = b.cli(tok['install'], ['add', 'up/x.app', '--name', 'x'])
            got = b.argvs()[n:]
            self.assertEqual(got[-1][:3], ['frostline', '--device', 'd1'])
            self.assertFalse(any('d2' in a for a in b.argvs()))

    def test_flb_and_build_are_admin(self):
        with Box() as b:
            t = b.token('dr', ['drive', 'install'])
            self.assertIn(b.cli(t, ['flb', 'run', '--device=d9', 'x'])[0], (400, 403))
            self.assertEqual(b.cli(t, ['flb', 'build', 'x'])[0], 403)
            self.assertFalse(any(a[0] == 'flb' for a in b.argvs()))
            with mock.patch.object(sys, 'argv', ['serve', 'token', 'create', '--name', 'bb', '--scope', 'build']), \
                    self.assertRaises(SystemExit) as e:
                S.main()
            self.assertIn('admin', str(e.exception))


class H2Areas(unittest.TestCase):
    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_tokens_cannot_read_each_other(self):
        with Box() as b:
            a, c = b.token('a', ['install']), b.token('c', ['drive'], ['d1'])
            st, r, _ = b.req('POST', '/v1/upload?name=Secret.app.tar.gz', a, b'SECRET')
            self.assertEqual(st, 200)
            p = r['path']
            self.assertEqual(b.req('GET', '/v1/files?path=' + p, a)[1], b'SECRET')
            self.assertEqual(b.req('GET', '/v1/files?path=' + p, c)[0], 403)
            self.assertEqual(b.req('GET', '/v1/files?path=' + str(S.SPOOL), c)[0], 403)
            self.assertEqual(b.req('GET', '/v1/files?path=' + str(S.SPOOL / 'a'), c)[0], 403)
            st, tarb, _ = b.req('GET', '/v1/files?path=' + str(S.SPOOL / 'c'), c)
            self.assertEqual(st, 200)
            self.assertNotIn(b'SECRET', tarb)
            self.assertEqual(b.cli(c, ['strip', p])[0], 403)   # nor through a path argument

    def test_mcp_recordings_are_per_token_names(self):
        root = str(S.mcp_out_roots()[0])
        t1 = tid('ci')
        self.assertEqual(S.mcp_out_path(root + '/%s-rec1/video.mkv' % t1, {'name': 'ci'})[1], ['%s-rec1' % t1, 'video.mkv'])
        t2 = tid('ci-2')
        for p, who in ((root + '/%s-rec1' % t1, 'ci-2'), (root + '/%s-rec' % t2, 'ci'), (root + '/ci-2-rec', 'ci'),
                       (root, 'ci'), ('/etc/passwd', 'ci')):
            self.assertIsNone(S.mcp_out_path(p, {'name': who}), (p, who))

    def test_spool_is_not_the_clients_folder(self):
        src = (TOOLS / 'frostline_serve.py').read_text()
        self.assertNotIn("'.frostline-remote'", src.split("SPOOL = ")[1].split('\n')[0])


class H4Framing(unittest.TestCase):
    def test_one_response_per_connection(self):
        with Box() as b:
            smug = b'GET /v1/health HTTP/1.1\r\nHost: a\r\n\r\n'
            out = b.raw(b'POST /x HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n' % len(smug) + smug)
            self.assertEqual(out.count(b'HTTP/1.1 '), 1)
            self.assertIn(b'Connection: close', out)
            for hdr in (b'Transfer-Encoding: chunked\r\n', b'Content-Length: -1\r\n', b'Content-Length: abc\r\n',
                        b'Content-Length: 5\r\nContent-Length: 6\r\n'):
                out = b.raw(b'POST /v1/cli HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer nope\r\n' + hdr + b'\r\n' + b'0\r\n\r\n' + smug)
                self.assertEqual(out.count(b'HTTP/1.1 '), 1, hdr)
                self.assertRegex(out.split(b'\r\n')[0], rb' (400|501) ', hdr)


class H5Sizes(unittest.TestCase):
    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_negative_length_and_compressed_sync(self):
        with Box() as b, mock.patch.object(S, 'AREA_QUOTA', 1 << 20, create=True), \
                mock.patch.object(S, 'SPOOL_QUOTA', 1 << 20, create=True):
            a = b.token('ad', ['admin'])
            i = b.token('in', ['install'])
            out = b.raw(b'POST /v1/upload?name=x HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nContent-Length: -1\r\n\r\n'
                        % i.encode() + b'A' * (2 << 20))
            self.assertIn(b' 400 ', out.split(b'\r\n')[0])
            self.assertLess(S.area_bytes(S.SPOOL / 'in') if (S.SPOOL / 'in').exists() else 0, 1 << 20)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode='w') as tf:
                man = json.dumps({'files': ['big'], 'hash': 'h'}).encode()
                ti = tarfile.TarInfo('.frostline-manifest.json'); ti.size = len(man); tf.addfile(ti, io.BytesIO(man))
                ti = tarfile.TarInfo('big'); ti.size = 8 << 20; tf.addfile(ti, io.BytesIO(b'\0' * (8 << 20)))
            bomb = gzip.compress(buf.getvalue())
            self.assertLess(len(bomb), 1 << 20)
            st, r, _ = b.req('POST', '/v1/sync?tree=t', a, bomb)
            self.assertEqual(st, 400)
            self.assertFalse((S.SPOOL / 'ad' / 'src' / 't' / 'big').exists())

    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_sparse_member_refused(self):
        with Box() as b:
            a = b.token('ad', ['admin'])
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode='w', format=tarfile.GNU_FORMAT) as tf:
                man = json.dumps({'files': ['sp'], 'hash': 'h'}).encode()
                ti = tarfile.TarInfo('.frostline-manifest.json'); ti.size = len(man); tf.addfile(ti, io.BytesIO(man))
                ti = tarfile.TarInfo('sp'); ti.type = tarfile.GNUTYPE_SPARSE; ti.size = 0
                tf.addfile(ti)
            st, r, _ = b.req('POST', '/v1/sync?tree=t', a, buf.getvalue())
            self.assertEqual(st, 400)


def _tar(manifest_files, members, h='h1'):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as tf:
        man = json.dumps({'files': manifest_files, 'hash': h}).encode()
        ti = tarfile.TarInfo('.frostline-manifest.json'); ti.size = len(man); tf.addfile(ti, io.BytesIO(man))
        for name, kind, data in members:
            ti = tarfile.TarInfo(name)
            if kind == 'file':
                ti.size = len(data); ti.mode = 0o4755 if name.endswith('.suid') else 0o644
                tf.addfile(ti, io.BytesIO(data))
            else:
                ti.type = {'sym': tarfile.SYMTYPE, 'hard': tarfile.LNKTYPE, 'dev': tarfile.CHRTYPE, 'fifo': tarfile.FIFOTYPE}[kind]
                ti.linkname = data or ''
                tf.addfile(ti)
    return buf.getvalue()


class SyncMembers(unittest.TestCase):
    def test_tree_rules(self):
        with Box() as b:
            a = b.token('ad', ['admin'])
            top = S.SPOOL / 'ad' / 'src' / 't1'
            sync = lambda base, body: b.req('POST', '/v1/sync?tree=t1&base=%s' % base, a, body)
            st, r, _ = sync('', _tar(['a.swift', 'x/b.swift', 'old.txt', 'run.suid'], [('a.swift', 'file', b'A'), ('x/b.swift', 'file', b'B'),
                                                                                    ('old.txt', 'file', b'O'), ('run.suid', 'file', b'S')]))
            self.assertEqual((st, r['written']), (200, 4))
            self.assertEqual(stat.S_IMODE(os.stat(top / 'run.suid').st_mode), 0o755)   # no setuid
            st, r, _ = sync('h1', _tar(['a.swift', 'x/b.swift'], [('a.swift', 'file', b'A2')], 'h2'))
            self.assertEqual((st, r['written'], r['deleted']), (200, 1, 2))
            self.assertFalse((top / 'old.txt').exists())
            self.assertEqual(sync('stale', _tar([], []))[0], 409)
            for bad in (_tar(['../e'], [('../e', 'file', b'E')]), _tar(['l'], [('l', 'sym', '/etc')]),
                        _tar(['h'], [('h', 'hard', '/etc/passwd')]), _tar(['d'], [('d', 'dev', None)]), _tar(['f'], [('f', 'fifo', None)]),
                        _tar(['a'], [('b', 'file', b'B')]), _tar(['/abs'], [('/abs', 'file', b'X')])):
                self.assertEqual(sync('', bad)[0], 400)
            out = S.SPOOL / 'outside'
            out.mkdir()
            os.symlink(out, top / 'x2')
            self.assertEqual(sync('', _tar(['x2/c'], [('x2/c', 'file', b'C')]))[0], 200)
            self.assertFalse((out / 'c').exists())
            (top / 'x3').mkdir()
            self.assertEqual(sync('', _tar(['x3'], [('x3', 'file', b'file now')]))[0], 200)   # a folder became a file
            self.assertEqual((top / 'x3').read_bytes(), b'file now')


class M1Options(unittest.TestCase):
    def test_options_outside_the_table_are_refused(self):
        with Box() as b:
            d, i = b.token('dr', ['drive']), b.token('in', ['install'])
            for t, argv in ((d, ['up', 'settings', '--solo']), (d, ['up', 'settings', '--exec-host']), (d, ['up', 'settings', '--sigtrace']),
                            (d, ['up', 'settings', '--variant', 'x']), (d, ['up', 'settings', '--cpus', 'all']),
                            (i, ['remove', 'alice/App', '--force']), (i, ['add', 'x.app', '--shared']), (d, ['strip', '-e/etc/passwd']),
                            (d, ['test', 'x']), (d, ['flow', 'x']), (d, ['exec', 'x']), (d, ['logs', '--grep=x', '--path-alias', 'A=/etc/shadow'])):
                self.assertEqual(b.cli(t, argv)[0], 403, argv)
            self.assertEqual(b.argvs(), [])

    def test_no_host_path_reaches_the_cli(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            for argv in (['record', 'A=/etc/shadow'], ['record', 'k:/etc/shadow'], ['screenshot', 'file:///etc/passwd'],
                         ['motion', 'stop', '../../../etc'], ['strip', '/etc/passwd'], ['record', '--seconds', '1', '/etc/x']):
                b.cli(d, argv)
            for a in b.argvs():
                for x in a[1:]:
                    self.assertFalse(x.startswith('/') and not x.startswith(str(S.SPOOL)), a)
                    self.assertNotIn('..', x.split('/'), a)

    def test_text_is_text(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            self.assertEqual(b.cli(d, ['type', '--', '/etc/passwd'])[0], 200)
            self.assertEqual(b.cli(d, ['type', '--', '-rf'])[0], 200)
            self.assertEqual(b.argvs()[-2][-1], '/etc/passwd')
            self.assertEqual(b.argvs()[-1][-2:], ['--', '-rf'])


class M2Audit(unittest.TestCase):
    def test_one_line_per_request(self):
        with Box() as b:
            d = b.token('dr', ['drive'], ['d1'])
            reqs = [lambda: b.req('POST', '/v1/upload?name=x', d, b'x'), lambda: b.cli(d, ['tap', '--device=d2']),
                    lambda: b.req('POST', '/v1/upload?name=../x', d, b'x'), lambda: b.req('DELETE', '/mcp', d),
                    lambda: b.req('POST', '/v1/cli', d, b'{"argv": ["status"], "timeout": NaN}'),
                    lambda: b.req('GET', '/' + 'A' * 60000, None), lambda: b.cli(d, ['status'])]
            for r in reqs:
                r()
            end = time.time() + 3   # the line is written right after the response is sent
            while len([l for l in b.audit() if l.get('phase') != 'start']) < len(reqs) and time.time() < end:
                time.sleep(0.05)
            time.sleep(0.2)
            lines = [l for l in b.audit() if l.get('phase') != 'start']
            self.assertEqual(len(lines), len(reqs), lines)
            self.assertTrue(all(len(json.dumps(l)) < 600 for l in lines))
            self.assertEqual(stat.S_IMODE(os.stat(S.AUDIT).st_mode), 0o600)
            self.assertEqual([l['rc'] for l in lines][4], 400)   # NaN timeout refused, CLI not started
            self.assertEqual(len(b.argvs()), 1)


class M3Limits(unittest.TestCase):
    def test_session_cap_and_revoke(self):
        with Box() as b:
            t = b.token('p', ['drive'])
            sids = [mcp(b, t, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2].get('Mcp-Session-Id') for _ in range(getattr(S, 'MAX_SESSIONS', 4))]
            self.assertTrue(all(sids))
            self.assertEqual(mcp(b, t, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[0], 429)
            procs = [s.p for s in S.MCP_SESSIONS.values()]
            S._save({})   # revoke everything
            th = threading.Thread(target=S.revoker, daemon=True)
            th.start()
            end = time.time() + 12
            while time.time() < end and any(p.poll() is None for p in procs):
                time.sleep(0.2)
            self.assertTrue(all(p.poll() is not None for p in procs))

    def test_header_read_timeout(self):
        self.assertTrue(S.H.timeout and S.H.timeout <= 60)   # serve's own setting (the test shortens it below)
        with Box() as b, mock.patch.object(S.H, 'timeout', 1):
            s = socket.create_connection(('127.0.0.1', b.port), timeout=5)
            s.sendall(b'GET /v1/health HTTP/1.1\r\nHost: x\r\n')   # never finishes the headers
            t0 = time.time()
            self.assertEqual(s.recv(100), b'')
            self.assertLess(time.time() - t0, 4)
            s.close()

    def test_health_says_little_without_a_token(self):
        with Box() as b:
            st, r, _ = b.req('GET', '/v1/health')
            self.assertEqual(set(r), {'ok', 'service'})
            st, r, _ = b.req('GET', '/v1/health', b.token('dr', ['drive']))
            self.assertEqual(r['spool'], str(S.SPOOL / 'dr'))


class FakeView(S.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    seen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakeView.seen.append((self.command, self.path, self.headers.get('Authorization')))
        b = b'{"ok": true}'
        self.send_response(200); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)

    do_POST = do_GET


class H6View(unittest.TestCase):
    def test_view_routes(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'vt').write_text('VIEWTOKEN\n')
            view = S.ThreadingHTTPServer(('127.0.0.1', 0), FakeView)
            threading.Thread(target=view.serve_forever, daemon=True).start()
            try:
                with Box() as b, mock.patch.object(S, 'VIEW', S.ViewTarget('http://127.0.0.1:%d' % view.server_address[1], str(Path(d) / 'vt'))):
                    t, p = b.token('dr', ['drive']), b.token('pin', ['drive'], ['d1'])
                    n = len(FakeView.seen)
                    self.assertEqual(b.req('POST', '/v1/view/v1/devices/d7/close', t, {'shutdown': True},
                                           {'Origin': 'https://attacker.example'})[0], 403)
                    self.assertEqual(b.req('POST', '/v1/view/v1/devices/d1/open', t, {'app': '/any/host/path.app'})[0], 403)
                    self.assertEqual(b.req('GET', '/v1/view/v1/stats', t)[0], 404)
                    self.assertEqual(b.req('GET', '/v1/view/v1/devices', p)[0], 403)
                    self.assertEqual(b.req('GET', '/v1/devices/d2/stream.avcc', p)[0], 403)
                    self.assertEqual(len(FakeView.seen), n)
                    self.assertEqual(b.req('GET', '/v1/view/v1/devices', t)[0], 200)
                    self.assertEqual(b.req('POST', '/v1/view/v1/devices/d1/open', t, {'app': 'settings'})[0], 200)
                    self.assertEqual(b.req('GET', '/v1/devices/d1/stream.avcc', p)[0], 200)
                    self.assertEqual(FakeView.seen[-1][2], 'Bearer VIEWTOKEN')
            finally:
                view.shutdown(); view.server_close()


class Redirect(S.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        Redirect.seen.append((self.server.server_address[1], self.headers.get('Authorization')))
        self.send_response(302); self.send_header('Location', 'http://127.0.0.1:%d/v1/health' % Redirect.target)
        self.send_header('Content-Length', '0'); self.end_headers()

    do_POST = do_GET


class EndToEndClient(unittest.TestCase):
    def test_bearer_does_not_follow_a_redirect(self):
        rc_src = Path(__file__).resolve().parents[3] / 'remote' / 'frostline'
        loader = importlib.machinery.SourceFileLoader('frostline_remote_rd', str(rc_src))
        R = importlib.util.module_from_spec(importlib.util.spec_from_loader('frostline_remote_rd', loader)); loader.exec_module(R)
        a, b = (S.ThreadingHTTPServer(('127.0.0.1', 0), Redirect) for _ in range(2))
        Redirect.target = b.server_address[1]
        for s in (a, b):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(R.Fail):
                R.HttpTransport('http://127.0.0.1:%d' % a.server_address[1], 'SECRET').health()
            self.assertFalse(any(port == b.server_address[1] for port, _ in Redirect.seen))
        finally:
            for s in (a, b):
                s.shutdown(); s.server_close()

    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_client_sync_over_http(self):
        rc_src = Path(__file__).resolve().parents[3] / 'remote' / 'frostline'
        loader = importlib.machinery.SourceFileLoader('frostline_remote_e2e', str(rc_src))
        R = importlib.util.module_from_spec(importlib.util.spec_from_loader('frostline_remote_e2e', loader)); loader.exec_module(R)
        with Box() as b, tempfile.TemporaryDirectory() as d:
            home, src = Path(d) / 'home', Path(d) / 'src'
            (src / 'App').mkdir(parents=True)
            with mock.patch.object(R, 'HOME', home):
                t = R.HttpTransport('http://127.0.0.1:%d' % b.port, b.token('ad', ['admin']))
                (src / 'App' / 'A.swift').write_text('a'); (src / 'App' / 'B.swift').write_text('b')
                os.symlink('/etc/hostname', src / 'App' / 'key')   # review M5: a link is never followed
                remote = str(S.SPOOL / 'ad' / 'src' / 'App-1234')
                self.assertEqual(t.sync_tree(src, remote), 2)
                self.assertEqual(t.sync_tree(src, remote), 0)
                (src / 'App' / 'B.swift').unlink(); (src / 'App' / 'C.swift').write_text('c')
                self.assertEqual(t.sync_tree(src, remote), 1)
                self.assertEqual(sorted(os.listdir(Path(remote) / 'App')), ['A.swift', 'C.swift'])
                for f in (home / 'sync').iterdir():   # review 3 R5: the file list is private
                    self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(home).st_mode), 0o700)



# ---------------------------------------------------------------------------------- second review (REVIEW-2-serve-remote-client.md)
def tid(name):   # the token id serve uses in shared folders (16 hex digits of sha256(name))
    return 't' + hashlib.sha256(name.encode()).hexdigest()[:16]


class R2N1Runs(unittest.TestCase):
    def test_pinned_token_cannot_name_another_session(self):
        with Box() as b:
            p = b.token('p', ['drive'], ['d1'])
            for argv in (['report', '--run', 's-d2', '--out', 'out'], ['report', '--run=s-d2'], ['doctor', 's-d2'], ['doctor', '..'],
                         ['report', '--run', '..']):
                self.assertEqual(b.cli(p, argv)[0], 403, argv)
            st, r, _ = b.cli(p, ['devices', '--json'])
            got = json.loads(S.base64.b64decode(r['stdout_b64']))
            self.assertEqual([d['device'] for d in got['devices']], ['d1'])


class R2N2Names(unittest.TestCase):
    def test_ci_cannot_reach_ci_2(self):
        with Box() as b, tempfile.TemporaryDirectory() as d, mock.patch.object(S, 'mcp_out_roots', lambda: [Path(d)], create=True):
            ci, ci2 = b.token('ci', ['drive']), b.token('ci-2', ['drive'])
            take = Path(d) / ('%s-rec-1' % tid('ci-2'))
            take.mkdir(); (take / 'video.mkv').write_bytes(b'VIDEO')
            self.assertEqual(b.req('GET', '/v1/files?path=%s/video.mkv' % take, ci2)[1], b'VIDEO')
            self.assertIn(b.req('GET', '/v1/files?path=%s/video.mkv' % take, ci)[0], (403, 404))
            self.assertIn(b.req('GET', '/v1/files?path=%s/ci-2-rec-1/video.mkv' % d, ci)[0], (403, 404))
            sid = mcp(b, ci, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            st, ans, _ = mcp(b, ci, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                     'params': {'name': 'record', 'arguments': {'action': 'stop', 'dir': take.name}}}, sid)
            st, ans, _ = mcp(b, ci, {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
                                     'params': {'name': 'record', 'arguments': {'dir': 7}}}, sid)
            self.assertTrue(ans['result']['isError'])
            time.sleep(0.3)
            # (review 3 T2: a scoped token's MCP record is refused outright; nothing named ci-2's take reaches the child)
            self.assertTrue(ans['result']['isError'])
            calls = [x for x in b.ran() if 'mcp' in x and x['mcp'].get('method') == 'tools/call']
            self.assertEqual(calls, [])   # review 4: nothing reached the child (asserted, not an empty all())


class R2N3Quota(unittest.TestCase):
    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_parallel_uploads_and_output_caps(self):
        with Box() as b, mock.patch.object(S, 'AREA_QUOTA', 1 << 20):
            i = b.token('in', ['install'])
            codes = []

            def up():
                codes.append(b.req('POST', '/v1/upload?name=x', i, b'A' * (900 << 10))[0])
            th = [threading.Thread(target=up) for _ in range(6)]
            [x.start() for x in th]; [x.join() for x in th]
            self.assertLessEqual(codes.count(200), 1, codes)
            self.assertLessEqual(S.area_bytes(S.SPOOL / 'in'), 1 << 20)
        with Box() as b:
            d = b.token('dr', ['drive'])
            self.assertEqual(b.cli(d, ['record', 'take', '--raw', '--seconds', '600', '--max-mb', '100000000'])[0], 403)
            self.assertEqual(b.cli(d, ['record', 'take', '--seconds', '601'])[0], 403)
            self.assertEqual(b.cli(d, ['record', 'take', '--seconds', '5'])[0], 200)
            self.assertIn('--max-mb=512', b.argvs()[-1])

    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_multitouch_writes_nothing_in_the_daemon(self):
        with Box() as b, tempfile.TemporaryDirectory() as tmp, mock.patch.object(S.tempfile if hasattr(S, 'tempfile') else tempfile, 'tempdir', tmp):
            d = b.token('dr', ['drive'])
            sid = mcp(b, d, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            before = set(os.listdir(tempfile.gettempdir()))
            st, ans, _ = mcp(b, d, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                    'params': {'name': 'multitouch', 'arguments': {'fingers': [[[0, 10, 10], [100, 20, 20]]]}}}, sid)
            self.assertFalse(ans['result'].get('isError'))
            self.assertEqual(set(os.listdir(tempfile.gettempdir())) - before, set())


class StreamView(S.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.endswith('/input'):
            self.send_response(101); self.send_header('Upgrade', 'websocket'); self.send_header('Connection', 'Upgrade'); self.end_headers()
            self.wfile.flush()
            return
        self.send_response(200); self.send_header('Content-Type', 'application/octet-stream'); self.end_headers()
        try:
            for _ in range(600):
                self.wfile.write(b'F' * 1000); self.wfile.flush(); time.sleep(0.05)
        except OSError:
            pass

    do_POST = do_GET


class R2N4N11View(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        (Path(self.td.name) / 'vt').write_text('VT\n')
        self.view = S.ThreadingHTTPServer(('127.0.0.1', 0), StreamView)
        self.view.daemon_threads = True
        threading.Thread(target=self.view.serve_forever, daemon=True).start()

    def tearDown(self):
        self.view.shutdown(); self.view.server_close(); self.td.cleanup()

    def target(self):
        return mock.patch.object(S, 'VIEW', S.ViewTarget('http://127.0.0.1:%d' % self.view.server_address[1], str(Path(self.td.name) / 'vt')))

    def test_revoke_ends_a_stream(self):
        with Box() as b, self.target():
            p = b.token('p', ['drive'], ['d1'])
            s = socket.create_connection(('127.0.0.1', b.port), timeout=10)
            s.sendall(('GET /v1/devices/d1/stream.avcc HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\n\r\n' % p).encode())
            self.assertTrue(s.recv(100).startswith(b'HTTP/1.1 200'))
            S._save({})
            threading.Thread(target=S.revoker, daemon=True).start()
            end, closed = time.time() + 12, False
            while time.time() < end:
                try:
                    if not s.recv(65536):
                        closed = True
                        break
                except OSError:
                    closed = True
                    break
            s.close()
            self.assertTrue(closed)

    def test_upgrade_only_on_input(self):
        with Box() as b, self.target():
            t = b.token('dr', ['drive'])
            out = b.raw(('POST /v1/view/v1/devices/d2/close HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nUpgrade: websocket\r\n'
                         'Connection: Upgrade\r\nContent-Length: 0\r\n\r\n' % t).encode())
            self.assertIn(b' 400 ', out.split(b'\r\n')[0])
            out = b.raw(('GET /v1/devices/d1/input HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nUpgrade: websocket\r\n'
                         'Connection: Upgrade\r\nSec-WebSocket-Key: a2V5\r\nSec-WebSocket-Version: 13\r\n\r\n' % t).encode(), wait=2)
            self.assertIn(b' 101 ', out.split(b'\r\n')[0])


class R2N5Slots(unittest.TestCase):
    def test_idle_sockets_do_not_lock_tokens_out(self):
        with Box() as b:
            t = b.token('dr', ['drive'])
            n = getattr(S, 'MAX_CONNECTIONS', 256)   # review 3: as many idle sockets as the connection cap (T1)
            import resource   # the caller's shell may allow fewer descriptors than this test needs (1024 on a plain ssh login)
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            need = 4 * n + 256
            if soft < need:
                if hard != resource.RLIM_INFINITY and hard < need:
                    self.skipTest('needs %d open files; this shell allows %d (ulimit -n)' % (need, hard))
                resource.setrlimit(resource.RLIMIT_NOFILE, (need, hard))
                self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
            b.srv.socket.listen(n + 64)   # the default backlog (5) makes the kernel drop most of a burst of n connects and the client retries after 1 s: 20 s of waiting that tests nothing
            idle = [socket.create_connection(('127.0.0.1', b.port)) for _ in range(n)]
            time.sleep(0.5)   # all accepted and holding a slot (serve's own header deadline is longer)
            try:
                try:
                    st = b.cli(t, ['status'])[0]
                except (OSError, http.client.HTTPException):
                    st = 'closed'
                self.assertEqual(st, 200)
                time.sleep(getattr(S, 'HEADER_S', 10) + 1)   # the header deadline closes the idle ones
                self.assertEqual(idle[0].recv(10), b'')
            finally:
                for s in idle:
                    s.close()

    def test_per_token_cap_answers(self):
        with Box() as b, mock.patch.object(S, 'MAX_PER_TOKEN', 0, create=True):
            self.assertEqual(b.cli(b.token('dr', ['drive']), ['status'])[0], 429)


class R2N6Audit(unittest.TestCase):
    def test_flood_does_not_erase_token_lines(self):
        with Box() as b, mock.patch.object(S, 'AUDIT_MAX', 2000), mock.patch.object(S, 'UNAUTH_PER_MIN', 5, create=True):
            t = b.token('dr', ['drive'])
            b.cli(t, ['status'])
            for _ in range(80):
                b.req('GET', '/x')
            time.sleep(0.3)
            text = ''.join(f.read_text() for f in S.CONF.glob('audit*.jsonl'))
            self.assertIn('"token": "dr"', text)
            self.assertLessEqual(text.count('"verb": "GET /x"'), 6)


class R2N7Env(unittest.TestCase):
    def test_drive_cannot_set_app_environment(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            for argv in (['up', 'settings', '--secret-env', 'DYLD_INSERT_LIBRARIES=k', '--secrets', 'out/s.json'],
                         ['up', 'settings', '--secret-arg', 'x'], ['up', 'settings', '--secrets', 'out/s.json']):
                self.assertEqual(b.cli(d, argv)[0], 403, argv)


class R2N9N15Tokens(unittest.TestCase):
    def test_revoke_removes_the_area_and_admin_is_not_pinned(self):
        with Box() as b:
            a = b.token('old', ['install'])
            self.assertEqual(b.req('POST', '/v1/upload?name=x', a, b'OLD')[0], 200)
            with mock.patch.object(sys, 'argv', ['serve', 'token', 'revoke', 'old']):
                S.main()
            self.assertFalse((S.SPOOL / 'old').exists())
            with mock.patch.object(sys, 'argv', ['serve', 'token', 'create', '--name', 'ad', '--scope', 'admin', '--device', 'd1']), \
                    self.assertRaises(SystemExit) as e:
                S.main()
            self.assertIn('not pinned', str(e.exception))


class R2N10Text(unittest.TestCase):
    def test_option_words_as_text_and_dot_words(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            for argv in (['type', '--', '--force'], ['key', '--', '--solo'], ['tap-label', '--', '--device=d2']):
                self.assertIn(b.cli(d, argv)[0], (400, 403), argv)
            self.assertEqual(b.argvs(), [])
            self.assertEqual(b.cli(d, ['type', '--', '-x'])[0], 200)


class R2M1Exact(unittest.TestCase):
    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_composite_values_are_rebuilt_inside_the_area(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            self.assertEqual(b.cli(d, ['record', 'A=/etc/shadow'])[0], 200)
            self.assertEqual(b.argvs()[-1][-1], str(S.SPOOL / 'dr' / 'A=/etc/shadow'))
            self.assertEqual(b.cli(d, ['strip', 'k:/etc/shadow'])[0], 200)
            self.assertEqual(b.argvs()[-1][-1], str(S.SPOOL / 'dr' / 'k:/etc/shadow'))


class R2SyncCompression(unittest.TestCase):
    def test_bz2_and_xz_bodies_refused(self):
        import bz2
        import lzma
        with Box() as b:
            a = b.token('ad', ['admin'])
            plain = _tar(['a'], [('a', 'file', b'A')])
            for body in (bz2.compress(plain), lzma.compress(plain), gzip.compress(plain)):
                self.assertEqual(b.req('POST', '/v1/sync?tree=t', a, body)[0], 400)


class R2TableKinds(unittest.TestCase):
    """review 2 N13: the guard compares kinds (flag or value, two values), not only names"""
    def test_kinds_match_the_cli(self):
        import re
        calls = cli_calls()
        wrong = []
        for verb, (_, _, opts) in S.VERBS.items():
            for opt, kind in opts.items():
                c = calls.get((verb, opt))
                if c is None:
                    if not ahead(verb, opt):
                        wrong.append((verb, opt, 'missing'))
                    continue
                flag = bool(re.search(r"action='store_(true|false)'|action='count'", c))
                two = 'nargs=2' in c
                many = "action='append'" in c
                cond = "nargs='+'" in c
                if (kind == 'F') != flag or (kind == 'N2') != two or kind.endswith('+') != many or (kind == 'COND') != cond:
                    wrong.append((verb, opt, kind))
        self.assertEqual(wrong, [])


# ---------------------------------------------------------------------------------- third review (REVIEW-3-serve-remote-client.md)
class R3T2T3Room(unittest.TestCase):
    def test_mcp_record_refused_for_scoped_tokens(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            sid = mcp(b, d, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            st, ans, _ = mcp(b, d, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                    'params': {'name': 'record', 'arguments': {'seconds': 600, 'raw': True}}}, sid)
            self.assertTrue(ans['result']['isError'])
            time.sleep(0.3)
            self.assertFalse(any('mcp' in x and x['mcp'].get('method') == 'tools/call' for x in b.ran()))

    def test_cleanup_verbs_work_on_a_full_disk(self):
        with Box() as b, mock.patch.object(S, 'MIN_FREE', 1 << 62):   # the disk is "below the floor"
            d, i = b.token('dr', ['drive']), b.token('in', ['install'])
            for t, argv in ((d, ['down']), (d, ['tap', '1', '2']), (i, ['remove', 'App'])):
                self.assertEqual(b.cli(t, argv)[0], 200, argv)
            for t, argv in ((d, ['record', 'take']), (i, ['add', 'x.app', '--name', 'a1']), (i, ['push-file', 'App', 'x.bin', 'f1']),
                            (d, ['up', 'settings', '--doctor']), (d, ['screenshot', 'shot.png'])):
                self.assertEqual(b.cli(t, argv)[0], 507, argv)   # review 4 F1: writers keep the floor

    def test_one_tokens_trickle_does_not_block_another(self):
        with Box() as b:
            st = os.statvfs(S.SPOOL)
            free = st.f_bavail * st.f_frsize
            q = mock.patch.object(S, 'AREA_QUOTA', 1 << 40)
            f = mock.patch.object(S, 'MIN_FREE', free - (2 << 30) - (32 << 20))   # the review's case: 2 GiB + 32 MiB above the floor
            q.start(); f.start()
            self.addCleanup(q.stop); self.addCleanup(f.stop)
            i, d = b.token('in', ['install']), b.token('dr', ['drive'])
            s = socket.create_connection(('127.0.0.1', b.port))
            s.sendall(('POST /v1/upload?name=big HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nContent-Length: 2147483648\r\n\r\nA' % i).encode())
            time.sleep(0.5)
            try:
                self.assertEqual(b.cli(d, ['record', 'take'])[0], 200)
                self.assertEqual(b.cli(d, ['screenshot', '-'])[0], 200)
            finally:
                s.close()

    def test_repeated_value_option_refused(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            self.assertEqual(b.cli(d, ['record', 'take', '--max-mb', '0', '--max-mb', '2048', '--raw'])[0], 403)
            self.assertEqual(b.cli(d, ['tap', '1', '2', '--text', '--contains'])[0], 403)   # review 4: a value that is a flag

    def test_empty_uploads_cost_quota(self):
        with Box() as b, mock.patch.object(S, 'AREA_QUOTA', 64 << 10):
            i = b.token('in', ['install'])
            codes = [b.req('POST', '/v1/upload?name=e', i, b'')[0] for _ in range(20)]
            self.assertIn(507, codes)

    def test_add_count_is_capped(self):
        with Box() as b, mock.patch.object(S, 'ADD_MAX', 2, create=True):
            i = b.token('in', ['install', 'drive'])
            codes = [b.cli(i, ['add', 'x.app', '--name', 'a%d' % k])[0] for k in range(3)]
            self.assertEqual(codes, [200, 200, 507])
            # review 4 F2: --replace with a new name, overwriting a file in the area, and remove
            self.assertEqual(b.cli(i, ['add', 'x.app', '--name', 'r0', '--replace'])[0], 507)
            self.assertEqual(b.cli(i, ['add', 'x.app', '--name', 'a1', '--replace'])[0], 200)   # a listed name: a replace
            b.cli(i, ['screenshot', 'adds.json'])
            self.assertEqual(b.cli(i, ['add', 'x.app', '--name', 'a9'])[0], 507)
            self.assertEqual(b.cli(i, ['remove', 'a0'])[0], 200)
            self.assertEqual(b.cli(i, ['add', 'x.app', '--name', 'a9'])[0], 200)
            self.assertEqual(b.cli(i, ['add', 'x.app'])[0], 400)   # a name is needed to count it
            for f in (S.CONF / 'apps').iterdir():
                f.write_text('not json')
            self.assertEqual(b.cli(i, ['add', 'x.app', '--name', 'a1', '--replace'])[0], 507)   # unreadable = full


class R3L3Tree(unittest.TestCase):
    def test_revoke_kills_the_cli_process_tree(self):
        with Box() as b:
            t = b.token('dr', ['drive'])
            done = []
            th = threading.Thread(target=lambda: done.append(b.cli(t, ['type', 'spawn-child'])))
            th.start()
            end = time.time() + 5
            child = None
            while time.time() < end and child is None:
                child = next((x['child'] for x in b.ran() if 'child' in x), None)
                time.sleep(0.1)
            self.assertIsNotNone(child)
            S._save({})
            threading.Thread(target=S.revoker, daemon=True).start()
            end = time.time() + 12
            while time.time() < end:
                try:
                    os.kill(child, 0)
                except OSError:
                    break
                time.sleep(0.2)
            else:
                os.kill(child, 9)
                self.fail('the CLI child outlived revoke')


class R3Audit(unittest.TestCase):
    def test_start_line_and_no_replaced_rotation(self):
        with Box() as b, mock.patch.object(S, 'AUDIT_MAX', 300):
            d = b.token('dr', ['drive'])
            for _ in range(12):
                b.cli(d, ['status'])
            time.sleep(0.3)
            lines = [json.loads(l) for f in S.CONF.glob('audit*.jsonl') for l in f.read_text().splitlines()]
            self.assertEqual(sum(1 for l in lines if l.get('phase') == 'start'), 12)
            self.assertEqual(sum(1 for l in lines if l.get('phase') != 'start' and l['verb'] == 'status'), 12)


class R3L5Fullmatch(unittest.TestCase):
    def test_trailing_newline_refused(self):
        with Box() as b:
            i = b.token('in', ['install'])
            self.assertEqual(b.req('POST', '/v1/upload?name=a%0A', i, b'x')[0], 400)
            self.assertEqual(b.cli(i, ['apps'], device='d9\n')[0], 400)


class R3L7Args(unittest.TestCase):
    def test_unknown_mcp_arguments_refused(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            sid = mcp(b, d, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            st, ans, _ = mcp(b, d, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                    'params': {'name': 'up', 'arguments': {'app': 'settings', 'scale': 3}}}, sid)
            self.assertTrue(ans['result']['isError'])



class R4InstallGuard(unittest.TestCase):
    def test_install_tokens_need_the_experimental_flag(self):
        with Box() as b:
            with mock.patch.object(sys, 'argv', ['serve', 'token', 'create', '--name', 'in', '--scope', 'install']), \
                    self.assertRaises(SystemExit) as e:
                S.main()
            self.assertIn('--i-know-install-is-experimental', str(e.exception))
            with mock.patch.object(sys, 'argv', ['serve', 'token', 'create', '--name', 'in', '--scope', 'install',
                                                 '--i-know-install-is-experimental']), mock.patch('builtins.print') as pr:
                S.main()
            self.assertTrue(pr.called)
            with mock.patch.object(sys, 'argv', ['serve', 'token', 'create', '--name', 'dr', '--scope', 'drive']), \
                    mock.patch('builtins.print'):
                S.main()



# ------------------------------------------------------------------------------------ fourth review (REVIEW-4-serve.md)
class R4Room(unittest.TestCase):
    def test_upload_does_not_walk_per_receive(self):
        with Box() as b:
            i = b.token('in', ['install'])
            calls = []
            real = S.area_bytes
            with mock.patch.object(S, 'area_bytes', lambda d: calls.append(d) or real(d)):
                self.assertEqual(b.req('POST', '/v1/upload?name=x', i, b'A' * (5 << 20))[0], 200)
            self.assertLessEqual(len(calls), 2)

    def test_floor_counts_reservations_in_flight(self):
        with Box() as b:
            st = os.statvfs(S.SPOOL)
            free = st.f_bavail * st.f_frsize
            with mock.patch.object(S, 'MIN_FREE', free - (3 << 30)), mock.patch.object(S, 'AREA_QUOTA', 1 << 40):
                a, c = {'name': 'a'}, {'name': 'c'}
                with S.room(a, 2 << 30):
                    with self.assertRaises(S.Refused):
                        S.room(c, 2 << 30)
                with S.room(c, 2 << 30):
                    pass

    def test_upload_deadline(self):
        with Box() as b, mock.patch.object(S, 'UPLOAD_BASE_S', 0.5, create=True):
            i = b.token('in', ['install'])
            s = socket.create_connection(('127.0.0.1', b.port), timeout=10)
            s.sendall(('POST /v1/upload?name=slow HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nContent-Length: 1000\r\n\r\nA' % i).encode())
            time.sleep(1.2)
            try:
                s.sendall(b'B')
            except OSError:
                pass
            out = s.recv(200)
            s.close()
            self.assertIn(b' 408 ', out.split(b'\r\n')[0])
            self.assertFalse(list((S.SPOOL / 'in' / 'up').glob('*/slow')))

    def test_mcp_output_below_the_floor(self):
        with Box() as b, mock.patch.object(S, 'MIN_FREE', 1 << 62):
            d = b.token('dr', ['drive'])
            sid = mcp(b, d, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            st, ans, _ = mcp(b, d, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'report', 'arguments': {}}}, sid)
            self.assertTrue(ans['result']['isError'])
            self.assertIn('space', ans['result']['content'][0]['text'])


class R4Leftovers(unittest.TestCase):
    def test_devices_answer_is_small(self):
        with Box() as b:
            p = b.token('p', ['drive'], ['d1'])
            got = json.loads(S.base64.b64decode(b.cli(p, ['devices'])[1]['stdout_b64']))
            self.assertEqual(set(got), {'ok', 'devices'})

    def test_output_cap(self):
        with Box() as b, mock.patch.object(S, 'MAX_OUTPUT', 1000):
            d = b.token('dr', ['drive'])
            st, r, _ = b.cli(d, ['type', 'bigout'])
            self.assertEqual(r['rc'], 125)

    def test_revoke_lists_what_it_could_not_remove(self):
        with Box() as b, tempfile.TemporaryDirectory() as d, mock.patch.object(S, 'mcp_out_roots', lambda: [Path(d)]):
            b.token('old', ['drive'])
            take = Path(d) / (tid('old') + '-rec')
            take.mkdir(); (take / 'f').write_text('x')
            os.chmod(take, 0o500)
            try:
                with mock.patch.object(sys, 'argv', ['serve', 'token', 'revoke', 'old']), mock.patch('builtins.print') as pr:
                    S.main()
                out = json.loads(pr.call_args[0][0])
                self.assertFalse(out['ok'])
                self.assertIn(str(take), out['left'])
                with mock.patch.object(sys, 'argv', ['serve', 'token', 'create', '--name', 'old', '--scope', 'drive']), \
                        self.assertRaises(SystemExit):
                    S.main()
            finally:
                os.chmod(take, 0o700)

    def test_mcp_session_close_ends_its_children(self):
        with Box() as b:
            d = b.token('dr', ['drive'])
            sid = mcp(b, d, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            time.sleep(0.5)
            child = next(x['mcpchild'] for x in b.ran() if 'mcpchild' in x)
            b.req('DELETE', '/mcp', d, None, {'Mcp-Session-Id': sid})
            end = time.time() + 5
            while time.time() < end:
                try:
                    os.kill(child, 0)
                except OSError:
                    break
                time.sleep(0.1)
            else:
                os.kill(child, 9)
                self.fail('the MCP session\'s child outlived the session')

    def test_half_sent_headers_hit_the_deadline(self):
        with Box() as b, mock.patch.object(S, 'HEADER_S', 1, create=True):
            socks = [socket.create_connection(('127.0.0.1', b.port), timeout=5) for _ in range(3)]
            for s in socks:
                s.sendall(b'GET /v1/health HTTP/1.1\r\nHost: x\r\n')
            t0 = time.time()
            for s in socks:
                self.assertEqual(s.recv(10), b'')
                s.close()
            self.assertLess(time.time() - t0, 4)   # by the deadline (3 sockets cannot trigger eviction)


if __name__ == '__main__':
    unittest.main()


# ------------------------------------------------------------------------- tooling verbs in VERBS (lab 4 t96; #695 #697 #700 #701 #711
# #714 tooling, #685 #703 #706 lab 5). Each test fails on 9ab2c887 (#722) except the admin-only guard, which pins what stays out.
def out_of(ans):
    return json.loads(S.base64.b64decode(ans['stdout_b64']).decode().strip().split('\n')[-1])


def tool_call(b, t, sid, n, name, args):
    return mcp(b, t, {'jsonrpc': '2.0', 'id': n, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}, sid)[1]


def tooling_mcp():
    """serve's MCP table with the tooling tools: this tree's, or FROSTLINE_SERVE_TEST_TREE's (None: neither has them)"""
    if TREE:
        saved, sys.argv = sys.argv, ['frostline-mcp']
        try:
            sp = importlib.util.spec_from_file_location('frostline_mcp_tree', Path(TREE) / 'canon/stack/tools/frostline_mcp.py')
            m = importlib.util.module_from_spec(sp)
            sp.loader.exec_module(m)
        finally:
            sys.argv = saved
        return m
    m = S.mcp_module()
    return m if any(t[0] == 'look' for t in m.TOOLS) else None


class ToolingVerbs(unittest.TestCase):
    def test_drive_runs_the_new_verbs_with_kinds(self):
        with Box() as b:
            t = b.token('p', ['drive'], ['d1'])
            area = str(S.SPOOL / 'p')
            for argv in (['ps'], ['stats', '--seconds', '5'], ['look', '--labels', '10'], ['look', '--all-labels'], ['wait', '--for', 'ready', '--timeout', '30'],
                         ['wait', '--for', 'file', 'out/done.json'],
                         ['expect', '--visible', 'Done', '--visible', 'Saved', '--gone', 'Loading', '--timeout', 'wall:5', '--step', 's1'],
                         ['tap', '1', '2', '--expect-visible', 'A', '--expect-visible', 'B', '--expect-change', '--step', 'open'],
                         ['type', 'hi', '--expect-gone', 'Empty'], ['back', '--expect-navigated'], ['appearance', 'dark', '--wait', '3']):
                st, ans, _ = b.cli(t, argv)
                self.assertEqual((st, ans.get('rc')), (200, 0), (argv, ans))
            got = [a[3:] for a in b.argvs() if a[:3] == ['frostline', '--device', 'd1']]
            look = next(a for a in got if a[0] == 'look')
            self.assertTrue(look[-1].startswith(area + '/out/look-') and look[-1].endswith('.png'), look)   # fetchable by the token
            self.assertIn(['wait', '--timeout=30', '--for', 'ready'], got)
            self.assertIn(['wait', '--for', 'file', area + '/out/done.json'], got)
            ex = next(a for a in got if a[0] == 'expect')
            self.assertEqual([x for x in ex if x.startswith('--visible=')], ['--visible=Done', '--visible=Saved'])
            tap = next(a for a in got if a[0] == 'tap')
            self.assertEqual(tap[-2:], ['1', '2'])
            self.assertIn('--expect-change', tap)

    def test_new_verbs_refuse_values_outside_their_kinds(self):
        with Box() as b:
            t = b.token('p', ['drive'], ['d1'])
            for argv in (['stats', '--seconds', '100000'], ['wait', '--for', 'shell'], ['wait', '--for', 'file', '/etc/passwd'],
                         ['wait', '--for', 'run-done', '../../x'], ['wait'], ['wait', '--for', 'ready', 'extra'],
                         ['look', '/etc/cron.d/x.png'], ['look', '--labels', '5000'], ['run', 'show', '/var/tmp/x'],
                         ['run', 'list', 'r1-d1'], ['run', 'rm'], ['expect', '--step', 'a/b'], ['logs', '--run', '/abs/run'],
                         ['stats', '--seconds', '5', '--seconds', '6'], ['tap', '1', '2', '--expect-timeout', '../x'],
                         ['appearance', 'dark/x'], ['appearance', 'dark', 'light']):
                st, ans, _ = b.cli(t, argv)
                self.assertEqual(st, 403, (argv, ans))
            self.assertEqual(b.argvs(), [])

    def test_runs_are_the_devices_own(self):
        with Box() as b:
            t = b.token('p', ['drive'], ['d1'])
            (b.runs / '.last-d1').write_text('r1-d1')
            ok = (['run', 'show', 'r1-d1'], ['run', 'show'], ['logs', '--run', 'r1-d1', '--native'], ['logs', '--service', 'notifyd'],
                  ['logs', '--run', 'last'], ['wait', '--for', 'run-done', 'r1-d1'])
            for argv in ok:
                st, ans, _ = b.cli(t, argv)
                self.assertEqual(st, 200, (argv, ans))
            main = [a[3:] for a in b.argvs() if '--json' not in a]
            self.assertEqual(main, [['run', 'show', 'r1-d1'], ['run', 'show', 'r1-d1'], ['logs', '--native', '--run=r1-d1'],
                                    ['logs', '--service=notifyd', '--run=r1-d1'], ['logs', '--run=r1-d1'],
                                    ['wait', '--for', 'run-done', 'r1-d1']])   # every read pinned to the run by name
            n = len(b.argvs())
            (b.runs / '.last-d1').unlink()   # no last run of d1: the CLI falls back to the newest record (not d1's)
            for argv in (['run', 'show', 'r2-d2'], ['run', 'show', 'r3-nodev'], ['run', 'show', 'r4-default'], ['run', 'show'],
                         ['logs', '--run', 'r2-d2'], ['logs', '--launcher'], ['wait', '--for', 'run-done', 'r2-d2'],
                         ['run', 'show', 'nosuch']):
                st, ans, _ = b.cli(t, argv)
                self.assertIn(st, (403, 404), (argv, ans))
            self.assertTrue(all('--json' in a for a in b.argvs()[n:]), b.argvs()[n:])   # only the checks ran
            a = b.token('a', ['admin'])
            self.assertEqual(b.cli(a, ['run', 'show', 'r2-d2'])[0], 200)   # admin reads any run

    def test_ps_and_run_list_show_only_the_devices_own(self):
        with Box() as b:
            t = b.token('p', ['drive'], ['d1'])
            ps = out_of(b.cli(t, ['ps'])[1])
            self.assertEqual([d['device'] for d in ps['devices']], ['d1'])
            self.assertEqual((ps['leftover'], ps['live']), ([], 1))
            st, ans, _ = b.cli(t, ['run', 'list', '--limit', '5'])
            self.assertEqual([r['run'] for r in out_of(ans)['runs']], ['r1-d1'])
            self.assertIn(['frostline', '--device', 'd1', 'run', '--limit=%d' % S.RUN_LIST_SCAN, 'list'], b.argvs())
            u = b.token('u', ['drive'])   # not pinned: the runs of the device it names (here the default device)
            self.assertEqual([r['run'] for r in out_of(b.cli(u, ['run', 'list'])[1])['runs']], ['r4-default'])
            a = b.token('a', ['admin'])
            self.assertEqual(len(out_of(b.cli(a, ['ps'])[1])['devices']), 2)

    def test_admin_only_tooling_verbs_stay_admin(self):
        # a guard, not fail-first: these were refused before too (not in VERBS); it keeps them out as the table grows
        with Box() as b:
            d, i = b.token('dr', ['drive'], ['d1']), b.token('in', ['install'])
            for t in (d, i):
                for argv in (['gc'], ['gc', '--dry-run'], ['gc', '--yes'], ['down', '--all'], ['down', '--all', '--wait'],
                             ['capture', 'clip', '--app', 'A', '--flow', 'f.yaml'], ['flow', 'f.yaml'], ['ps'] if t == i else ['gc']):
                    self.assertEqual(b.cli(t, argv)[0], 403, argv)
            self.assertEqual(b.argvs(), [])
            a = b.token('a', ['admin'])
            self.assertEqual(b.cli(a, ['gc', '--yes'])[0], 200)
            self.assertEqual(b.cli(a, ['down', '--all', '--wait'])[0], 200)

    def test_mcp_tooling_tools(self):
        m = tooling_mcp()
        if m is None:
            self.skipTest('this tree\'s MCP server has no tooling tools yet: FROSTLINE_SERVE_TEST_TREE=<tooling checkout>')
        with Box() as b, mock.patch.object(S, '_MCPMOD', [m]):
            t = b.token('p', ['drive'], ['d1'])
            (b.runs / '.last-d1').write_text('r1-d1')
            sid = mcp(b, t, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})[2]['Mcp-Session-Id']
            for n, (name, args) in enumerate((('look', {'labels': 5}), ('stats', {'seconds': 3}), ('wait', {'condition': 'ready'}),
                                              ('expect', {'visible': ['A', 'B'], 'step': 's'}), ('run_show', {}),
                                              ('run_show', {'run': 'r1-d1'}), ('logs', {'source': 'native', 'run': 'last'})), 10):
                self.assertFalse(tool_call(b, t, sid, n, name, args)['result'].get('isError'), name)
            ps = json.loads(tool_call(b, t, sid, 30, 'ps', {})['result']['content'][0]['text'])
            self.assertEqual([d['device'] for d in ps['devices']], ['d1'])
            rl = json.loads(tool_call(b, t, sid, 31, 'run_list', {'limit': 3})['result']['content'][0]['text'])
            self.assertEqual([r['run'] for r in rl['runs']], ['r1-d1'])
            for n, (name, args) in enumerate((('gc_plan', {}), ('down_all', {}), ('run_show', {'run': 'r2-d2'}),
                                              ('wait', {'condition': 'run-done', 'arg': 'r2-d2'}), ('logs', {'run': 'r2-d2'}),
                                              ('wait', {'condition': 'file', 'arg': '/etc/passwd'}), ('stats', {'seconds': 9999})), 40):
                self.assertTrue(tool_call(b, t, sid, n, name, args)['result'].get('isError'), name)
            time.sleep(0.3)
            calls = {}
            for x in b.ran():
                if 'mcp' in x and x['mcp'].get('method') == 'tools/call':
                    calls.setdefault(x['mcp']['params']['name'], []).append(x['mcp']['params']['arguments'])
            self.assertEqual(sorted(calls), ['expect', 'logs', 'look', 'ps', 'run_list', 'run_show', 'stats', 'wait'])
            self.assertEqual([c.get('run') for c in calls['run_show']], ['r1-d1', 'r1-d1'])   # last pinned by name
            self.assertEqual(calls['logs'][0]['run'], 'r1-d1')
            self.assertEqual(calls['run_list'][0]['limit'], S.RUN_LIST_SCAN)
