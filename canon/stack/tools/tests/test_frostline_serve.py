"""lab 4: frostline serve, after the security review. Every test runs a real serve on
a loopback socket with a fake `frostline`/`flb` on PATH that logs the argv it got (and, for `frostline mcp`, every MCP message).
The review's exploit inputs are the test inputs; each test fails on the serve before the fix (head 9d9aa591).
Run: python3 -m unittest discover -s canon/stack/tools/tests -p test_frostline_serve.py"""
import base64
import gzip
import hashlib
import http.client
import importlib.machinery
import importlib.util
import io
import json
import lzma
import os
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from _scratch import scratch_dir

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
    note({'mcp_policy': json.loads(os.environ['FROSTLINE_MCP_RUN_AUTH'])})
    note({'mcpchild': subprocess.Popen(['sleep', '300']).pid})
    for line in sys.stdin:
        m = json.loads(line)
        note({'mcp': m})
        if 'id' in m:
            name = (m.get('params') or {}).get('name')
            text = PS if name == 'ps' else runlist() if name == 'run_list' else 'ran'
            print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'content': [{'type': 'text', 'text': text}]}}), flush=True)
    sys.exit(0)
if 'forward' in argv and 'agent' in argv:
    while data := sys.stdin.buffer.read1(65536):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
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
if argv[-2:] == ['screenshot', '-']:
    sys.stdout.buffer.write(bytes.fromhex('89504e470d0a1a0a') + b'fake png body'); sys.stdout.flush(); sys.exit(0)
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
                        mock.patch.object(S, 'MCP_SESSIONS', {}), mock.patch.object(S, 'RES', {}, create=True)]
        for p in self.patches:
            p.start()
        (d / 'spool').mkdir()   # (the pre-review serve made it only in main)
        self.runs = d / 'runs'   # run records: r1-d1 (device d1), r2-d2 (d2), r3-nodev (no session.json), r4-default (no device)
        for n, sess in (('r1-d1', {'device': 'd1'}), ('r2-d2', {'device': 'd2'}), ('r3-nodev', None), ('r4-default', {'run': 'x'})):
            (self.runs / n).mkdir(parents=True)
            if sess is not None:
                (self.runs / n / 'session.json').write_text(json.dumps(sess))
        self.toks = {}
        self.before = set(threading.enumerate())
        self.srv = getattr(S, 'Server', S.ThreadingHTTPServer)(('127.0.0.1', 0), S.H)   # (the pre-review serve had no Server)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]
        return self

    def __exit__(self, *a):
        self.srv.shutdown(); self.srv.server_close()
        for s in list(S.MCP_SESSIONS.values()):
            s.close()
        self.wait_for_handlers()
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()

    def wait_for_handlers(self, bound: float = 10.0) -> None:
        """The serve's handler threads are daemons, so server_close() does not wait for them, and the audit line is written
        after the response is sent: a handler that is slow under load would recreate the temp folder (audit makes CONF with
        parents) after cleanup removed it (a leftover entry in the check, 2026-11-25). Wait, bounded, for the ones this box
        started, while the patches still point at its folder."""
        end = time.monotonic() + bound
        for t in [t for t in threading.enumerate() if t not in self.before and 'process_request_thread' in t.name]:
            t.join(max(0.0, end - time.monotonic()))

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
    @unittest.skipUnless(os.getenv('FROSTLINE_TEST_GORU'), 'requires a built frostline-goru worker')
    def test_typed_execute_keeps_the_http_token_scope_and_device(self) -> None:
        import frostline_code_mode as code
        import frostline_run as RUN
        from frostline_serve import McpSession

        calls = []
        with Box() as box:
            root = Path(box.td.name)

            def send(session: McpSession, msg: dict[str, Any], **_: object) -> dict[str, Any] | None:
                def cli(argv: list[str], _run_id: str) -> dict[str, bool]:
                    calls.append(argv)
                    return {'ok': True, 'frozen': False}

                # a fake `frostline mcp` child (the Go front): execute runs the script on the session's device under its token
                if msg.get('method') != 'tools/call':
                    return {'jsonrpc': '2.0', 'id': msg.get('id'), 'result': {}}
                args = msg['params']['arguments']
                result = RUN.run_script(
                    args['script'], cli, device=args.get('device') or session.device, token_policy=session.rec, journal=False,
                    policy_file=root / 'policy', goru_bin=os.environ['FROSTLINE_TEST_GORU'],
                )
                return {'jsonrpc': '2.0', 'id': msg['id'],
                        'result': {'content': [{'type': 'text', 'text': json.dumps(result)}], 'isError': not result['ok']}}

            with mock.patch.object(S.McpSession, 'send', send), mock.patch.object(RUN, 'artifact_root', return_value=root):
                token = box.token('typed', ['drive'], ['d1'])
                _, _, header = mcp(box, token, {'id': 1, 'method': 'initialize'})
                sid = header['Mcp-Session-Id']
                _, answer, _ = mcp(box, token, {'id': 2, 'method': 'tools/call', 'params': {
                    'name': 'execute', 'arguments': {'script': """
                        const frame = d.frame.status();
                        let denied;
                        try { d.device.trustAddRoot({certificate: "input/root.pem"}); } catch (e) { denied = {error: e.code}; }
                        return {frame: {ok: frame.ok, frozen: frame.frozen}, denied, found: search({namespace: "frame"})};
                    """},
                }}, sid)
                receipt = json.loads(answer['result']['content'][0]['text'])
                self.assertTrue(receipt['ok'], receipt)
                result = json.loads(receipt['stdout'])
                self.assertEqual(result['frame'], {'ok': True, 'frozen': False})
                self.assertEqual(result['denied']['error'], 'scope')
                self.assertEqual(result['found'], code.search({'namespace': 'frame'}))
                self.assertEqual(calls, [['--json', '--device', 'd1', 'frame', 'status']])

    def test_tools_call_without_id_is_refused_and_audited(self):
        with Box() as b:
            t = b.token('p', ['drive'], ['d1'])
            st, _, h = mcp(b, t, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            sid = h['Mcp-Session-Id']
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'method': 'tools/call',
                                    'params': {'name': 'execute', 'arguments': {'script': 'console.log(d.status())', 'device': 'd2'}}}, sid)
            self.assertEqual(st, 400)
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                    'params': {'name': 'execute', 'arguments': {'script': 'console.log(d.status())', 'device': 'd2'}}}, sid)
            self.assertTrue(ans['result']['isError'])
            self.assertEqual(json.loads(ans['result']['content'][0]['text'])['error'], 'device')
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
                                    'params': {'name': 'execute', 'arguments': {'script': 'console.log(d.status())'}}}, sid)
            self.assertEqual(ans['result']['content'][0]['text'], 'ran')
            st, ans, _ = mcp(b, t, {'jsonrpc': '2.0', 'id': 3, 'method': 'resources/read', 'params': {}}, sid)
            self.assertEqual(st, 200)
            st, _, _ = mcp(b, t, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, sid)
            self.assertEqual(st, 202)
            time.sleep(0.3)
            sent = [x['mcp'] for x in b.ran() if 'mcp' in x]
            self.assertEqual([m.get('method') for m in sent], ['initialize', 'tools/call', 'resources/read', 'notifications/initialized'])
            self.assertEqual(sent[1]['params']['arguments']['device'], 'd1')
            policy, = [row['mcp_policy'] for row in b.ran() if 'mcp_policy' in row]
            self.assertEqual({key: policy[key] for key in ('uid', 'scopes', 'devices')},
                         {'uid': os.getuid(), 'scopes': ['drive'], 'devices': ['d1']})
            self.assertEqual(policy['name'], 'p')
            self.assertRegex(policy['hash'], r'^[a-f0-9]{64}$')
            verbs = [a['verb'] for a in b.audit()]
            self.assertIn('mcp:tools/call', verbs)
            self.assertIn('mcp:execute', verbs)



