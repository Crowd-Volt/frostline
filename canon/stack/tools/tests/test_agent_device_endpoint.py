"""Offline HTTP conformance for wire captures from the unmodified agent-device CLI."""
import contextlib
import errno
import hashlib
import http.client
import io
import json
import os
import socket
import subprocess
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_agent_device as AD
import frostline_serve as serve

FIXTURES = Path(__file__).with_name('fixtures') / 'agent-device'
DEVICE = 'alice'
UID = os.getuid()


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=4)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class FakeDevice:
    def __init__(self):
        self.calls = []
        self.status = {'ok': True, 'state': 'ready', 'session': 'runtime-session',
                       'app': {'display': 'helloswiftui', 'bundle_id': 'dev.flb.helloswiftui'}}
        self.nodes = []

    def __call__(self, rec, argv, stdin, timeout, cwd, **options):
        self.calls.append(argv)
        cmd = argv[3]
        if cmd == 'status':
            data = self.status
        elif cmd == 'apps':
            data = {'apps': [{'name': 'Hello', 'up': 'Hello', 'shared': True, 'bundle_id': 'dev.flb.helloswiftui'},
                             {'name': 'T3Code', 'up': 'T3Code', 'shared': True, 'bundle_id': 'com.t3tools.t3code'}]}
        elif cmd == 'up':
            catalog = {'Hello': ('helloswiftui', 'dev.flb.helloswiftui'), 'T3Code': ('T3 Code', 'com.t3tools.t3code')}
            display, bundle = catalog[argv[4]]
            self.status.update(state='ready', app={'display': display, 'bundle_id': bundle})
            data = {}
        elif cmd == 'ui-tree':
            data = {'nodes': self.nodes.pop(0)}
        elif cmd == 'wait-stable':
            data = {'still': True, 'waited_ms': 250}
        else:
            data = {}
        return 0, json.dumps(dict(data, ok=True)).encode(), b''


def raw_nodes(nodes):
    """Reconstruct Frostline input at the adapter boundary from the recorded screen."""
    out = []
    for node in nodes:
        if node['kind'] == 'application':
            continue
        rect = node.get('rect', {})
        raw = {'cls': node['role'], 'd': node['depth'] - 1, 'i': node['index'], 'p': 0,
               'button': node['kind'] == 'button', 'field': node['kind'] == 'text-field',
               'disabled': not node.get('enabled', True), 'noint': not node.get('hittable', True)}
        for key, name in (('label', 'label'), ('identifier', 'id'), ('value', 'value')):
            if key in node:
                raw[name] = node[key]
        if rect:
            raw['f'] = [rect[k] for k in ('x', 'y', 'width', 'height')]
        out.append(raw)
    return out


