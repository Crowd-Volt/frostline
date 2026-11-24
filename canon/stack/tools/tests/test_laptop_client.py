"""lab 4: `frostline client --script` installs the laptop client in one command (no repo checkout), checked by sha256."""
import hashlib
import io
import json
import shutil
import os
import subprocess
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
from runpy import run_path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_laptop as L   # noqa: E402


def script(root: Path | None = None) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        L.run(['--script'], root=root, release='test')
    return buf.getvalue()


class LaptopClient(unittest.TestCase):
    def test_client_found_in_repo_layout(self):
        self.assertEqual(L.client_path().name, 'frostline')

    def test_script_installs_the_same_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, HOME=d, FROSTLINE_BIN=d + '/bin')
            r = subprocess.run(['sh', '-s'], input=script(), text=True, capture_output=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(Path(d, 'bin/frostline').read_bytes(), L.client_path().read_bytes())
            self.assertTrue(os.access(Path(d, 'bin/frostline'), os.X_OK))
            self.assertIn('frostline mcp install --client claude --device ', r.stdout)

    def test_the_shipped_extension_is_installed_and_identified(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            kit = Path(d, 'kit')
            client = kit / 'stack/remote/frostline'
            client.parent.mkdir(parents=True)
            shutil.copyfile(L.client_path(), client)
            extension = kit / 'libexec/frostline/frostline-example'
            extension.parent.mkdir(parents=True)
            extension.write_text('#!/bin/sh\nprintf "%s\\n" "$FROSTLINE_CONTEXT $FROSTLINE_DEVICE $*"\n')
            extension.chmod(0o755)
            digest = hashlib.sha256(extension.read_bytes()).hexdigest()
            (kit / 'stack/KIT-FILES.json').write_text(json.dumps({
                'files': {str(extension.relative_to(kit)): digest}
            }))
            env = dict(os.environ, HOME=d, FROSTLINE_BIN=d + '/bin',
                       FROSTLINE_REMOTE_HOME=d + '/contexts', FROSTLINE_REMOTE_CHECK='0')
            result = subprocess.run(['sh', '-s'], input=script(kit), text=True, capture_output=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            installed = Path(d, '.local/libexec/frostline/frostline-example')
            self.assertEqual(installed.read_bytes(), extension.read_bytes())
            command = Path(d, 'bin/frostline')
            version = subprocess.check_output([command, '--client-version'], env=env)
            self.assertEqual(json.loads(version)['extensions'], {'example': digest})
            self.assertEqual(json.loads(version)['release'], 'test')
            self.assertTrue(os.access(installed, os.X_OK))
            installed.write_text('changed')
            version = subprocess.check_output([command, '--client-version'], env=env)
            self.assertEqual(json.loads(version)['extensions'], {})

    def test_installed_rn_uses_normal_verbs_over_forced_ssh(self) -> None:
        with tempfile.TemporaryDirectory(prefix='fl-force-') as d:
            root = Path(d)
            kit = root / 'kit'
            client = kit / 'stack/remote/frostline'
            client.parent.mkdir(parents=True)
            shutil.copyfile(L.client_path(), client)
            extension = kit / 'libexec/frostline/frostline-rn'
            extension.parent.mkdir(parents=True)
            shutil.copy2(TOOLS.parents[1] / 'extensions/rn/frostline-rn', extension)
            digest = hashlib.sha256(extension.read_bytes()).hexdigest()
            (kit / 'stack/KIT-FILES.json').write_text(json.dumps({
                'files': {str(extension.relative_to(kit)): digest}
            }))
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            ssh = bin_dir / 'ssh'
            ssh.write_text(rf"""#!{sys.executable}
import json, os, shlex, sys
command = sys.argv[-1]
argv = shlex.split(command)
assert argv[:3] == ['frostline', '--device', 'alice']
words = argv[3:]
with open({str(root / 'calls')!r}, 'a') as report:
    report.write(json.dumps(words) + '\n')
if words[0] == 'status':
    print(json.dumps({{'ok': True, 'state': 'ended'}}))
elif words[:2] == ['forward', 'address']:
    print(json.dumps({{'ok': True, 'address': '127.150.2.3'}}))
else:
    os.environ['SSH_ORIGINAL_COMMAND'] = command
    sys.path.insert(0, {str(TOOLS)!r})
    import frostline_client_main
    sys.argv = argv
    frostline_client_main.main()
""")
            ssh.chmod(0o755)
            env = dict(os.environ, HOME=d, XDG_STATE_HOME=d + '/state',
                       FROSTLINE_BIN=str(bin_dir), FROSTLINE_REMOTE_HOME=d + '/ctx',
                       PATH=str(bin_dir) + os.pathsep + os.environ['PATH'])
            config = root / 'ctx'
            config.mkdir(mode=0o700)
            (config / 'contexts.json').write_text(json.dumps({
                'contexts': {'forced': {'url': 'ssh://alice@example.invalid'}},
            }))
            env.pop('FROSTLINE_HOST', None)
            env.pop('FROSTLINE_CONTEXT', None)
            env.pop('SSH_ORIGINAL_COMMAND', None)
            installed = subprocess.run(['sh', '-s'], input=script(kit), text=True, capture_output=True, env=env)
            self.assertEqual(installed.returncode, 0, installed.stderr)

            class Packager(BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    data = b'packager-status:running' if self.path == '/status' else b'{}'
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def log_message(self, format: str, *args: object) -> None:
                    pass

            with ThreadingHTTPServer(('127.0.0.1', 0), Packager) as packager:
                server = Thread(target=packager.serve_forever)
                server.start()
                try:
                    result = subprocess.run([
                        bin_dir / 'frostline', '--context', 'forced', '--device', 'alice', 'rn', 'up', 'Example',
                        '--port', str(packager.server_port),
                    ], env=env, text=True, capture_output=True, timeout=20)
                finally:
                    packager.shutdown()
                    server.join()
            self.assertNotEqual(result.returncode, 0, result.stdout)
            reply = json.loads(result.stdout)
            self.assertIn('forward closed before startup', reply['message'], result.stderr)
            calls = [json.loads(line) for line in (root / 'calls').read_text().splitlines()]
            self.assertEqual([call[0] for call in calls], ['status', 'forward', 'forward'])
            self.assertEqual(calls[-1][:2], ['forward', 'agent'])
            forward_log = next((root / 'state').rglob('forward.log'))
            self.assertIn('forward changes require a direct shell', forward_log.read_text().casefold())

    def test_the_installer_refuses_a_shipped_extension_that_differs_from_the_kit(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            kit = Path(d)
            inventory = kit / 'stack/KIT-FILES.json'
            inventory.parent.mkdir()
            inventory.write_text(json.dumps({'files': {'libexec/frostline/frostline-example': '0' * 64}}))
            extension = kit / 'libexec/frostline/frostline-example'
            extension.parent.mkdir(parents=True)
            extension.write_text('different')
            with self.assertRaisesRegex(ValueError, 'does not match kit'):
                L.installer_payload(kit, b'client', 'test')

    def test_installer_stops_when_context_setup_fails(self):
        with tempfile.TemporaryDirectory() as d:
            ssh = Path(d, 'ssh')
            ssh.write_text('#!/bin/sh\nexit 255\n')
            ssh.chmod(0o755)
            env = dict(os.environ, PATH=d + os.pathsep + os.environ['PATH'],
                       FROSTLINE_REMOTE_HOME=d + '/cfg', FROSTLINE_BIN=d + '/bin')
            run = subprocess.run(['sh', '-s', 'ssh://dogfood@box'], input=script(), text=True,
                                 capture_output=True, env=env)
            self.assertEqual(run.returncode, 125)
            self.assertIn('"error": "unreachable"', run.stdout)
            self.assertNotIn('next:  frostline up', run.stdout)
            self.assertNotIn('MCP:', run.stdout)

    def test_registers_the_laptop_transport_and_installs_the_skill(self):
        client = run_path(str(L.client_path()))
        transport = mock.Mock()
        skill = b'---\nname: frostline\n---\n'
        transport.run.return_value = subprocess.CompletedProcess([], 0, stdout=skill)
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': directory}):
            with mock.patch('shutil.which', return_value='/test/claude'), mock.patch('subprocess.run') as register:
                register.return_value = subprocess.CompletedProcess([], 0)
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(client['verb'](transport, {'name': 'box'}, [
                        'mcp', 'install', '--client', 'claude', '--device', 'my-slot',
                    ]), 0)
            transport.run.assert_called_once_with(['skill', '--print'], capture=True, timeout=30)
            command = register.call_args.args[0]
            self.assertEqual(command[:7], ['/test/claude', 'mcp', 'add', '--scope', 'user', 'frostline', '--env'])
            self.assertEqual(command[7], 'FROSTLINE_REMOTE_HOME=' + str(client['HOME'].resolve()))
            self.assertEqual(command[8:], ['--', str(L.client_path()), '--context', 'box', 'mcp', '--device', 'my-slot'])
            self.assertEqual(Path(directory, 'skills/frostline/SKILL.md').read_bytes(), skill)

    def test_mcp_honors_the_explicit_device(self):
        client = run_path(str(L.client_path()))
        transport = mock.Mock()
        proxy = mock.Mock(return_value=0)
        with mock.patch.dict(client['verb'].__globals__, {'mcp_proxy': proxy}):
            self.assertEqual(client['verb'](transport, {'name': 'box', 'team': True, 'user': 'alice'},
                                            ['mcp', '--device', 'my-slot']), 0)
        proxy.assert_called_once_with(transport, {'name': 'box', 'team': True, 'user': 'alice'}, ['--device', 'my-slot'])

    def test_tampered_script_installs_nothing(self):
        s = script()
        i = s.index('FROSTLINE_CLIENT_B64\n') + len('FROSTLINE_CLIENT_B64\n')
        bad = s[:i] + ('A' if s[i] != 'A' else 'B') + s[i + 1:]
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run(['sh', '-s'], input=bad, text=True, capture_output=True, env=dict(os.environ, HOME=d, FROSTLINE_BIN=d + '/bin'))
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(Path(d, 'bin/frostline').exists())

    def test_json_names_the_one_command(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            L.run([])
        self.assertIn('frostline client --script | sh -s ssh://', buf.getvalue())


class PathSeam(unittest.TestCase):
    """tooling r31 (S1): input option files upload, output options fetch, and a laptop flow file runs as its text"""
    def setUp(self):
        self.client = run_path(str(L.client_path()))

    def transport(self):
        t = mock.Mock()
        t.put.return_value = None   # `t.put(...) or remote`: the constructed box path is the answer
        return t

    def test_env_file_and_secrets_values_upload_and_are_rewritten(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d, 'secrets.env')
            env.write_text('TOKEN=x\n')
            t = self.transport()
            ctx = {'home': '/home/alice'}
            rest, fetch = self.client['map_outputs'](t, ctx, 'flow', ['login.yaml', '--env-file', str(env)])
            self.assertEqual(rest[0], 'login.yaml')   # not on this laptop: untouched
            self.assertEqual(rest[1], '--env-file')
            self.assertTrue(rest[2].startswith('/home/alice/.frostline-remote/in/'), rest[2])
            self.assertTrue(rest[2].endswith('/secrets.env'), rest[2])
            self.assertEqual(t.put.call_count, 1)   # the env file, and nothing else (login.yaml is not here)
            self.assertEqual(fetch, [])
            rest, fetch = self.client['map_outputs'](t, ctx, 'up', ['MyApp', '--secrets=%s' % env])
            self.assertTrue(rest[1].startswith('--secrets=/home/alice/.frostline-remote/in/'), rest[1])

    def test_a_missing_input_file_passes_through_for_the_box_to_name(self):
        t = self.transport()
        self.assertIsNone(self.client['map_outputs'](t, {'home': '/h'}, 'flow', ['--env-file', '/not/here.env']))
        t.put.assert_not_called()

    def test_out_opts_still_fetch_and_pass_verbs_are_never_scanned(self):
        t = self.transport()
        got = self.client['map_outputs'](t, {'home': '/h'}, 'report', ['--out', './bundle'])
        self.assertEqual(got[1][0][1], str(Path('./bundle').resolve()))
        self.assertTrue(got[0][1].startswith('/h/.frostline-remote/out/'))
        self.assertIsNone(self.client['map_outputs'](t, {'home': '/h'}, 'tap', ['1', '2']))
        local = self.client['LocalTransport'].__new__(self.client['LocalTransport'])
        self.assertIsNone(self.client['map_outputs'](local, {'home': '/h'}, 'report', ['--out', './b']))



    def test_env_file_over_the_cap_is_refused_before_any_upload(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d, 'big.env')
            with open(env, 'wb') as f:
                f.truncate((1 << 20) + 1)
            t = self.transport()
            with self.assertRaises(self.client['Fail']):
                self.client['map_outputs'](t, {'home': '/h'}, 'flow', ['--env-file', str(env)])
            t.put.assert_not_called()


class PutMode(unittest.TestCase):
    """review: secret uploads (fresh=True) land mode 0600, unlink/refuse planted .part files and symlinks, and non-secret
    uploads (fresh=False, e.g. flow ./f.yaml) stay readable so shared-box flow staging (_copy_flow_tree) keeps them."""
    def _local_ssh(self, client, umask, hook=None):
        cls = client['SshTransport']

        class Local(cls):
            def __init__(self):
                pass

            def _ssh(self, remote_cmd, stdin=None, capture=True, timeout=None):
                if hook is not None:
                    hook(remote_cmd)
                return subprocess.run(['sh', '-c', 'umask %s; %s' % (umask, remote_cmd)], input=stdin,
                                      capture_output=True, timeout=timeout,
                                      stdin=None if stdin is not None else subprocess.DEVNULL)

        return Local()

    def run_put(self, umask, payload, pre_existing=None, fresh=True, expect_mode=0o600):
        client = run_path(str(L.client_path()))
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, 'src.env')
            src.write_bytes(payload)
            remote = str(Path(d, 'box', 'sec', 'secrets.env'))
            if pre_existing is not None:
                Path(remote).parent.mkdir(parents=True)
                Path(remote).write_bytes(payload)
                os.chmod(remote, pre_existing)
            got = self._local_ssh(client, umask).put(str(src), remote, fresh=fresh)
            self.assertTrue(Path(got).is_file())
            self.assertEqual(Path(got).read_bytes(), payload)
            self.assertEqual(os.stat(got).st_mode & 0o777, expect_mode)
            if fresh:
                self.assertEqual(os.stat(Path(got).parent).st_mode & 0o777, 0o700)
                self.assertTrue(Path(got).parent.name.startswith('s.'))
            self.assertFalse(Path(got + '.part').exists())

    def test_mode_600_under_a_002_login_umask(self):
        self.run_put('002', b'TOKEN=x\n', fresh=True, expect_mode=0o600)

    def test_mode_600_under_a_022_login_umask(self):
        self.run_put('022', b'TOKEN=x\n', fresh=True, expect_mode=0o600)

    def test_a_fresh_upload_uses_new_0700_dir_regardless_of_loose_older_file(self):
        self.run_put('022', b'TOKEN=x\n', pre_existing=0o644, fresh=True, expect_mode=0o600)

    def test_non_secret_flow_upload_is_readable_and_survives_flow_staging(self):
        client = run_path(str(L.client_path()))
        import frostline_client_main as CM
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, 'login.yaml')
            src.write_text('appId: x\n---\n- tapOn: Go\n')
            remote = Path(d, 'box', 'in', 'abc', 'login.yaml')
            got = self._local_ssh(client, '022').put(str(src), str(remote), fresh=False)
            self.assertEqual(got, str(remote))
            self.assertEqual(os.stat(remote).st_mode & 0o777, 0o644)
            stage = Path(d, 'stage')
            CM._copy_flow_tree(remote.parent, stage)
            self.assertTrue((stage / 'login.yaml').is_file())
            self.assertEqual((stage / 'login.yaml').read_text(), src.read_text())

    def test_two_concurrent_uploads_of_same_path_use_distinct_private_dirs(self):
        client = run_path(str(L.client_path()))
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, 'secrets.env')
            src.write_bytes(b'TOKEN=shared-path\n')
            spool = str(Path(d, 'box', 'sec'))
            t1 = self._local_ssh(client, '022')
            t2 = self._local_ssh(client, '022')
            dirs1, dirs2 = [], []
            p1 = t1.put_secret(str(src), spool, on_dir=lambda sd, nm: dirs1.append((sd, nm)))
            p2 = t2.put_secret(str(src), spool, on_dir=lambda sd, nm: dirs2.append((sd, nm)))
            self.assertNotEqual(Path(p1).parent, Path(p2).parent)
            self.assertEqual(os.stat(Path(p1).parent).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(Path(p2).parent).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(p1).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(p2).st_mode & 0o777, 0o600)
            # Removing upload 1 leaves upload 2 intact until upload 2 cleans up
            t1.remove_secret_dir(*dirs1[0])
            self.assertFalse(Path(dirs1[0][0]).exists())
            self.assertTrue(Path(p2).is_file())
            self.assertEqual(Path(p2).read_bytes(), b'TOKEN=shared-path\n')
            t2.remove_secret_dir(*dirs2[0])
            self.assertFalse(Path(dirs2[0][0]).exists())

    def test_interrupt_mid_stream_during_put_removes_part_and_private_dir(self):
        client = run_path(str(L.client_path()))
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, 'secrets.env')
            src.write_bytes(b'A' * 64)
            remote_home = Path(d, 'remote-home')
            ctx = {'home': str(remote_home)}
            writes = [0]

            def interrupt_on_second_chunk(cmd):
                if 'cat >> ./' in cmd:
                    writes[0] += 1
                    raise KeyboardInterrupt('mid-stream kill')

            t = self._local_ssh(client, '022', hook=interrupt_on_second_chunk)
            t.CHUNK = 32   # force two chunks so chunk 1 lands on disk before interrupt on chunk 2
            t.run = mock.Mock(return_value=mock.Mock(returncode=0))
            with self.assertRaises(KeyboardInterrupt):
                client['verb'](t, ctx, ['flow', '--env-file', str(src)])
            self.assertEqual(writes[0], 1)
            sec_dir = remote_home / '.frostline-remote' / 'sec'
            self.assertEqual(list(sec_dir.iterdir()), [], 'partial file or private dir lingered after mid-stream interrupt')

    def test_uploaded_secrets_are_deleted_and_cleanup_failures_are_surfaced(self):
        client = run_path(str(L.client_path()))
        for outcome in ('ok', 'fail', 'interrupt'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as d:
                envf = Path(d, 's.env')
                envf.write_text('TOKEN=supersecret\n')
                remote_root = Path(d, 'remote-home')
                t = self._local_ssh(client, '022')
                ctx = {'home': str(remote_root)}
                if outcome == 'ok':
                    t.run = mock.Mock(return_value=mock.Mock(returncode=0))
                    rc = client['verb'](t, ctx, ['flow', '--env-file', str(envf)])
                    self.assertEqual(rc, 0)
                elif outcome == 'fail':
                    t.run = mock.Mock(return_value=mock.Mock(returncode=7))
                    rc = client['verb'](t, ctx, ['flow', '--env-file', str(envf)])
                    self.assertEqual(rc, 7)
                else:
                    t.run = mock.Mock(side_effect=KeyboardInterrupt())
                    with self.assertRaises(KeyboardInterrupt):
                        client['verb'](t, ctx, ['flow', '--env-file', str(envf)])
                sec_dir = remote_root / '.frostline-remote' / 'sec'
                self.assertEqual(list(sec_dir.iterdir()), [], 'secret dir lingered after %s' % outcome)

        # Remote remove exit failure is surfaced (not silently swallowed)
        with tempfile.TemporaryDirectory() as d:
            envf = Path(d, 's.env')
            envf.write_text('TOKEN=supersecret\n')
            remote_root = Path(d, 'remote-home')
            t = self._local_ssh(client, '022')
            t.run = mock.Mock(return_value=mock.Mock(returncode=0))
            t.remove_secret_dir = mock.Mock(side_effect=client['Fail']('cleanup', 'permission denied'))
            import io
            err = io.StringIO()
            with mock.patch.object(sys, 'stderr', err):
                rc = client['verb'](t, {'home': str(remote_root)}, ['flow', '--env-file', str(envf)])
            self.assertNotEqual(rc, 0)
            self.assertIn('secret cleanup failed', err.getvalue())
            self.assertIn('permission denied', err.getvalue())

    def test_no_digest_in_ssh_argv_and_newline_filenames_escaped_in_progress(self):
        import io
        client = run_path(str(L.client_path()))
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, 'bad\nforged.env')
            payload = b'PIN=1234\n'
            src.write_bytes(payload)
            digest = client['file_sha256'](str(src))
            cmds = []
            t = self._local_ssh(client, '022', hook=cmds.append)
            spool = str(Path(d, 'box', 'sec'))
            err = io.StringIO()
            with mock.patch.object(sys, 'stderr', err):
                got = t.put_secret(str(src), spool)
            self.assertTrue(Path(got).is_file())
            self.assertFalse(any(digest in c for c in cmds), 'secret digest leaked into remote argv: %r' % cmds)
            lines = [l for l in err.getvalue().splitlines() if l]
            self.assertEqual(len(lines), 1, 'raw newline split progress line: %r' % err.getvalue())
            self.assertIn('\\n', lines[0])

    def test_http_delete_returns_200_and_reclaims_empty_dir_and_server_expiry_sweeps_abandoned_uploads(self):
        import frostline_serve as FS
        import http.client
        import json
        import threading
        import time
        with tempfile.TemporaryDirectory() as d:
            spool = Path(d, 'spool')
            spool.mkdir(mode=0o700)
            tok_dir = spool / 'tok1' / 'up' / 'deadbeef'
            tok_dir.mkdir(parents=True, mode=0o700)
            secret = tok_dir / 's.env'
            secret.write_bytes(b'TOKEN=1\n')
            os.chmod(secret, 0o600)

            # (1) Server-side expiry: keeps when live session active, sweeps when > 1 h old and no live session
            old_t = time.time() - 7200
            os.utime(secret, (old_t, old_t))
            os.utime(tok_dir, (old_t, old_t))
            self.assertEqual(FS.sweep_expired_uploads(spool, ttl_s=3600, has_live_session=lambda: True), [])
            self.assertTrue(secret.is_file())
            fresh_dir = spool / 'tok1' / 'up' / 'cafebabe'
            fresh_dir.mkdir(parents=True, mode=0o700)
            (fresh_dir / 'f.env').write_bytes(b'FRESH=1\n')
            removed = FS.sweep_expired_uploads(spool, ttl_s=3600, has_live_session=lambda: False)
            self.assertEqual(removed, [str(tok_dir)])
            self.assertFalse(tok_dir.exists())
            self.assertTrue((fresh_dir / 'f.env').is_file())

            # (2) Real HTTP DELETE /v1/files returns 200 {"ok": true} and removes file + empty per-upload dir
            tok = 'test-token-r32'
            tok_hash = FS.hashlib.sha256(tok.encode()).hexdigest()
            conf_dir = Path(d, 'conf')
            conf_dir.mkdir(mode=0o700)
            tokens_file = conf_dir / 'tokens.json'
            tokens_file.write_text(json.dumps({tok_hash: {'name': 'tok1', 'scopes': ['install', 'drive'], 'devices': []}}))
            os.chmod(tokens_file, 0o600)
            with mock.patch.object(FS, 'CONF', conf_dir), \
                    mock.patch.object(FS, 'SPOOL', spool), \
                    mock.patch.object(FS, 'TOKENS', tokens_file), \
                    mock.patch.object(FS, 'MIN_FREE', 0), \
                    mock.patch.object(FS, 'AUDIT', conf_dir / 'audit.jsonl'):
                srv = FS.Server(('127.0.0.1', 0), FS.H)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                    c.request('POST', '/v1/upload?name=s.env&fresh=1', body=b'TOKEN=abc\n',
                              headers={'Authorization': 'Bearer ' + tok, 'Content-Type': 'application/octet-stream'})
                    r1 = c.getresponse()
                    b1 = json.loads(r1.read())
                    c.close()
                    self.assertEqual(r1.status, 200, b1)
                    up_path = Path(b1['path'])
                    self.assertTrue(up_path.is_file())
                    self.assertEqual(os.stat(up_path.parent).st_mode & 0o777, 0o700)
                    c2 = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                    c2.request('DELETE', '/v1/files?path=' + str(up_path), headers={'Authorization': 'Bearer ' + tok})
                    r2 = c2.getresponse()
                    b2 = json.loads(r2.read())
                    c2.close()
                    self.assertEqual(r2.status, 200, b2)
                    self.assertEqual(b2, {'ok': True})
                    self.assertFalse(up_path.exists())
                    self.assertFalse(up_path.parent.exists(), 'empty per-upload dir was not reclaimed')
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_http_transport_put_accepts_fresh_and_remove_cleans_up(self):
        import json
        client = run_path(str(L.client_path()))
        t = object.__new__(client['HttpTransport'])
        calls = []

        def fake_req(method, path, body=None, ct=None, ok_codes=(200,)):
            calls.append((method, path, body))
            if method == 'POST':
                return 200, json.dumps({'path': '/spool/up/abcd/s.env'}).encode()
            return 200, b'{"ok":true}'

        t._req = fake_req
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, 's.env')
            src.write_bytes(b'A=1\n')
            got = t.put(str(src), '/ignored/s.env', fresh=True)
            self.assertEqual(got, '/spool/up/abcd/s.env')
            t.remove(got)
        self.assertEqual(calls[0][0], 'POST')
        self.assertIn('name=s.env', calls[0][1])
        self.assertIn('fresh=1', calls[0][1])
        self.assertEqual(calls[1][0], 'DELETE')
        self.assertIn('/v1/files?path=', calls[1][1])

    def test_non_file_env_option_does_not_fall_through_to_sync_tree(self):
        client = run_path(str(L.client_path()))
        with tempfile.TemporaryDirectory() as d:
            sub = Path(d, 'dir')
            sub.mkdir()
            t = mock.Mock()
            t.put.return_value = None
            got = client['map_outputs'](t, {'home': '/h'}, 'flow', ['--env-file', str(sub)])
            self.assertIsNone(got)
            t.sync_tree.assert_not_called()
            t.put.assert_not_called()


if __name__ == '__main__':
    unittest.main()