DRIVE_VERBS = ['up', 'down', 'relaunch', 'tap', 'double-tap', 'swipe', 'pinch', 'multitouch', 'hold', 'type', 'key', 'back',
               'snapshot', 'rotate', 'screenshot', 'record', 'watch', 'ui-tree', 'find', 'tap-label', 'wait-for', 'wait-stable',
               'ocr', 'status', 'devices', 'logs', 'motion', 'strip', 'report', 'doctor', 'audio', 'apps', 'version',
               'ps', 'look', 'stats', 'wait', 'expect', 'run', 'appearance', 'posture', 'open-url']
INSTALL_VERBS = ['add', 'remove', 'push-file', 'data']

# The table is checked against this tree's CLI. Verbs and options whose CLI PR has not reached this tree yet (the tooling stack
# #695-#714, lab 5 #685 #703) are skipped while missing here; FROSTLINE_SERVE_TEST_TREE=<a checkout with them> checks them all.
TREE = os.environ.get('FROSTLINE_SERVE_TEST_TREE')
AHEAD_VERBS = {'ps', 'look', 'stats', 'wait', 'expect', 'run', 'appearance'}
from frostline_serve_policy import _EXPECT_OPTS, EXPECT_ACTIONS, SETTLE_ACTIONS  # noqa: E402 - fixture loads the tools directory

AHEAD_OPTS = {('logs', o) for o in ('--run', '--service', '--launcher', '--all')} | {('swipe', '--curve'), ('swipe', '--no-kick'),
              ('wait-stable', '--whole'), ('up', '--framestats'), ('ui-tree', '--text')} | \
    {(v, o) for v in EXPECT_ACTIONS for o in _EXPECT_OPTS} | \
    {(v, o) for v in SETTLE_ACTIONS for o in ('--no-wait', '--settle-timeout', '--strict')}


def ahead(verb, opt):
    return not TREE and (verb in AHEAD_VERBS or (verb, opt) in AHEAD_OPTS)


def cli_calls():
    """Inspect options on the same argparse actions the real CLI uses."""
    tools = Path(TREE) / 'canon/stack/tools' if TREE else TOOLS
    probe = """import argparse, json, sys
sys.path.insert(0, sys.argv[1])
import frostline_core
parser = frostline_core.parser()
subparsers = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
rows = []
for verb, command in subparsers.choices.items():
    for action in command._actions:
        if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction, argparse._CountAction)):
            kind = 'store_true'
        elif isinstance(action, argparse._AppendAction) or type(action).__name__ == '_OrderedArg':
            kind = 'append'
        else:
            kind = 'store'
        rows.extend((verb, opt, f'action={kind!r}, nargs={action.nargs!r}')
                    for opt in action.option_strings)
print(json.dumps(rows))
"""
    with tempfile.TemporaryDirectory() as state:
        env = dict(os.environ, FROSTLINE_HOME=str(tools.parent), FROSTLINE_STATE=state)
        data = subprocess.check_output([sys.executable, '-B', '-c', probe, str(tools)], env=env)
    return {(verb, option): kind for verb, option, kind in json.loads(data)}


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
            self.assertEqual(b.cli(t, ['flb', 'run', '--device=d9', 'x'])[0], 410)
            self.assertEqual(b.cli(t, ['flb', 'build', 'x'])[0], 410)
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

    def test_artifact_payloads_are_private_to_the_bounded_route(self):
        with Box() as b:
            token = b.token('alice', ['drive'], ['d1'])
            root = S.area({'name': 'alice'})
            path = root / 'out' / S.ART.WORKSPACE / 'take'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'PRIVATE-CODE-OUTPUT')
            item = S.ART.publish(root, path, 'take', 'r-1')
            payload = root / 'out' / S.ART.DIRECTORY / item['id'] / 'data'
            for private in (path, payload):
                self.assertEqual(b.req('GET', '/v1/files?path=' + str(private), token)[0], 403)
            self.assertNotIn(b'PRIVATE-CODE-OUTPUT', b.req('GET', '/v1/files?path=out', token)[1])

    def test_cli_artifact_ranges_bind_the_authenticated_token(self):
        with Box() as b:
            alice = b.token('member-alice', ['drive'], ['d1'])
            bob = b.token('member-bob', ['drive'], ['d1'])
            root = S.area({'name': 'member-alice'})
            path = root / 'out' / S.ART.WORKSPACE / 'shot.png'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'first_second')
            item = S.ART.publish(root, path, 'screenshot', 'r-1')

            def installed(rec, argv, data, timeout, cwd, *, env):
                policy = json.loads(env[S.MCP_AUTH_ENV])
                self.assertEqual(policy['name'], rec['name'])
                self.assertEqual(policy['hash'], rec['hash'])
                self.assertEqual(argv[:3], ['frostline', '--json', 'artifacts'])
                response = S.ART.cli(cwd, argv[3:])
                return (0 if response['ok'] else 2), json.dumps(response).encode(), b''

            with mock.patch.object(S, 'run_cli', side_effect=installed):
                command = ['artifacts', 'read', item['id'], '--offset=6', '--length=3']
                def read(token: str) -> dict[str, Any]:
                    return json.loads(S.base64.b64decode(b.cli(token, command)[1]['stdout_b64']))
                self.assertEqual(S.base64.b64decode(read(alice)['data_b64']), b'sec')
                self.assertEqual(read(bob)['error'], 'not-found')

    def test_spool_is_not_the_clients_folder(self):
        src = (TOOLS / 'frostline_serve.py').read_text()
        self.assertNotIn("'.frostline-remote'", src.split("SPOOL = ")[1].split('\n')[0])