class EndpointHTTP(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix='fl-ad-test-'))
        self.conf = Path(scratch) / 'conf'
        self.store = self.conf / 'tokens.json'
        self.audit = self.conf / 'audit.jsonl'
        self.socket_path = str(Path(scratch) / 'http.sock')
        self.journal = Path(scratch) / 'agent-calls.jsonl'
        self.enterContext(mock.patch.multiple(serve, TOKENS=self.store, AUDIT=self.audit))
        self.enterContext(mock.patch.multiple(serve.RP, CONF=self.conf, SPOOL=Path(scratch) / 'spool', RES={}))
        self.enterContext(mock.patch.object(serve, 'agent_device_member', return_value=(UID, DEVICE)))
        self.enterContext(mock.patch.object(serve.USERS, 'own_devices', return_value=[DEVICE]))
        self.fake = FakeDevice()
        self.enterContext(mock.patch.object(serve, 'run_cli', side_effect=self.fake))
        self.token = self.create_token('first')
        self.endpoint = AD.Endpoint('test-kit')
        self.server = serve.AgentDeviceServer(self.socket_path, serve.AgentDeviceHandler)
        self.server.member = (UID, DEVICE)
        self.server.adapter = AD
        self.server.journal_path = self.journal
        self.server.endpoint = self.endpoint
        self.addCleanup(self.server.server_close)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def manage(self, *args):
        capture = io.StringIO()
        with mock.patch.object(sys, 'argv', ['serve.py', 'token', *args]), contextlib.redirect_stdout(capture):
            serve.main()
        return capture.getvalue()

    def create_token(self, name, *args):
        return self.manage('create', '--agent-device', '--scope', 'drive', '--device', DEVICE,
                           '--name', name, *args).strip()

    def request(self, path, *, body=None, method=None, token=True, headers=None):
        if isinstance(body, dict):
            body = json.dumps(body)
        headers = dict(headers or {})
        if token is True:
            token = self.token
        if token:
            headers['Authorization'] = 'Bearer ' + token
        conn = UnixConnection(self.socket_path)
        with contextlib.closing(conn):
            try:
                conn.request(method or ('POST' if body is not None else 'GET'), path,
                             body=body, headers=headers)
            except BrokenPipeError:
                pass   # the server refused (401) and closed before the whole request was written: what it answered is still readable
            response = conn.getresponse()
            return response.status, response.headers, json.loads(response.read())

    def rpc(self, cmd, *positionals, flags=None, name='default', token=True, extra=None):
        params = dict(command=cmd, session=name, positionals=positionals, flags=flags or {})
        params.update(extra or {})
        status, _, result = self.request('/agent-device/rpc', token=token,
                                         body=dict(jsonrpc='2.0', id='request', method='agent_device.command', params=params))
        if status in (401, 429):
            self.assertIn(result['id'], (None, 'request'))
        else:
            self.assertEqual(result['id'], 'request')
        return status, result.get('result', {}).get('data', result.get('error', {}))

    def record(self):
        return next(iter(json.loads(self.store.read_text()).values()))

    def test_issue_once_hash_and_private_modes(self):
        self.assertRegex(self.token, r'^flad_[A-Za-z0-9_-]{43}$')
        self.assertEqual(set(json.loads(self.store.read_text())), {hashlib.sha256(self.token.encode()).hexdigest()})
        listing = self.manage('ls')
        self.assertEqual(set(json.loads(listing)[0]), {'name', 'devices', 'scopes', 'expires'})
        self.assertNotIn(self.token, listing)
        self.assertEqual(stat.S_IMODE(self.conf.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o600)
        self.assertAlmostEqual(self.record()['expires'] - self.record()['created'], 8 * 3600, delta=1)
        with self.assertRaisesRegex(SystemExit, '24h'):
            self.create_token('too-long', '--ttl', '25h')

    def test_hash_compared_using_constant_time_primitive(self):
        with mock.patch.object(serve.hmac, 'compare_digest', wraps=serve.hmac.compare_digest) as compare:
            self.assertEqual(self.request('/health')[0], 200)
            digest = hashlib.sha256(self.token.encode()).hexdigest()
            self.assertIn(mock.call(digest, digest), compare.call_args_list)

    def test_member_device_and_token_isolation(self):
        self.assertEqual(self.rpc('open', 'Hello')[0], 200)
        other = self.create_token('other')
        self.assertEqual(self.rpc('snapshot', token=other)[1]['data']['details']['reason'], 'session_not_found')
        self.assertEqual(self.rpc('devices', flags={'udid': 'frostline-bob'})[0], 403)
        self.assertEqual(self.rpc('devices', extra={'device': 'bob'})[0], 403)
        store = json.loads(self.store.read_text())
        store[hashlib.sha256(self.token.encode()).hexdigest()]['uid'] = UID + 1
        self.store.write_text(json.dumps(store))
        self.assertEqual(self.request('/health')[0], 401)
        self.assertEqual(self.rpc('devices')[0], 401)

    def test_expiry_checked_every_request(self):
        self.assertEqual(self.request('/health')[0], 200)
        with mock.patch.object(serve.time, 'time', return_value=self.record()['expires'] + 1):
            self.assertEqual(self.request('/health')[0], 401)
            self.assertEqual(self.rpc('devices')[0], 401)

    def test_revoke_is_effective_on_next_request(self):
        self.assertEqual(self.rpc('open', 'Hello')[0], 200)
        self.assertEqual(self.rpc('devices')[0], 200)
        self.assertNotIn(self.token, self.manage('revoke', 'first'))
        self.assertEqual(self.rpc('devices')[0], 401)
        self.endpoint.sweep(set())
        self.assertEqual(self.endpoint.sessions, {})

    def test_auth_inputs_do_not_reach_process_argv_errors_audit_or_journal(self):
        self.assertEqual(self.rpc('devices', extra={'token': self.token})[0], 200)
        self.assertEqual(self.rpc('devices', token=False, extra={'token': self.token})[0], 401)
        self.assertEqual(self.request('/health', token=False, headers={'X-Agent-Device-Token': self.token})[0], 200)
        body = dict(jsonrpc='2.0', id=self.token, method='agent_device.command', params={'command': 'devices'})
        status, _, result = self.request('/rpc', body=body)
        self.assertEqual(status, 400)
        self.assertEqual(result['id'], None)
        self.assertNotIn(self.token, json.dumps(result))
        status, _, result = self.request('/' + self.token)
        self.assertEqual(status, 404)
        self.assertNotIn(self.token, json.dumps(result))
        status, _, result = self.request('/rpc', body={}, token='flad_' + 'a' * 43)
        self.assertEqual(status, 401)
        self.assertNotIn('flad_' + 'a' * 43, json.dumps(result))
        self.assertIn('"via": "agent-device"', self.journal.read_text())
        self.assertNotIn('flad_', self.journal.read_text())
        for argv in self.fake.calls:
            self.assertEqual(argv[:3], ['/usr/local/bin/frostline', '--device', DEVICE])
            self.assertNotIn(self.token, ' '.join(argv))
        self.assertNotIn(self.token, self.audit.read_text())
        self.assertEqual(stat.S_IMODE(self.audit.stat().st_mode), 0o600)

    def test_limits_name_the_numbers(self):
        status, _, result = self.request('/' + 'a' * AD.REQUEST_TARGET_BYTES)
        self.assertEqual(status, 414)
        self.assertIn(str(AD.REQUEST_TARGET_BYTES), result['error']['message'])
        status, _, result = self.request('/rpc', method='POST', headers={'Content-Length': str(AD.BODY_BYTES + 1)})
        self.assertEqual(status, 413)
        self.assertIn(str(AD.BODY_BYTES), result['error']['message'])
        for name in ('one', 'two'):
            self.assertEqual(self.rpc('open', 'Hello', name=name)[0], 200)
        status, err = self.rpc('open', 'Hello', name='three', token=self.create_token('other'))
        self.assertEqual(status, 429)
        self.assertIn('2 sessions per member', err['message'])
        self.endpoint.buckets.clear()
        for _ in range(AD.BURST):
            self.assertEqual(self.rpc('devices')[0], 200)
        status, err = self.rpc('devices')
        self.assertEqual(status, 429)
        self.assertIn('60 requests/minute', err['message'])

    def test_unsupported_requests_do_not_dispatch_device_commands(self):
        cases = [('logs', [], {}, 'frostline_verb_unsupported'),
                 ('snapshot', [], {'platform': 'android'}, 'platform_unsupported'),
                 ('snapshot', [], {'snapshotActions': True}, 'frostline_verb_unsupported'),
                 ('open', ['file:///a.app'], {}, 'REMOTE_HOST_INPUT_DENIED'),
                 ('open', ['https://example.org'], {}, 'deep_link_unsupported'),
                 ('open', ['Hello'], {'launchConsole': True}, 'REMOTE_HOST_INPUT_DENIED')]
        for cmd, args, flags, reason in cases:
            status, error = self.rpc(cmd, *args, flags=flags)
            self.assertEqual(status, 400)
            self.assertEqual(error['data']['details']['reason'], reason)
        self.assertFalse(self.fake.calls)

    def test_stale_pins_and_partial_frames_fail_before_input(self):
        button = {'i': 4, 'd': 1, 'cls': 'UIButton', 'button': True, 'label': 'Continue', 'c': [50, 90]}
        self.fake.nodes = [[button], [button], [button], [dict(button, label='Done')]]
        self.assertEqual(self.rpc('open', 'Hello')[0], 200)
        gen = self.rpc('snapshot')[1]['refsGeneration']
        status, diff = self.rpc('press', f'@e2~s{gen}', flags={'settle': True})
        self.assertEqual(status, 200)
        self.assertEqual(diff['settle']['captures'], 1)
        commands = [argv[3] for argv in self.fake.calls]
        self.assertEqual(commands.count('ui-tree'), 2)
        self.assertEqual(commands.count('wait-stable'), 1)
        self.assertEqual(self.rpc('press', f'@e2~s{gen}')[1]['data']['details']['reason'], 'ref_generation_mismatch')
        self.assertEqual(self.rpc('press', '@e2')[1]['data']['details']['reason'], 'plain_ref_requires_complete_frame')
        self.assertEqual(sum(argv[3] == 'tap' for argv in self.fake.calls), 1)
        settled = diff['settle']['refsGeneration']
        self.assertEqual(self.rpc('press', f'@e2~s{settled}')[0], 200)
        self.assertEqual(self.rpc('press', f'@e2~s{settled}')[1]['data']['details']['reason'], 'ref_frame_expired')
        status, snap = self.rpc('snapshot', flags={'snapshotScope': 'continue'})
        self.assertEqual(status, 200)
        self.assertEqual([n['ref'] for n in snap['nodes']], ['e1'])
        self.assertEqual(self.rpc('press', '@e1')[1]['data']['details']['reason'], 'plain_ref_requires_complete_frame')

    def test_open_refuses_launch_arguments_and_resolves_exact_installed_name(self):
        status, error = self.rpc('open', 'Hello', flags={'launchArgs': ['some-sensitive-value']})
        self.assertEqual(status, 400)
        self.assertIn('Launch arguments are disabled', error['message'])
        self.assertFalse(self.fake.calls)
        self.assertEqual(self.rpc('open', 'H.e+l(l)o')[0], 404)
        self.assertFalse(any(argv[3] == 'down' for argv in self.fake.calls))
        self.assertEqual(self.rpc('open', 'Hello', flags={'clearAppState': True, 'relaunch': True})[0], 200)
        self.assertIn(['relaunch', '--clear-state', '--json'], [argv[3:] for argv in self.fake.calls])
        self.fake.status['state'] = 'none'
        self.assertEqual(self.rpc('open', 'dev.flb.helloswiftui')[0], 200)
        self.assertIn(['up', 'Hello', '--json'], [argv[3:] for argv in self.fake.calls])
        self.assertFalse(any('some-sensitive-value' in argv for argv in self.fake.calls))

    def test_requires_header_before_waiting_for_body(self):
        for headers in ({}, {'Authorization': 'Bearer flad_' + 'a' * 43}):
            # This body never arrives. An implementation reading it first would time out.
            status, _, obj = self.request('/rpc', token=False, method='POST',
                                          headers={'Content-Length': str(AD.BODY_BYTES), **headers})
            self.assertEqual(status, 401)
            self.assertIsNone(obj['id'])
        self.assertFalse(self.fake.calls)

    def test_token_scope_and_lifetime_revalidated_on_use(self):
        with self.assertRaisesRegex(SystemExit, 'exactly the drive scope'):
            self.manage('create', '--agent-device', '--scope', 'drive,install', '--device', DEVICE,
                        '--name', 'wide', '--i-know-install-is-experimental')
        exact = self.create_token('one-day', '--ttl', '24h')
        self.assertEqual(self.request('/health', token=exact)[0], 200)
        digest = hashlib.sha256(exact.encode()).hexdigest()
        store = json.loads(self.store.read_text())
        record = store[digest]
        changed = (dict(record, expires=record['expires'] + 1), dict(record, scopes=['drive', 'install']),
                   dict(record, expires=None), dict(record, scopes=['admin']))
        for edit in changed:
            self.store.write_text(json.dumps(dict(store, **{digest: edit})))
            self.assertEqual(self.request('/health', token=exact)[0], 401)
            self.assertEqual(self.rpc('devices', token=exact)[0], 401)

    def test_health_uses_rpc_rate_budget_and_does_not_journal_refusals(self):
        with mock.patch.object(AD.time, 'monotonic', return_value=100.0):
            for _ in range(AD.BURST - 1):
                self.assertEqual(self.request('/health')[0], 200)
            self.assertEqual(self.rpc('devices')[0], 200)
            status, _, result = self.request('/agent-device/health')
            self.assertEqual(status, 429)
            self.assertEqual(result['error']['data']['details']['reason'], 'rate_limited')
            self.assertEqual(self.rpc('devices')[0], 429)
        self.assertEqual(len(self.journal.read_text().splitlines()), AD.BURST)

    def test_journal_rotation_keeps_one_bounded_previous_file(self):
        with mock.patch.object(serve, 'AGENT_JOURNAL_MAX', 200):
            self.assertEqual(self.request('/health')[0], 200)
            self.assertEqual(self.rpc('devices')[0], 200)
            self.assertEqual(self.request('/health')[0], 200)
        previous = self.journal.with_suffix('.jsonl.1')
        self.assertEqual(json.loads(self.journal.read_text())['argv'], ['health'])
        self.assertEqual(json.loads(previous.read_text())['argv'], ['devices'])
        for path in (self.journal, previous):
            info = path.stat()
            self.assertLessEqual(info.st_size, 200)
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)

    def test_wrapper_dispatch_strips_kit_and_python_environment(self):
        bad = {'FROSTLINE_HOME': '/other', 'FROSTLINE_SERVICE_USER': 'other',
               'PYTHONPATH': '/other', 'PYTHONHOME': '/other', 'PYTHONUTF8': '1'}
        with mock.patch.dict(os.environ, {**bad, 'FROSTLINE_DEVICE': 'elsewhere'}):
            self.assertEqual(self.rpc('devices')[0], 200)
        env = serve.run_cli.call_args.kwargs['env']
        self.assertFalse(bad.keys() & env.keys())
        self.assertEqual(env['FROSTLINE_DEVICE'], 'elsewhere')

    def test_usage_journal_is_required_and_private_even_without_an_app(self):
        self.assertEqual(self.rpc('devices')[0], 200)
        self.assertEqual(stat.S_IMODE(self.journal.stat().st_mode), 0o600)
        row = json.loads(self.journal.read_text().splitlines()[-1])
        self.assertEqual(row['result'], {'cmd': 'devices', 'ok': True, 'status': 200})
        self.journal.unlink()
        self.journal.mkdir()
        status, error = self.rpc('devices')
        self.assertEqual(status, 503)
        self.assertEqual(error['data']['code'], 'JOURNAL_FAILED')

    def test_unix_peer_uid_is_checked_on_accept(self):
        self.server.member = (UID + 1, DEVICE)
        with self.assertRaises((ConnectionResetError, http.client.RemoteDisconnected)):
            self.request('/health')

    def test_instance_fence_and_closed_routes(self):
        body = dict(jsonrpc='2.0', id=1, method='agent_device.command', params={'command': 'devices'})
        status, headers, _ = self.request('/rpc', body=body, headers={'x-agent-device-instance': 'old'})
        self.assertEqual(status, 409)
        self.assertEqual(headers['x-agent-device-instance-mismatch'], 'true')
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.request('/v1/cli', body=body)[0], 404)
        self.assertEqual(self.request('/admin/session')[0], 404)
        self.assertEqual(self.request('/agent-device/artifacts/private')[0], 404)

    def replay(self, filename):
        self.assertEqual((FIXTURES / 'client-version.txt').read_text().strip(), '0.21.41')
        wire = [json.loads(row) for row in (FIXTURES / filename).read_text().splitlines()]
        responses = [item['response']['result']['data'] for item in wire if 'request' in item]
        app = next(data for data in responses if 'session' in data and 'appName' in data)
        self.fake.status['app'] = {'display': app['appName'], 'bundle_id': app['appBundleId']}
        snapshots = [data['nodes'] for data in responses if 'nodes' in data]
        self.fake.nodes = [raw_nodes(nodes) for nodes in [snapshots[0], *snapshots[1:2], *snapshots[1:]]]
        for item in wire:
            expected = item['response']
            if 'request' not in item:
                status, _, actual = self.request(item['path'])
                self.assertEqual(status, item['status'])
                for key in ('ok', 'service', 'rpcProtocolVersion', 'capabilities'):
                    self.assertEqual(actual[key], expected[key])
                continue
            request = item['request']
            request['params']['token'] = self.token
            status, _, actual = self.request(item['path'], body=request)
            self.assertEqual(status, item['status'], request['params']['command'])
            self.assertEqual(actual['id'], request['id'])
            actual, expected = (row['result']['data'] for row in (actual, expected))
            for key in expected.keys() - {'nodes', 'settle', 'devices', 'message', 'id', 'device', 'device_udid'}:
                self.assertEqual(actual[key], expected[key], key)
            if 'nodes' in expected:
                self.assertEqual([(n['ref'], n.get('label')) for n in actual['nodes']],
                                 [(n['ref'], n.get('label')) for n in expected['nodes']])
            if 'devices' in expected:
                self.assertEqual([d['id'] for d in actual['devices']], [f'frostline-{DEVICE}'])
            if 'settle' in expected:
                self.assertEqual(actual['settle']['refsGeneration'], expected['settle']['refsGeneration'])
                self.assertEqual(actual['settle']['captures'], 1)
                for pattern in (('Tapped 1×',) if filename.startswith('hello') else ('Scan QR code', 'Back')):
                    self.assertTrue(any(pattern in line['text'] for line in actual['settle']['diff']['lines']))

    def test_hello_wire(self):
        self.replay('hello-wire.jsonl')

    def test_t3_code_wire(self):
        self.replay('t3code-wire.jsonl')