class AppDeltaRoutes(unittest.TestCase):
    def test_delta_assembles_verified_files_and_keeps_tokens_separate(self) -> None:
        endpoint = '/v1/app-delta'
        blob = b'file contents'
        digest = hashlib.sha256(blob).hexdigest()
        rows = {'binary': [digest, len(blob), 0o755], 'folder/resource': [digest, len(blob), 0o644]}

        def payload(sent: list[str], contents: bytes) -> bytes:
            return json.dumps({'name': 'Demo.app', 'files': rows, 'sent': sent}).encode() + b'\n' + contents

        with Box() as box:
            installer = box.token('installer', ['install'])
            other = box.token('other', ['install'])
            driver = box.token('driver', ['drive'])
            self.assertEqual(box.req('POST', endpoint, driver, rows)[0], 403)
            self.assertEqual(box.req('POST', endpoint, installer, rows)[1]['missing'], [digest])
            self.assertEqual(box.req('PUT', endpoint, installer, payload([], b''))[0], 409)
            self.assertEqual(box.req('PUT', endpoint, installer, payload([digest], b'x' * len(blob)))[0], 400)
            status, result, _ = box.req('PUT', endpoint, installer, payload([digest], blob))
            self.assertEqual(status, 200)
            with tarfile.open(result['path']) as archive:
                resource = archive.extractfile('Demo.app/folder/resource')
                assert resource is not None
                with resource:
                    self.assertEqual(resource.read(), blob)
                self.assertEqual(archive.getmember('Demo.app/binary').mode, 0o755)
            self.assertEqual(box.req('POST', endpoint, installer, rows)[1]['missing'], [])
            self.assertEqual(box.req('POST', endpoint, other, rows)[1]['missing'], [digest])
            self.assertEqual(box.req('PUT', endpoint, installer, payload([], b''))[0], 200)

    @unittest.skipUnless(shutil.which('zstd'), 'zstd is unavailable')
    def test_delta_compresses_and_patches_with_a_token_private_base(self) -> None:
        endpoint = '/v1/app-delta'
        base = (b'base data' * 10000) + b'old'
        target = base[:-3] + b'new'
        base_hash = hashlib.sha256(base).hexdigest()
        target_hash = hashlib.sha256(target).hexdigest()

        def put(box: Box, token: str, digest: str, expanded_size: int, entry: list[Any], frame: bytes) -> tuple[int, dict[str, Any], dict[str, str]]:
            rows = {'resource': [digest, expanded_size, 0o644]}
            header = {'name': 'Demo.app', 'files': rows, 'sent': [entry]}
            return box.req('PUT', endpoint, token, json.dumps(header).encode() + b'\n' + frame)

        with tempfile.TemporaryDirectory() as temp, Box() as box:
            reference = Path(temp) / 'reference'
            reference.write_bytes(base)
            target_path = reference.with_name('target')
            target_path.write_bytes(target)
            patch = subprocess.check_output(['zstd', '-qc', f'--patch-from={reference}', str(target_path)], stderr=subprocess.DEVNULL)
            compressed = subprocess.check_output(['zstd', '-qc'], input=base)
            header = [target_hash, len(patch), base_hash, len(base)]
            a = box.token('first', ['install'])
            b = box.token('second', ['install'])
            with mock.patch.object(S, 'delta_decoder', wraps=S.delta_decoder) as decoder:
                status, result, _ = put(box, a, base_hash, len(base), [base_hash, len(compressed)], compressed)
                self.assertEqual(status, 200, result)
                decoder.assert_called_once()
            self.assertEqual(put(box, b, target_hash, len(target), header, patch)[0], 409)
            wrong_digest = hashlib.sha256(b'different resource').hexdigest()
            wrong_entry = [wrong_digest, len(patch), base_hash, len(base)]
            self.assertEqual(put(box, a, wrong_digest, len(target), wrong_entry, patch)[0], 400)
            status, result, _ = put(box, a, target_hash, len(target), header, patch)
            self.assertEqual(status, 200)
            with tarfile.open(result['path']) as archive:
                stream = archive.extractfile('Demo.app/resource')
                assert stream is not None
                with stream:
                    self.assertEqual(stream.read(), target)

    def test_delta_rejects_foreign_and_concatenated_frames_before_spawning(self) -> None:
        fixture = b'a'
        digest = hashlib.sha256(fixture).hexdigest()
        frame = bytes.fromhex('28b52ffd0000090000') + fixture
        xz = lzma.compress(fixture)
        with Box() as box, mock.patch.object(S, 'delta_decoder') as decoder, mock.patch.object(S.shutil, 'which', return_value='zstd'):
            token = box.token('decoder', ['install'])
            for body in (xz, frame + xz, frame + frame):
                header = {'name': 'Demo.app', 'files': {'resource': [digest, 1, 0o644]}, 'sent': [[digest, len(body)]]}
                status, _, _ = box.req('PUT', '/v1/app-delta', token, json.dumps(header).encode() + b'\n' + body)
                self.assertEqual(status, 400)
            decoder.assert_not_called()

    def test_revoke_terminates_registered_delta_decoder(self) -> None:
        token_hash = 'decoder-test-hash'
        with mock.patch.object(S, 'valid_hashes', return_value={token_hash}):
            with S.delta_decoder({'hash': token_hash}, [sys.executable, '-c', 'import time; time.sleep(60)']) as child:
                self.assertIn(child, S.RES[token_hash]['children'])
                S.revoke_resources(set(S.RES) - {token_hash})
                self.assertNotEqual(child.wait(timeout=5), 0)
        self.assertNotIn(token_hash, S.RES)

    def test_old_archive_cache_routes_are_gone(self) -> None:
        with Box() as box:
            token = box.token('installer', ['install'])
            self.assertEqual(box.req('GET', '/v1/builds', token)[0], 404)
            self.assertEqual(box.req('PUT', '/v1/builds/' + 'a' * 64, token, b'content')[0], 404)

    def test_delta_deletes_staging_archive_when_response_disconnects(self) -> None:
        from frostline_app_blobs import BlobStore

        with tempfile.TemporaryDirectory() as temp, mock.patch.object(S, 'area', return_value=Path(temp)):
            handler = object.__new__(S.H)
            handler.rfile = io.BytesIO()
            archive = Path(temp) / 'up' / 'request' / 'delta.tar'
            archive.parent.mkdir(parents=True)
            digest = hashlib.sha256(b'file').hexdigest()
            header = json.dumps({'name': 'Demo.app', 'files': {'file': [digest, 4, 0o644]}, 'sent': [digest]}).encode() + b'\n'
            archive.write_bytes(header + b'file')
            with mock.patch.object(handler, 'receive_upload', return_value=archive), mock.patch.object(
                handler, 'send_json', side_effect=BrokenPipeError
            ), mock.patch.object(S, 'room'), mock.patch.object(S, '_maybe_sweep_uploads'):
                with self.assertRaises(BrokenPipeError):
                    handler.app_delta({'name': 'token', 'scopes': ['admin']}, 'PUT', archive.stat().st_size)
            self.assertFalse(archive.parent.exists())
            store = BlobStore(Path(temp) / '.app-blobs')
            self.assertEqual(store.missing({digest: 4}), [])

    def test_concurrent_push_is_busy_and_cannot_install_before_lock(self) -> None:
        first_entered, release = threading.Event(), threading.Event()
        with Box() as box:
            token = box.token('push', ['admin'])
            folder = S.SPOOL / 'push' / 'up' / 'app'
            folder.mkdir(parents=True)
            source = folder / 'assembled.tar'
            source.touch()
            body = {'name': 'Demo', 'source': str(source), 'device': 'd1'}

            def update(_self: object, rec: dict[str, Any], device: str, path: str, name: str) -> tuple[int, bytes, bytes]:
                first_entered.set()
                release.wait(5)
                return 0, b'{}', b''

            with mock.patch.object(S.H, 'install_and_restart', autospec=True, side_effect=update) as run:
                thread = threading.Thread(target=box.req, args=('POST', '/v1/app-push', token, body))
                thread.start()
                try:
                    self.assertTrue(first_entered.wait(4))
                    status, result, _ = box.req('POST', '/v1/app-push', token, body)
                    self.assertEqual((status, result['error']), (409, 'busy'))
                    self.assertEqual(run.call_count, 1)
                finally:
                    release.set()
                    thread.join(5)

    def test_push_audit_records_outer_route_after_relaunch(self) -> None:
        with Box() as box:
            token = box.token('push', ['admin'])
            folder = S.SPOOL / 'push' / 'up' / 'app'
            folder.mkdir(parents=True)
            source = folder / 'assembled.tar'
            source.touch()

            def update(handler: S.H, rec: dict[str, Any], device: str, path: str, name: str) -> tuple[int, bytes, bytes]:
                handler._verb = 'relaunch'
                return 0, b'{}', b''

            audited = threading.Event()

            def record(*args: object, **kwargs: object) -> None:
                audited.set()

            with mock.patch.object(S.H, 'install_and_restart', autospec=True, side_effect=update), mock.patch.object(S, 'audit', side_effect=record) as audit:
                status, _, _ = box.req('POST', '/v1/app-push', token, {'name': 'Demo', 'source': str(source), 'device': 'd1'})
                self.assertEqual(status, 200)
                self.assertTrue(audited.wait(5))
                self.assertEqual(audit.call_args.args[1:4], ('app-push', 'd1', 200))

    def test_delta_bounds_and_hides_its_blob_cache(self) -> None:
        digest = hashlib.sha256(b'content').hexdigest()
        rows = {'file': [digest, 7, 0o644]}
        header = json.dumps({'name': 'Demo.app', 'files': rows, 'sent': [digest]}).encode() + b'\n'
        with Box() as box:
            token = box.token('installer', ['install'])
            with mock.patch.object(S, 'MAX_JSON', 10):
                self.assertEqual(box.req('POST', '/v1/app-delta', token, rows)[0], 413)
            with mock.patch.object(S, 'MAX_UPLOAD', 10):
                self.assertEqual(box.req('PUT', '/v1/app-delta', token, header + b'content')[0], 413)
            with mock.patch.object(S, 'AREA_QUOTA', 8192):
                self.assertEqual(box.req('PUT', '/v1/app-delta', token, header + b'content')[0], 507)
            with mock.patch.object(S, 'MIN_FREE', 1 << 60):
                self.assertEqual(box.req('PUT', '/v1/app-delta', token, header + b'content')[0], 507)
            self.assertEqual(box.req('PUT', '/v1/app-delta', token, header + b'content')[0], 200)
            asset = str(S.SPOOL / 'installer' / '.app-blobs' / digest)
            for method in ('GET', 'DELETE'):
                self.assertEqual(box.req(method, '/v1/files?path=' + asset, token)[0], 403)
            self.assertEqual(box.cli(token, ['add', asset, '--name', 'Demo'])[0], 403)

    def test_b11_rejects_box_source_and_backend_with_exact_guidance(self) -> None:
        with Box() as box:
            admin = box.token('admin', ['admin'])
            status, body, _ = box.req('POST', '/v1/sync', admin)
            self.assertEqual((status, body['error'], body['message']),
                             (410, 'removed', 'Build on your machine or build service, then upload the app with `frostline add PATH`.'))
            status, body, _ = box.cli(admin, ['dev', '--backend', 'http://localhost:8080'])
            self.assertEqual((status, body['error'], body['message']),
                             (410, 'removed', 'Run it yourself on your machine and use `frostline forward PORT`.'))

    def test_scoped_check_accepts_content_on_stdin_for_the_token_device(self) -> None:
        with Box() as box:
            token = box.token('driver', ['drive'], ['d1'])
            script = base64.b64encode(b'await d.look()').decode()
            status, result, _ = box.cli(token, ['run', '-', '--lang', 'ts', '--source=login.ts'], stdin_b64=script)
            self.assertEqual((status, result['rc']), (200, 0))
            self.assertEqual(box.argvs()[-1][:5], ['frostline', '--device', 'd1', 'run', '-'])
            self.assertEqual(box.cli(token, ['run', '-', '/etc/passwd'], stdin_b64=script)[0], 403)

    def test_compare_materializes_previously_uploaded_builds(self) -> None:
        with Box() as box:
            admin = box.token('compare', ['admin'])
            builds = {}
            digest = hashlib.sha256(b'bundle').hexdigest()
            manifest = {'Info.plist': [digest, 6, 0o644]}
            for index, role in enumerate(('base-app', 'head-app')):
                sent = [digest] if not index else []
                content = b'bundle' if sent else b''
                header = json.dumps({'name': role + '.app', 'files': manifest, 'sent': sent}).encode() + b'\n'
                status, response, _ = box.req('PUT', '/v1/app-delta', admin, header + content)
                self.assertEqual(status, 200, response)
                builds[role] = response['path']
            status, result, _ = box.cli(admin, ['compare', '--flow', 'login.yaml'], staged_apps=builds)
            self.assertEqual((status, result['rc']), (200, 0), result)
            argv = box.argvs()[-1]
            self.assertTrue(argv[argv.index('--base-app') + 1].endswith('/base-app.app'))
            self.assertTrue(argv[argv.index('--head-app') + 1].endswith('/head-app.app'))


class DeviceOnlyRoutes(unittest.TestCase):
    def test_drive_token_can_read_a_remote_look_with_its_inline_frame(self) -> None:
        with Box() as box:
            token = box.token('driver', ['drive'], ['d1'])
            self.assertEqual(box.cli(token, ['look', '--inline-png'])[0], 200)
            self.assertEqual(box.cli(token, ['look', '--inline-png'], device='d2')[0], 403)

    def test_admin_cannot_start_removed_host_workflows(self) -> None:
        with Box() as box:
            token = box.token('admin', ['admin'])
            for argv in (['svc', 'up', 'web'], ['job', 'run', 'prepare']):
                status, result, _ = box.cli(token, argv)
                self.assertEqual((status, result['error']), (410, 'removed'))
                self.assertEqual(result['message'], 'Run it yourself on your machine and use `frostline forward PORT`.')
            for argv in (['dev', '--repo', 'src'], ['flb', 'build', 'src'], ['compare', '--base', 'main', '--head', 'test']):
                status, result, _ = box.cli(token, argv)
                self.assertEqual((status, result['error']), (410, 'removed'))
                self.assertIn('frostline add PATH', result['message'])
            self.assertEqual(box.argvs(), [])


class ForwardStream(unittest.TestCase):
    def test_upgrade_uses_token_device_and_carries_frames(self) -> None:
        with Box() as box:
            driver = box.token('driver', ['drive'], ['d1'])
            install = box.token('installer', ['install'], ['d1'])
            path = '/v1/forward?id=8081&port=8081'
            headers = {'Connection': 'Upgrade', 'Upgrade': 'frostline-forward'}
            self.assertEqual(box.req('POST', path, install, headers=headers)[0], 403)
            self.assertEqual(box.req('POST', path + '&device=d2', driver, headers=headers)[0], 403)
            with socket.create_connection(('127.0.0.1', box.port), timeout=5) as peer:
                peer.sendall((f'POST {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {driver}\r\n'
                              'Content-Length: 0\r\nConnection: Upgrade\r\nUpgrade: frostline-forward\r\n\r\n').encode())
                with peer.makefile('rb') as reader:
                    self.assertIn(b'101', reader.readline())
                    response = http.client.parse_headers(reader)
                    self.assertEqual(response.get_all('Connection'), ['Upgrade'])
                    self.assertEqual(response['Upgrade'], 'frostline-forward')
                    peer.sendall(b'hello')
                    self.assertEqual(reader.read(5), b'hello')
            self.assertEqual(box.argvs()[-1], ['frostline', '--device', 'd1', 'forward', 'agent', '--id', '8081', '--port', '8081'])

    def client(self) -> ModuleType:
        client_path = TOOLS.parents[1] / 'remote' / 'frostline'
        loader = importlib.machinery.SourceFileLoader('test_forward_client', str(client_path))
        client_spec = importlib.util.spec_from_loader(loader.name, loader)
        assert client_spec is not None
        client = importlib.util.module_from_spec(client_spec)
        loader.exec_module(client)
        return client

    def test_revocation_closes_the_upgraded_socket_without_signalling_sudo(self) -> None:
        client = self.client()
        with Box() as box:
            token = box.token('driver', ['drive'], ['d1'])
            url = f'http://127.0.0.1:{box.port}'
            stream = client.HttpTransport(url, token).stream(['forward', 'agent', '--id', '8081', '--port', '8081'])
            try:
                stream.stdin.write(b'forward frames')
                stream.stdin.flush()
                self.assertEqual(stream.stdout.read(14), b'forward frames')
                digest = hashlib.sha256(token.encode()).hexdigest()
                resources = S.RES[digest]
                self.assertEqual(len(resources['socks']), 1)
                self.assertEqual(len(resources['forwards']), 1)
                S._save({})
                with mock.patch.object(S, 'kill_group', side_effect=PermissionError) as signal_group:
                    S.revoke_resources(S.valid_hashes())
                    self.assertEqual(stream.stdout.read(1), b'')
                    signal_group.assert_not_called()
                deadline = time.monotonic() + 3
                while resources['forwards'] and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(resources['forwards'], set())
            finally:
                stream.kill()
            self.assertEqual(box.cli(token, ['status'])[0], 401)

    @unittest.skipUnless(shutil.which('nginx') and shutil.which('openssl'), 'requires nginx and openssl')
    def test_https_upgrade_through_nginx(self) -> None:
        client = self.client()
        with Box() as box, tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cert, key = root / 'cert.pem', root / 'key.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
                            '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                port = probe.getsockname()[1]
            conf = root / 'nginx.conf'
            conf.write_text(f'''
pid {root}/nginx.pid;
error_log stderr;
events {{}}
http {{
    access_log off;
    client_body_temp_path {root}/body;
    proxy_temp_path {root}/proxy;
    fastcgi_temp_path {root}/fastcgi;
    uwsgi_temp_path {root}/uwsgi;
    scgi_temp_path {root}/scgi;
    server {{
        listen 127.0.0.1:{port} ssl;
        ssl_certificate {cert};
        ssl_certificate_key {key};
        location / {{
            proxy_pass http://127.0.0.1:{box.port};
            proxy_http_version 1.1;
            proxy_set_header Connection "Upgrade";
            proxy_set_header Upgrade $http_upgrade;
        }}
    }}
}}
''')
            token = box.token('driver', ['drive'], ['d1'])
            with subprocess.Popen(['nginx', '-p', directory, '-c', str(conf), '-g', 'daemon off;'],
                                  stderr=subprocess.PIPE) as nginx:
                try:
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            with socket.create_connection(('127.0.0.1', port), timeout=0.25):
                                break
                        except OSError:
                            if nginx.poll() is not None:
                                self.fail((nginx.stderr.read() if nginx.stderr else b'').decode())
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(0.05)
                    with mock.patch.dict(os.environ, {'SSL_CERT_FILE': str(cert)}):
                        transport = client.HttpTransport(f'https://127.0.0.1:{port}', token)
                        stream = transport.stream(['forward', 'agent', '--id', '8081', '--port', '8081'])
                    try:
                        stream.stdin.write(b'forward frames')
                        stream.stdin.flush()
                        self.assertEqual(stream.stdout.read(14), b'forward frames')
                    finally:
                        stream.kill()
                finally:
                    nginx.terminate()
                    nginx.wait(timeout=5)

    def test_drive_manages_only_its_device_roots(self) -> None:
        with Box() as box:
            token = box.token('driver', ['drive'], ['d1'])
            installer = box.token('installer', ['install'], ['d1'])
            path = '/v1/trust/root'
            self.assertEqual(box.req('GET', path + '?device=d2', token)[0], 403)
            self.assertEqual(box.req('GET', path, installer)[0], 403)
            self.assertEqual(box.req('DELETE', path + '?sha256=bad', token)[0], 400)
            self.assertEqual(box.req('POST', path, token, b'x' * 65537)[0], 400)
            self.assertEqual(box.req('GET', path, token)[0], 200)
            self.assertEqual(box.req('POST', path, token, b'certificate')[0], 200)
            self.assertEqual(box.req('DELETE', path + '?sha256=deadbeef', token)[0], 200)
            self.assertEqual([args[4] for args in box.argvs()], ['list', 'add-root', 'remove-root'])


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
            st, r, _ = b.req('POST', '/v1/flows?tree=t', a, bomb)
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
            st, r, _ = b.req('POST', '/v1/flows?tree=t', a, buf.getvalue())
            self.assertEqual(st, 400)