class Boundary(unittest.TestCase):
    def test_public_bind_is_rejected_even_with_acknowledgment(self):
        for address in ('0.0.0.0:4394', '[::]:4394', '192.0.2.5:4394'):
            with mock.patch.object(sys, 'argv', ['serve.py', 'serve', '--agent-device', '--listen', address, '--i-understand-public']):
                with self.assertRaisesRegex(SystemExit, 'private Unix socket'):
                    serve.main()

    def test_socket_recovery_leaves_live_listener_in_place(self):
        with tempfile.TemporaryDirectory(prefix='fl-ad-sock-') as tmp:
            path = Path(tmp) / 'http.sock'
            with serve.agent_listener(path):
                inode = path.stat().st_ino
                with self.assertRaises(OSError) as error:
                    with serve.agent_listener(path):
                        self.fail('bound over the live listener')
                self.assertEqual(error.exception.errno, errno.EADDRINUSE)
                self.assertEqual(path.stat().st_ino, inode)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.connect(str(path))
            self.assertFalse(path.exists())

    def test_socket_recovery_rebinds_refused_socket_and_preserves_regular_file(self):
        with tempfile.TemporaryDirectory(prefix='fl-ad-sock-') as tmp:
            path = Path(tmp) / 'http.sock'
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
                stale.bind(str(path))
            with serve.agent_listener(path):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.connect(str(path))
            path.write_text('keep')
            with self.assertRaises(OSError) as error:
                with serve.agent_listener(path):
                    self.fail('bound over a regular file')
            self.assertEqual(error.exception.errno, errno.EADDRINUSE)
            self.assertEqual(path.read_text(), 'keep')

    def test_version_probe_strips_kit_and_python_environment(self):
        version = subprocess.CompletedProcess([], 0, b'{"version":"test","private_device_reads":true}', b'')
        bad = {'FROSTLINE_HOME': '/other', 'FROSTLINE_SERVICE_USER': 'other', 'PYTHONPATH': '/other',
               'PYTHONNOUSERSITE': '1'}
        with mock.patch.dict(os.environ, {**bad, 'TERM': 'dumb'}), \
                mock.patch.object(serve.subprocess, 'run', return_value=version) as wrapper:
            self.assertEqual(serve.require_private_device_reads(), 'test')
        env = wrapper.call_args.kwargs['env']
        self.assertFalse(bad.keys() & env.keys())
        self.assertEqual(env['TERM'], 'dumb')

    def test_listener_rejects_missing_read_capability_before_binding(self):
        no_reads = subprocess.CompletedProcess([], 0, b'{"ok":true,"version":"future"}', b'')
        with mock.patch.object(serve, 'agent_device_member', return_value=(UID, DEVICE)), \
                mock.patch.object(serve.subprocess, 'run', return_value=no_reads) as wrapper, \
                mock.patch.object(serve, 'agent_socket_path') as socket_path:
            with self.assertRaisesRegex(SystemExit, 'per-member device read rules'):
                serve.serve_agent_device()
            wrapper.assert_called_once()
            socket_path.assert_not_called()

    def test_plain_serve_starts_without_agent_device_module(self):
        with tempfile.TemporaryDirectory(prefix='fl-ad-legacy-') as tmp:
            isolated = Path(tmp)
            for name in ('frostline_serve.py', 'frostline_run_policy.py', 'frostline_users.py',
                         'frostline_artifacts.py', 'frostline_cliux.py'):
                (isolated / name).write_bytes((TOOLS / name).read_bytes())
            env = dict(os.environ, FROSTLINE_SERVE_SPOOL=str(isolated / 'spool'), PYTHONPATH='')
            p = subprocess.Popen([sys.executable, '-B', str(isolated / 'frostline_serve.py'),
                                  'serve', '--listen', '127.0.0.1:0'], env=env, stderr=subprocess.PIPE)
            try:
                self.assertIn(b'frostline-serve 0.2.0 on http://127.0.0.1:', p.stderr.readline())
                self.assertIsNone(p.poll())
            finally:
                p.terminate()
                p.communicate(timeout=5)

    def test_diff_display_values_and_state_markers(self):
        field = {'ref': 'e2', 'kind': 'text-field', 'label': 'Address', 'value': 'localhost',
                 'enabled': False, 'selected': True, 'checked': False}
        self.assertEqual(AD.line(field, with_ref=True), '@e2 [text-field] "localhost" [disabled] [selected] [unchecked]')
        button = dict(field, kind='button', enabled=True, checked=True)
        self.assertEqual(AD.line(button), '[button] "Address" [selected] [checked]')

    def test_snapshot_cap_and_only_published_diff_refs(self):
        raw = [{'i': i, 'cls': 'UIButton', 'button': True, 'label': f'Button {i}', 'c': [1, 1]}
               for i in range(AD.NODE_MAX + 1)]
        snapshot = AD.map_snapshot({'nodes': raw}, 'Test', {})
        self.assertEqual(len(snapshot.nodes), AD.NODE_MAX)
        self.assertTrue(snapshot.truncated)
        diff, tail, issued = AD.settle_diff([], snapshot)
        self.assertEqual(len(diff['lines']), 80)
        self.assertEqual(len(issued), 80)
        self.assertEqual(tail, [])


if __name__ == '__main__':
    unittest.main()