def _tar(manifest_files, members, h='h1'):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as tf:
        man = json.dumps({'files': manifest_files, 'hash': h}).encode()
        ti = tarfile.TarInfo('.frostline-manifest.json'); ti.size = len(man); tf.addfile(ti, io.BytesIO(man))
        for name, kind, data in members:
            ti = tarfile.TarInfo(name)
            if kind == 'file':
                ti.size = len(data); ti.mode = 0o4755 if name == 'run.yaml' else 0o644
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
            def sync(base, body) -> tuple[int, dict[str, Any], dict[str, Any]]:
                return b.req('POST', '/v1/flows?tree=t1&base=%s' % base, a, body)
            st, r, _ = sync('', _tar(['a.yaml', 'x/b.yaml', 'old.yaml', 'run.yaml'], [('a.yaml', 'file', b'A'), ('x/b.yaml', 'file', b'B'),
                                                                                    ('old.yaml', 'file', b'O'), ('run.yaml', 'file', b'S')]))
            self.assertEqual((st, r['written']), (200, 4))
            self.assertEqual(stat.S_IMODE(os.stat(top / 'run.yaml').st_mode), 0o644)   # staged flow files are data
            st, r, _ = sync('h1', _tar(['a.yaml', 'x/b.yaml'], [('a.yaml', 'file', b'A2')], 'h2'))
            self.assertEqual((st, r['written'], r['deleted']), (200, 1, 2))
            self.assertFalse((top / 'old.yaml').exists())
            self.assertEqual(sync('stale', _tar([], []))[0], 409)
            for bad in (_tar(['../e.yaml'], [('../e.yaml', 'file', b'E')]), _tar(['l.yaml'], [('l.yaml', 'sym', '/etc')]),
                        _tar(['h.yaml'], [('h.yaml', 'hard', '/etc/passwd')]), _tar(['d.yaml'], [('d.yaml', 'dev', None)]), _tar(['f.yaml'], [('f.yaml', 'fifo', None)]),
                        _tar(['a.yaml'], [('b.yaml', 'file', b'B')]), _tar(['/abs.yaml'], [('/abs.yaml', 'file', b'X')])):
                self.assertEqual(sync('', bad)[0], 400)
            out = S.SPOOL / 'outside'
            out.mkdir()
            os.symlink(out, top / 'x2')
            self.assertEqual(sync('', _tar(['x2/c.yaml'], [('x2/c.yaml', 'file', b'C')]))[0], 200)
            self.assertFalse((out / 'c').exists())
            (top / 'x3.yaml').mkdir()
            self.assertEqual(sync('', _tar(['x3.yaml'], [('x3.yaml', 'file', b'file now')]))[0], 200)   # a folder became a file
            self.assertEqual((top / 'x3.yaml').read_bytes(), b'file now')


class M1Options(unittest.TestCase):
    def test_up_preserves_ordered_app_arguments(self) -> None:
        args = ['up', 'settings', '--app-arg=-preference', '--app-arg=YES']
        with Box() as box:
            token = box.token('ordered-args', ['drive'])
            self.assertEqual(box.cli(token, args)[0], 200)
            checked = box.argvs()[-1]
        self.assertEqual([arg for arg in checked if arg.startswith('--app-arg=')], args[2:])

    def test_options_outside_the_table_are_refused(self):
        with Box() as b:
            d, i = b.token('dr', ['drive']), b.token('in', ['install'])
            for t, argv in ((d, ['up', 'settings', '--solo']), (d, ['up', 'settings', '--exec-host']), (d, ['up', 'settings', '--sigtrace']),
                            (d, ['up', 'settings', '--variant', 'x']), (d, ['up', 'settings', '--cpus', 'all']),
                            (i, ['remove', 'alice/App', '--force']), (i, ['add', 'x.app', '--shared']), (d, ['strip', '-e/etc/passwd']),
                            (d, ['test', 'x']), (d, ['flow', 'x']), (d, ['logs', '--grep=x', '--path-alias', 'A=/etc/shadow'])):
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


class BoxTeardown(unittest.TestCase):
    """audit() reads CONF (the box's folder) and only then calls CONF.mkdir(parents=True). A handler that is descheduled
    between the two, after the box was cleaned up, recreates the removed folder: the leftover entry of 2026-11-25."""

    def hold_audit_in_mkdir(self, release_after: float) -> tuple:
        real_mkdir = Path.mkdir
        folder, entered, release = {}, threading.Event(), threading.Event()

        def mkdir(path: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
            if folder and path.parent == folder['path'] and path.name == 'conf':
                entered.set()
                release.wait(release_after)
            real_mkdir(path, mode, parents, exist_ok)

        return mkdir, folder, entered, release

    @staticmethod
    def settle(release: threading.Event) -> None:
        """let a held handler finish, then wait for every handler, so what it did after the box is visible"""
        release.set()
        for t in threading.enumerate():
            if 'process_request_thread' in t.name:
                t.join(5)

    def test_leaving_a_box_waits_for_a_handler_that_audits_late(self) -> None:
        mkdir, folder, entered, release = self.hold_audit_in_mkdir(30)
        # released 2 s after it is held: after the server's own shutdown (up to 0.5 s) and the folder's removal, if the box
        # does not wait for it
        timer = threading.Timer(2.0, release.set)
        try:
            with mock.patch.object(Path, 'mkdir', mkdir):
                with Box() as b:
                    folder['path'] = Path(b.td.name)
                    b.req('GET', '/v1/health')
                    self.assertTrue(entered.wait(5), 'the handler never reached its audit write')
                    timer.start()
        finally:
            timer.cancel()
        self.settle(release)
        self.assertFalse(folder['path'].exists(), 'a late handler recreated the temp folder after cleanup')

    def test_the_wait_is_bounded(self) -> None:
        mkdir, folder, entered, release = self.hold_audit_in_mkdir(30)
        with mock.patch.object(Path, 'mkdir', mkdir):
            try:
                with Box() as b:
                    folder['path'] = Path(b.td.name)
                    b.req('GET', '/v1/health')
                    self.assertTrue(entered.wait(5))
                    t0 = time.monotonic()
                    b.wait_for_handlers(bound=0.3)
                    self.assertLess(time.monotonic() - t0, 3)
                    release.set()
            finally:
                release.set()
        self.settle(release)
        self.assertFalse(folder['path'].exists())

    def test_the_wait_happens_while_the_box_is_still_in_place(self) -> None:
        seen, real = [], Box.wait_for_handlers

        def spy(box: Box, bound: float = 10.0) -> None:
            seen.append((S.CONF == Path(box.td.name) / 'conf', Path(box.td.name).exists()))
            real(box, bound)

        with mock.patch.object(Box, 'wait_for_handlers', spy):
            with Box() as b:
                b.req('GET', '/v1/health')
        self.assertEqual(seen, [(True, True)])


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
            # One line per request, each with its own verb and status. The lines are written by the server's handler threads right
            # after each response, so two requests in a row can land in the file in either order (the old test read the fifth
            # line and got the 404 of the DELETE /mcp before it, "404 != 400", under load): compare what was written, not where.
            seen = sorted((l['verb'] if not l['verb'].startswith('GET /AAAA') else 'GET /AAAA', l['rc']) for l in lines)
            self.assertEqual(seen, sorted([
                ('upload', 403), ('tap', 400), ('upload', 400), ('mcp', 404),
                ('status', 400),          # NaN timeout refused, CLI not started
                ('GET /AAAA', 401), ('status', 200)]), lines)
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


class ScreenshotRoute(unittest.TestCase):
    """GET /v1/devices/DEV/screenshot.png runs `screenshot -` for that device through the path /v1/cli uses; the viewer's other
    device routes (streams, the input WebSocket) and the /v1/view proxy are gone"""
    PNG = bytes.fromhex('89504e470d0a1a0a')

    def test_png_through_the_cli_path(self):
        finished = threading.Event()
        write_audit = S.audit

        def audit(rec: dict[str, Any] | None, verb: str, device: str | None,
                  rc: int | None, ms: float, phase: str | None = None) -> None:
            write_audit(rec, verb, device, rc, ms, phase)
            if verb == 'screenshot' and phase is None:
                finished.set()

        with Box() as b, mock.patch.object(S, 'audit', side_effect=audit):
            t = b.token('dr', ['drive'])
            st, body, h = b.req('GET', '/v1/devices/d1/screenshot.png', t)
            self.assertEqual(st, 200)
            self.assertEqual(h['Content-Type'], 'image/png')
            self.assertTrue(body.startswith(self.PNG))
            self.assertEqual(b.argvs()[-1], ['frostline', '--device', 'd1', 'screenshot', '-'])
            # A client can finish reading the response before the handler writes its final audit record.
            self.assertTrue(finished.wait(20), 'screenshot route audit did not finish')
            finished.clear()
            same = b.cli(t, ['screenshot', '-'], 'd1')
            self.assertEqual(same[0], 200)
            self.assertEqual(b.argvs()[-1], ['frostline', '--device', 'd1', 'screenshot', '-'])
            self.assertTrue(finished.wait(20), 'CLI route audit did not finish')
            lines = [x for x in b.audit() if x.get('verb') == 'screenshot' and x.get('phase') != 'start']
            self.assertEqual([x['device'] for x in lines], ['d1', 'd1'])


    def test_token_scope_and_device_pin_are_the_cli_paths(self):
        with Box() as b:
            pin = b.token('pin', ['drive'], ['d1'])
            self.assertEqual(b.req('GET', '/v1/devices/d1/screenshot.png', pin)[0], 200)
            n = len(b.argvs())
            self.assertEqual(b.req('GET', '/v1/devices/d2/screenshot.png', pin)[0], 403)
            self.assertEqual(b.req('GET', '/v1/devices/d1/screenshot.png')[0], 401)
            self.assertEqual(b.req('GET', '/v1/devices/d1/screenshot.png', b.token('inst', ['install']))[0], 403)
            self.assertEqual(len(b.argvs()), n)

    def test_only_get_and_never_a_browser(self):
        with Box() as b:
            t = b.token('dr', ['drive'])
            self.assertEqual(b.req('POST', '/v1/devices/d1/screenshot.png', t, {})[0], 405)
            self.assertEqual(b.req('GET', '/v1/devices/d1/screenshot.png', t, None, {'Origin': 'https://attacker.example'})[0], 403)

    def test_the_viewer_routes_are_gone(self):
        with Box() as b:
            t = b.token('dr', ['drive'])
            for path in ('/v1/view/v1/devices', '/v1/devices/d1/stream.avcc', '/v1/devices/d1/stream.mjpeg', '/v1/devices/d1/input'):
                self.assertEqual(b.req('GET', path, t)[0], 404, path)
            self.assertFalse(hasattr(S, 'VIEW_ROUTES') or hasattr(S, 'ViewTarget'))

    def test_a_failed_screenshot_is_a_gateway_error_not_a_png(self):
        with Box() as b:
            t = b.token('dr', ['drive'])
            with mock.patch.object(S, 'run_cli', return_value=(1, b'', b'no session')):
                st, body, _ = b.req('GET', '/v1/devices/d1/screenshot.png', t)
            self.assertEqual(st, 502)
            self.assertEqual(body['error'], 'screenshot')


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
    def test_client_stages_flow_tree_over_http(self):
        rc_src = Path(__file__).resolve().parents[3] / 'remote' / 'frostline'
        loader = importlib.machinery.SourceFileLoader('frostline_remote_e2e', str(rc_src))
        R = importlib.util.module_from_spec(importlib.util.spec_from_loader('frostline_remote_e2e', loader)); loader.exec_module(R)
        with Box() as b, tempfile.TemporaryDirectory() as d:
            home, src = Path(d) / 'home', Path(d) / 'src'
            (src / 'App').mkdir(parents=True)
            with mock.patch.object(R, 'HOME', home):
                t = R.HttpTransport('http://127.0.0.1:%d' % b.port, b.token('ad', ['admin']))
                (src / 'App' / 'A.yaml').write_text('a'); (src / 'App' / 'B.yaml').write_text('b')
                os.symlink('/etc/hostname', src / 'App' / 'key')   # review M5: a link is never followed
                remote = str(S.SPOOL / 'ad' / 'src' / 'App-1234')
                self.assertEqual(t.sync_tree(src, remote), 2)
                self.assertEqual(t.sync_tree(src, remote), 0)
                (src / 'App' / 'B.yaml').unlink(); (src / 'App' / 'C.yaml').write_text('c')
                self.assertEqual(t.sync_tree(src, remote), 1)
                self.assertEqual(sorted(os.listdir(Path(remote) / 'App')), ['A.yaml', 'C.yaml'])
                for f in (home / 'sync').iterdir():   # review 3 R5: the file list is private
                    self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(home).st_mode), 0o700)



# ---------------------------------------------------------------------------------- second review (REVIEW-2-serve-remote-client.md)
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


class R2N3Quota(unittest.TestCase):
    @mock.patch.object(S, 'MIN_FREE', 0)
    def test_parallel_uploads_and_output_caps(self):
        with Box() as b, mock.patch.object(S, 'AREA_QUOTA', 1 << 20):
            i = b.token('in', ['install'])
            codes = []

            def up() -> None:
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



class R2N5Slots(unittest.TestCase):
    def test_idle_sockets_do_not_lock_tokens_out(self):
        with Box() as b:
            t = b.token('dr', ['drive'])
            n = getattr(S, 'MAX_CONNECTIONS', 256)   # review 3: as many idle sockets as the connection cap (T1)
            import resource  # the caller's shell may allow fewer descriptors than this test needs (1024 on a plain ssh login)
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
                self.assertEqual(b.req('POST', '/v1/flows?tree=t', a, body)[0], 400)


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
                many = "action='append'" in c or "action=_OrderedArg" in c
                cond = "nargs='+'" in c
                if (kind == 'F') != flag or (kind == 'N2') != two or kind.endswith('+') != many or (kind == 'COND') != cond:
                    wrong.append((verb, opt, kind))
        self.assertEqual(wrong, [])


# ---------------------------------------------------------------------------------- third review (REVIEW-3-serve-remote-client.md)
class R3T2T3Room(unittest.TestCase):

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

    def test_mcp_child_and_http_share_output_reservations(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='fl-room-ledger-')))
        scope = {'name': 'fixture'}
        env = dict(os.environ, PYTHONPATH=str(TOOLS), FROSTLINE_SERVE_HOME=str(work / 'conf'),
                   FROSTLINE_SERVE_SPOOL=str(work / 'spool'))
        script = '''import frostline_serve as s
s.AREA_QUOTA, s.MIN_FREE = 100, 0
try:
    with s.room({"name": "fixture"}, 60): pass
except s.Refused as error:
    print(error.error)
else:
    print("reserved")
'''
        with mock.patch.multiple(S, CONF=work / 'conf', SPOOL=work / 'spool', MIN_FREE=0, AREA_QUOTA=100):
            with S.room(scope, 50):
                child = subprocess.check_output([sys.executable, '-B', '-c', script], env=env, text=True, timeout=10)
                self.assertEqual(child.strip(), 'space')
            child = subprocess.check_output([sys.executable, '-B', '-c', script], env=env, text=True, timeout=10)
            self.assertEqual(child.strip(), 'reserved')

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
        with Box() as b:
            b.token('old', ['drive'])
            area = S.area({'name': 'old'})
            with mock.patch.object(S.shutil, 'rmtree'), \
                    mock.patch.object(sys, 'argv', ['serve', 'token', 'revoke', 'old']), mock.patch('builtins.print') as pr:
                S.main()
            out = json.loads(pr.call_args[0][0])
            self.assertFalse(out['ok'])
            self.assertIn(str(area), out['left'])
            with mock.patch.object(sys, 'argv', ['serve', 'token', 'create', '--name', 'old', '--scope', 'drive']), \
                    self.assertRaises(SystemExit):
                S.main()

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
def out_of(ans: dict[str, Any]) -> dict[str, Any]:
    return json.loads(S.base64.b64decode(ans['stdout_b64']).decode().strip().split('\n')[-1])


def tool_call(b: Box, t: str, sid: str, n: str, name: str, args: dict[str, Any]):
    return mcp(b, t, {'jsonrpc': '2.0', 'id': n, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}, sid)[1]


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
            self.assertEqual(look, ['look', '--labels=10'])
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
