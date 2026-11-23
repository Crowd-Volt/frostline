"""Item 3 (agent-loop lane): `frostline run` sandboxed code mode, typed broker, canary probes, limit proofs,
policy rulings, journal rows, admin `sandbox install`, and MCP core integration."""
import contextlib
import fcntl
import io
import json
import os
import socket
import stat
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))

import frostline_run as RUN
import frostline_mcp_member as MM



def _root_lstat(path):
    """lstat for a root-owned 0644 policy file inside a root-owned 0755 directory; the parsing stays real."""
    kind, mode = (stat.S_IFDIR, 0o755) if path.is_dir() else (stat.S_IFREG, 0o644)
    return os.stat_result((kind | mode, 0, 0, 1, 0, 0, 3, 0, 0, 0))


class PolicyAndAdmin(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.env = mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.td.name})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_single_owner_on_team_off_by_default(self):
        missing = Path(self.td.name) / 'no-such-policy'
        ok_s, _, src_s = RUN.policy_status(multi_user=False, policy_file=missing)
        self.assertTrue(ok_s)
        self.assertEqual(src_s, 'single-default-on')
        ok_t, msg_t, src_t = RUN.policy_status(multi_user=True, policy_file=missing)
        self.assertFalse(ok_t)
        self.assertEqual(src_t, 'team-default-off')
        self.assertIn(str(missing), msg_t)

    def test_policy_file_validates_owner_mode_and_content(self):
        p = Path(self.td.name) / 'run-policy'
        p.write_text('on\n')
        os.chmod(p, 0o644)
        # Non-root owner fails closed when uid != 0
        if os.geteuid() != 0:
            ok, msg, _ = RUN.policy_status(multi_user=True, policy_file=p)
            self.assertFalse(ok)
            self.assertIn('root-owned', msg)

        # Simulate root-owned 0644 file for on / off / garbage / group-writable
        fake_stat_ok = os.stat_result((stat.S_IFREG | 0o644, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        fake_stat_w = os.stat_result((stat.S_IFREG | 0o664, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        parent = os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        with mock.patch.object(Path, 'lstat', side_effect=[parent, fake_stat_ok] * 3):
            self.assertEqual(RUN.policy_status(True, p)[:1], (True,))
            p.write_text('off\n')
            self.assertEqual(RUN.policy_status(False, p)[:1], (False,))
            p.write_text('maybe\n')
            self.assertEqual(RUN.policy_status(True, p)[:1], (False,))
        with mock.patch.object(Path, 'lstat', side_effect=[parent, fake_stat_w]):
            self.assertEqual(RUN.policy_status(True, p)[:1], (False,))

        # Symlink fails closed
        link = Path(self.td.name) / 'run-link'
        link.symlink_to(p)
        with mock.patch.object(Path, 'lstat', side_effect=[parent, link.lstat()]):
            ok_l, msg_l, _ = RUN.policy_status(True, link)
        self.assertFalse(ok_l)
        self.assertIn('symlink', msg_l)

    def test_no_unsandboxed_fallback_when_bwrap_missing(self):
        missing = Path(self.td.name) / 'no-bwrap'
        res = RUN.run_script('print(1)', lambda *a: {'ok': True}, multi_user=False,
                             policy_file=Path(self.td.name) / 'no-pol',
                             bwrap_copy=missing, bwrap_stock=missing, journal=False)
        self.assertFalse(res['ok'])
        self.assertEqual(res['error'], 'sandbox-unavailable')
        self.assertIn('no unsandboxed fallback', res['message'])

    def test_preflight_errors_share_the_result_budget(self):
        cli = mock.Mock()
        long_error = 'Ω' * 2550
        for policy, check, error in (
            ((False, long_error, 'policy-error'), (None, {}), 'disabled'),
            ((True, '', 'single-default-on'), (None, {'error': long_error}), 'sandbox-unavailable'),
        ):
            with self.subTest(error=error), mock.patch.object(RUN, 'policy_status', return_value=policy), \
                    mock.patch.object(RUN, 'selfcheck', return_value=check):
                result = RUN.run_script('print(1)', cli, out_tokens=256)
                self.assertEqual(result['error'], error)
                self.assertTrue(result['truncated'])
                self.assertLessEqual(RUN.result_size(result), 256)
        cli.assert_not_called()

    def test_caller_permission_error_shares_the_result_budget(self):
        import frostline_client as client
        import frostline_svc as svc
        import frostline_users as users

        output = io.StringIO()
        with mock.patch.object(svc, 'refuse_service_account'), mock.patch.object(users, 'multi_user', return_value=True), \
                mock.patch.object(RUN, 'policy_status', return_value=(True, '', 'explicit-on')), \
                mock.patch.object(client, 'run_device', side_effect=ValueError('Ω' * 2550)), \
                mock.patch.object(RUN, 'run_script') as script, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            rc = client.run_as_caller(['run', '-c', 'print(1)', '--out-tokens', '256'], True, False)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(output.getvalue())['error'], 'permission')
        self.assertLessEqual(len(output.getvalue().rstrip().encode()), 256)
        script.assert_not_called()

    def test_minimum_budget_covers_the_full_failure_record(self):
        result = RUN.cap_result(dict(ok=False, cmd='run', run_id='r-0123456789ab', stdout='Ω' * 200,
                                     calls=2000, trace=[{'verb': 'rows', 'ms': 98}] * 2000, truncated=False,
                                     wall_ms=123456.7, error='E' * 40, message='Ω' * 2500, line=10), 256)
        self.assertFalse(result['ok'])
        self.assertTrue(result['truncated'])
        self.assertEqual(result['error'], 'E' * 40)
        self.assertEqual(result['trace_omitted'] + len(result['trace']), 2000)
        self.assertLessEqual(RUN.result_size(result), 256)

    def test_missing_libseccomp_symbol_is_sandbox_unavailable(self):
        cli = mock.Mock()
        library = mock.Mock()
        del library.seccomp_export_bpf
        bwrap = Path('/usr/bin/bwrap')
        with mock.patch.object(RUN.ctypes, 'CDLL', return_value=library), \
                mock.patch.object(RUN, 'find_bwrap_candidates', return_value=[bwrap]), \
                mock.patch.object(RUN.subprocess, 'Popen') as popen:
            canary = RUN.run_canary(bwrap)
            self.assertFalse(canary['ok'])
            self.assertIn('seccomp_export_bpf', canary['error'])
            result = RUN.run_script('print(1)', cli, policy_file=Path(self.td.name) / 'no-policy')
            with mock.patch.object(RUN, 'selfcheck', return_value=(bwrap, {'ok': True})):
                launch = RUN.run_script('print(1)', cli, policy_file=Path(self.td.name) / 'no-policy')
        for refused in (result, launch):
            self.assertEqual(refused['error'], 'sandbox-unavailable')
            self.assertIn('seccomp_export_bpf', refused['message'])
        popen.assert_not_called()
        cli.assert_not_called()

    def test_sandbox_install_idempotent_and_doctor_detects_stale_copy(self):
        src = Path(self.td.name) / 'fake-bwrap'
        src.write_bytes(b'#!/bin/sh\necho bwrap-v1\n')
        os.chmod(src, 0o755)
        dst = Path(self.td.name) / 'opt/bin/frostline-bwrap'
        prof = Path(self.td.name) / 'etc/apparmor.d/opt.frostline.bin.frostline-bwrap'

        if os.geteuid() != 0:
            denied = RUN.sandbox_install(bwrap_src=src, bwrap_dst=dst, profile_dst=prof, check_root=True)
            self.assertFalse(denied['ok'])
            self.assertEqual(denied['error'], 'permission')

        res1 = RUN.sandbox_install(bwrap_src=src, bwrap_dst=dst, profile_dst=prof, run_parser=False, check_root=False)
        self.assertTrue(res1['ok'])
        self.assertEqual(dst.read_bytes(), src.read_bytes())
        self.assertEqual(prof.read_text(), RUN.APPARMOR_TEXT)
        # Idempotent second install
        res2 = RUN.sandbox_install(bwrap_src=src, bwrap_dst=dst, profile_dst=prof, run_parser=False, check_root=False)
        self.assertTrue(res2['ok'])

        chk = RUN.doctor_sandbox_check(multi_user=False, bwrap_copy=dst, bwrap_stock=src,
                                       policy_file=Path(self.td.name) / 'no-pol', run_check=False)
        self.assertFalse(chk['bwrap_copy_stale'])
        self.assertIn('SSH keys', chk['gated_keys'])
        self.assertEqual(stat.S_IMODE(dst.stat().st_mode), 0o750)
        # Simulate distro update to /usr/bin/bwrap
        src.write_bytes(b'#!/bin/sh\necho bwrap-v2\n')
        chk2 = RUN.doctor_sandbox_check(multi_user=False, bwrap_copy=dst, bwrap_stock=src,
                                        policy_file=Path(self.td.name) / 'no-pol', run_check=False)
        self.assertTrue(chk2['bwrap_copy_stale'])
        self.assertTrue(chk2['warnings'])
        bin_path, refused = RUN.selfcheck(bwrap_copy=dst, bwrap_stock=src)
        self.assertIsNone(bin_path)
        self.assertIn('differs from the distro binary', refused['error'])


class BrokerAllowlistAndJournal(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.jpath = Path(self.td.name) / 'journal.jsonl'
        self.env = mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.td.name, 'FROSTLINE_JOURNAL': str(self.jpath)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_broker_refuses_disallowed_ops_and_paths_and_logs_journal(self):
        seen = []

        def fake_cli(argv, run_id):
            seen.append((argv, run_id))
            if 'look' in argv:
                return {'ok': True, 'rows': [{'ref': '@e1~s1', 'role': 'button', 'label': 'Past', 'c': [201.0, 822.0]}]}
            return {'ok': True, 'settled': True, 'settle_ms': 120}

        for bad in (
            {'op': 'exec', 'args': {'argv': ['id']}},
            {'op': 'add', 'args': {'source': '/etc/passwd'}},
            {'op': 'flow', 'args': {'file': '/tmp/x.yaml'}},
            {'op': 'recipe', 'args': {'name': '../secret'}},
            {'op': 'recipe', 'args': {'name': '/etc/passwd'}},
            {'op': 'svc', 'args': {'action': 'up', 'name': 'two words'}},
            {'op': 'take', 'args': {'action': 'stop', 'dir': '/tmp/not-mine'}},
        ):
            b = RUN.Broker(fake_cli, run_id='r-test1', device='d1', max_calls=10, journal=True)
            r = b.handle(bad)
            self.assertFalse(r['ok'], bad)
            self.assertEqual(r['error'], 'usage', bad)
            self.assertEqual(b.handle({'op': 'rows'})['error'], 'run-stopped')
        self.assertEqual(seen, [])   # NONE of the hostile calls reached the CLI!

        # Allowed typed calls succeed and write journal rows
        b = RUN.Broker(fake_cli, run_id='r-test1', device='d1', max_calls=10, journal=True)
        r1 = b.handle({'op': 'recipe', 'args': {'name': 'open-dev'}})
        self.assertTrue(r1['ok'])
        self.assertEqual(seen[-1][0], ['--json', '--device', 'd1', 'recipe', 'open-dev'])
        self.assertEqual(seen[-1][1], 'r-test1')

        jrows = [json.loads(l) for l in self.jpath.read_text().splitlines()]
        self.assertEqual(len(jrows), 8)   # 7 refused + 1 ok
        self.assertTrue(all(row['kind'] == 'run_call' and row['run_id'] == 'r-test1' for row in jrows))

    def test_named_operations_reject_trailing_newlines(self):
        cli = mock.Mock()
        for op, args in (('recipe', {'name': 'ok\n'}), ('svc', {'action': 'up', 'name': 'a\n'}),
                         ('key', {'name': 'a\n'})):
            broker = RUN.Broker(cli, run_id='r-test', journal=False)
            self.assertEqual(broker.handle({'op': op, 'args': args})['error'], 'usage')
        cli.assert_not_called()

    def test_deep_broker_frame_is_a_validation_error(self):
        frame = b'[' * 30000 + b']' * 30000
        sock = mock.Mock()
        sock.recv.side_effect = [struct.pack('!I', len(frame)), frame]
        old_limit = sys.getrecursionlimit()
        self.addCleanup(sys.setrecursionlimit, old_limit)
        sys.setrecursionlimit(1000)
        with self.assertRaisesRegex(ValueError, 'nesting'):
            RUN.recv_frame(sock)

    def test_run_recipe_variables_need_a_header_declaration(self):
        import frostline_recipes as recipes
        recipe = self.jpath.with_suffix('.yaml')
        recipe.write_text('appId: example\nenv:\n  LABEL: Default\n---\n- assertVisible: ${LABEL}\n')
        recipes.check_run_env({'file': recipe}, ['-e', 'LABEL=New value'])
        with self.assertRaisesRegex(recipes.RecipeError, 'variables declared'):
            recipes.check_run_env({'file': recipe}, ['-e', 'PATH=/foo'])

    def test_member_mcp_preserves_the_complete_result_cap(self):
        result = RUN.cap_result(dict(ok=True, cmd='run', run_id='test', stdout='Ω' * 200,
                                     calls=0, trace=[], truncated=False, wall_ms=1), 256)
        invoke = mock.Mock(return_value=mock.Mock(stdout=json.dumps(result).encode(), returncode=0))
        request = {'id': 1, 'method': 'tools/call', 'params': {
            'name': 'run', 'arguments': {'script': 'print(1)', 'out_tokens': 256}}}
        response = json.loads(MM.local_reply(request, invoke, None))
        content = response['result']['content'][0]['text']
        self.assertEqual(json.loads(content), result)
        self.assertLessEqual(len(content.encode()), 256)

    def test_member_devices_up_counts_own_live_devices_only(self):
        import frostline_client as client
        rows = {'devices': [
            {'device': 'a', 'owner': 'sam', 'state': 'ready'}, {'device': 'b', 'owner': 'sam', 'state': 'launching'},
            {'device': 'c', 'owner': 'sam', 'state': 'ended'}, {'device': 'd', 'owner': 'lee', 'state': 'ready'},
            {'device': 'e', 'owner': 'sam', 'state': 'orphaned'}, {'device': 'bg', 'owner': None, 'internal': True, 'state': 'ready'},
            {'device': None, 'owner': None, 'state': 'ready'}]}
        self.assertEqual(client.member_devices_up(rows, 'sam'), 3)   # a, b and the owner-less solo session
        self.assertEqual(client.member_devices_up({}, 'sam'), 1)
        self.assertEqual(client.member_devices_up({'devices': [{'device': 'd', 'owner': 'lee', 'state': 'ready'}]}, 'sam'), 1)

    def test_mcp_run_passes_wait_and_the_core_schema_has_it(self):
        import frostline_mcp as mcp
        argv, data = mcp.run_input({'script': 'print(1)', 'timeout': 5, 'wait': 30})
        self.assertEqual(argv[:2], ['run', '-'])
        self.assertIn('--wait=30', argv)
        schema = next(schema for tool, _, schema in mcp.TOOLS if tool == 'run')
        self.assertIn('wait', schema['properties'])

    def test_run_cli_wait_restarts_the_inner_call_deadline_when_the_run_starts(self):
        import frostline_client as client
        import frostline_svc as svc
        import frostline_users as users
        seen = {}

        def fake_run(script, exec_cli, **kw):
            seen.update(kw)
            kw['on_start']()
            return {'ok': True, 'cmd': 'run', 'stdout': '', 'calls': 0, 'trace': [], 'truncated': False, 'wall_ms': 1}
        with mock.patch.object(svc, 'refuse_service_account'), mock.patch.object(users, 'multi_user', return_value=False), \
                mock.patch.object(RUN, 'run_script', side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = client.run_as_caller(['run', '-c', 'console.log(1)', '--wait', '7', '--timeout', '5',
                                       '--engine=goru', '--lang', 'js'], True, False)
        self.assertEqual(rc, 0)
        self.assertEqual(seen['wait'], '7')
        self.assertEqual((seen['engine'], seen['lang']), ('goru', 'js'))
        self.assertTrue(callable(seen['devices_up']) and callable(seen['on_start']))

    def test_goru_requires_worker_and_keeps_team_default_off(self):
        cli = mock.Mock()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(RUN, 'selfcheck') as bwrap:
            options = dict(engine='goru', lang='js', device='fake', policy_file=Path(root) / 'policy',
                           goru_bin=Path(root) / 'missing-worker')
            self.assertEqual(RUN.run_script('0', cli, multi_user=True, **options)['error'], 'disabled')
            self.assertEqual(RUN.run_script('0', cli, **options)['error'], 'sandbox-unavailable')
        bwrap.assert_not_called()
        cli.assert_not_called()

    def test_goru_never_launches_an_unverified_executable(self):
        """Security review of the goru stack, finding 1: a staged executable at the worker path is not run."""
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / 'ran'
            worker = Path(root) / 'frostline-goru'
            worker.write_text('#!/bin/sh\ntouch %s\n' % marker)
            worker.chmod(0o755)
            res = RUN.run_script('console.log(1)', lambda *a: {'ok': True}, engine='goru', lang='js', device='fake',
                                 policy_file=Path(root) / 'policy', goru_bin=worker, journal=False)
            self.assertEqual(res['error'], 'sandbox-unavailable')
            self.assertFalse(marker.exists())

    def test_team_policy_on_does_not_enable_goru_without_its_own_word(self):
        cli = mock.Mock()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(RUN, 'selfcheck') as bwrap:
            policy = Path(root) / 'run' / 'policy'
            policy.parent.mkdir()
            options = dict(engine='goru', lang='js', device='fake', policy_file=policy,
                           goru_bin=Path(root) / 'missing-worker')
            # The policy file must be root-owned: fake only the ownership, never the parsing.
            for text, want in (('on', 'disabled'), ('on goru', 'sandbox-unavailable'), ('off goru', 'disabled'),
                               ('on goru extra', 'disabled')):
                policy.write_text(text + '\n')
                with mock.patch.object(Path, 'lstat', _root_lstat):
                    got = RUN.run_script('0', cli, multi_user=True, **options)['error']
                self.assertEqual(got, want, text)
            # A single-owner install keeps goru on by default and on with a plain 'on'.
            policy.write_text('on\n')
            with mock.patch.object(Path, 'lstat', _root_lstat):
                self.assertEqual(RUN.run_script('0', cli, multi_user=False, **options)['error'], 'sandbox-unavailable')
        bwrap.assert_not_called()
        cli.assert_not_called()

    def test_mcp_member_routes_run_and_keeps_run_show_on_service(self):
        self.assertTrue(MM.member_tool('run', {'script': 'print(1)'}))
        self.assertTrue(MM.member_tool('cli', {'argv': ['run', '-c', 'print(1)']}))
        self.assertFalse(MM.member_tool('cli', {'argv': ['run', 'show']}))
        self.assertFalse(MM.member_tool('cli', {'argv': ['run', 'list']}))


class SandboxCanaryAndLimits(unittest.TestCase):
    """Committed canary probes and hostile-script limit proofs against real bubblewrap."""

    @classmethod
    def setUpClass(cls):
        cls.bwrap, result = RUN.selfcheck()
        if cls.bwrap is None:
            raise AssertionError('sandbox containment tests require bubblewrap: %s' % result['error'])

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.jpath = Path(self.td.name) / 'journal.jsonl'
        self.env = mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.td.name, 'FROSTLINE_JOURNAL': str(self.jpath)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.no_pol = Path(self.td.name) / 'no-policy'

    def _run(self, script, exec_cli=None, **kw):
        if exec_cli is None:
            exec_cli = lambda argv, rid: {'ok': True, 'rows': []}
        return RUN.run_script(script, exec_cli, multi_user=False, policy_file=self.no_pol, **kw)

    def test_01_canary_all_probes_pass(self):
        res = RUN.run_canary(self.bwrap)
        self.assertTrue(res['ok'], res)
        expected = {'home_absent', 'host_etc_absent', 'usr_readonly', 'no_network_external',
                    'no_network_host_loopback', 'no_new_privs', 'zero_caps', 'isolated_pids',
                    'clean_env', 'no_sudo', 'rlimit_fsize_zero', 'readonly_/'}
        self.assertTrue(expected.issubset(set(res['probes'])), res['probes'])
        for name in expected:
            self.assertTrue(res['probes'][name]['pass'], (name, res['probes'][name]))

    def test_02_founder_three_line_script_and_journal_rows(self):
        calls = []

        def fake_cli(argv, rid):
            calls.append((argv, rid))
            if 'tap-label' in argv:
                return {'ok': True, 'settled': True, 'settle_ms': 140}
            if 'tap' in argv:
                return {'ok': True, 'settled': True, 'settle_ms': 90}
            if 'look' in argv:
                return {'ok': True, 'rows': [
                    {'ref': '@e1~s2', 'role': 'button', 'label': 'Past', 'c': [201.0, 822.0]},
                    {'ref': '@e2~s2', 'role': 'button', 'label': 'Buy', 'c': [100.0, 700.0]},
                ]}
            return {'ok': True}

        script = (
            'd.tap(201, 90); d.tap("Past", wait=30)\n'
            'for r in d.rows("buttons"): print(r.label[:90], r.c)\n'
        )
        res = self._run(script, fake_cli)
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['calls'], 3)
        self.assertIn('Past [201.0, 822.0]', res['stdout'])
        self.assertIn('Buy [100.0, 700.0]', res['stdout'])
        self.assertEqual([t['verb'] for t in res['trace']], ['tap', 'tap', 'rows'])
        # Journal has 3 inner call rows + 1 run summary row
        jrows = [json.loads(l) for l in self.jpath.read_text().splitlines()]
        self.assertEqual(len(jrows), 4)
        self.assertEqual([r['kind'] for r in jrows], ['run_call', 'run_call', 'run_call', 'run'])

    def test_03_process_limit(self):
        script_live = (
            'import os, time\n'
            'pids = []\n'
            'try:\n'
            '    for _ in range(12):\n'
            '        pid = os.fork()\n'
            '        if pid == 0:\n'
            '            time.sleep(1)\n'
            '            os._exit(0)\n'
            '        pids.append(pid)\n'
            'except OSError as e:\n'
            '    print("blocked", type(e).__name__, len(pids))\n'
        )
        res = self._run(script_live, timeout=10, nproc_limit=8)
        self.assertIn('blocked', res['stdout'], res)

    def test_04_limit_memory_hog(self):
        res = self._run('a = bytearray(2 * 1024 * 1024 * 1024)\nprint(len(a))', timeout=10)
        self.assertFalse(res['ok'])
        self.assertEqual((res['error'], res['exception']), ('script-error', 'MemoryError'))

    def test_05_limit_cpu_busy_loop(self):
        res = self._run('x = 0\nwhile True:\n    x += 1\n', timeout=15, cpu_s=1)
        self.assertFalse(res['ok'])
        self.assertEqual(res['error'], 'cpu-limit')

    def test_06_limit_call_2001(self):
        res = self._run('for i in range(2001): d.rows()\n', timeout=30)
        self.assertFalse(res['ok'])
        self.assertEqual(res['error'], 'call-limit')
        self.assertEqual(res['calls'], 2000)

    def test_07_limit_output_cap(self):
        res = self._run('for i in range(500): print("A" * 50)\n', out_tokens=256, timeout=10)
        self.assertTrue(res['ok'])
        self.assertTrue(res['truncated'])
        self.assertLessEqual(RUN.result_size(res), 256)
        self.assertTrue(res['stdout'])

    def test_trace_and_stdout_share_the_budget(self):
        script = 'for i in range(2000): d.rows()\nprint("done")'
        result = self._run(script, out_tokens=512, timeout=30)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['calls'], 2000)
        self.assertTrue(result['truncated'])
        self.assertLessEqual(RUN.result_size(result), 512)
        self.assertEqual(result['trace_omitted'] + len(result['trace']), 2000)

    def test_08_limit_network_and_paths_blocked(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(('127.0.0.1', 0))
        srv.listen(4)
        self.addCleanup(srv.close)
        port = srv.getsockname()[1]
        script = (
            'import os, socket\n'
            'for label, fn in [\n'
            '    ("ext", lambda: socket.create_connection(("192.0.2.1", 80), timeout=1)),\n'
            '    ("lo", lambda: socket.create_connection(("127.0.0.1", %d), timeout=1)),\n'
            '    ("home", lambda: os.listdir(%r)),\n'
            '    ("etc", lambda: open("/etc/hostname").read(1)),\n'
            '    ("usr", lambda: open("/usr/.p", "w").write("x")),\n'
            '    ("tmp", lambda: (lambda f: (f.write(b"x"*64), f.flush(), f.close()))(open("/tmp/p", "wb"))),\n'
            ']:\n'
            '    try:\n'
            '        fn()\n'
            '        print(label, "ESCAPED")\n'
            '    except Exception as e:\n'
            '        print(label, "BLOCKED", type(e).__name__)\n'
        ) % (port, str(Path.home()))
        res = self._run(script, timeout=10)
        self.assertTrue(res['ok'], res)
        self.assertNotIn('ESCAPED', res['stdout'])
        for lbl in ('ext', 'lo', 'home', 'etc', 'usr', 'tmp'):
            self.assertIn(lbl + ' BLOCKED', res['stdout'])

    def test_syntax_error_reports_line_without_source(self):
        result = self._run('SYNTHETIC_FIXTURE invalid source')
        self.assertFalse(result['ok'], result)
        self.assertEqual((result['error'], result['exception'], result['line']), ('script-error', 'SyntaxError', 1))
        self.assertNotIn('SYNTHETIC_FIXTURE', json.dumps(result))

    def test_a_script_exception_is_one_documented_class_with_the_exception_beside_it(self):
        # loop r14 (root ruling 2): every exception a script raises answers `script-error`, listed in frostline_errors.ERROR_CLASSES, and the
        # Python class is a field of its own, so the contract suite no longer sees a class that is not documented
        import frostline_errors as ERR
        self.assertIn('script-error', ERR.ERROR_CLASSES)
        for script, exception in (('print(undefined_name)', 'NameError'), ('raise ZeroDivisionError()', 'ZeroDivisionError'),
                                  ('class internal(Exception): pass\nraise internal("x")', 'internal'),
                                  ('{}["k"]', 'KeyError'), ('raise SystemExit(3)', 'SystemExit')):
            res = self._run(script)
            self.assertFalse(res['ok'], res)
            self.assertEqual((res['error'], res['exception']), ('script-error', exception), res)
            self.assertIn(res['error'], ERR.ERROR_CLASSES)
            self.assertTrue(res['message'].strip(), res)
            self.assertEqual(ERR.error_class(res), 'script-error')
        # an empty exception text still says something the caller can use
        self.assertIn('ZeroDivisionError', self._run('raise ZeroDivisionError()')['message'])

    def test_a_device_error_keeps_the_devices_own_class(self):
        res = self._run('d.tap("x")', exec_cli=lambda argv, rid: {'ok': False, 'error': 'not-found', 'message': 'no label x'})
        self.assertFalse(res['ok'], res)
        self.assertEqual(res['error'], 'not-found')
        self.assertNotIn('exception', res)

    def test_a_class_the_script_names_for_itself_is_not_trusted(self):
        # a guest message naming a class that is not on the list reaches the caller as script-error with that name beside it
        res = RUN._script_failure({'done': True, 'ok': False, 'error': 'NameError', 'message': 'x'})
        self.assertEqual((res['error'], res['exception']), ('script-error', 'NameError'))
        res = RUN._script_failure({'done': True, 'ok': False, 'error': 'busy', 'message': 'x'})
        self.assertEqual(res['error'], 'busy')

    def test_seccomp_denies_the_reviewed_syscalls(self):
        script = """import ctypes, errno, json
lib = ctypes.CDLL('libseccomp.so.2')
libc = ctypes.CDLL(None, use_errno=True)
for name in %r:
    number = lib.seccomp_syscall_resolve_name(name.encode('ascii'))
    rc = libc.syscall(number, 0, 0, 0, 0, 0, 0)
    assert rc == -1 and ctypes.get_errno() == errno.EPERM, name
print(json.dumps({'denied': %r}))
""" % (RUN.SECCOMP_DENIED, len(RUN.SECCOMP_DENIED))
        result = self._run(script)
        self.assertTrue(result['ok'], result)
        self.assertEqual(json.loads(result['stdout'])['denied'], len(RUN.SECCOMP_DENIED))

    def test_all_sandbox_tmpfs_mounts_deny_bounded_symlink_creation(self):
        result = self._run("""import errno, os
for directory in ('/', '/tmp', '/usr/local', '/dev'):
    for i in range(64):
        try:
            os.symlink('x' * 4000, os.path.join(directory, 'fl-probe-' + str(i)))
        except OSError as error:
            assert error.errno == errno.EROFS and i == 0
            print(directory, 'blocked', i)
            break
    else:
        raise AssertionError('symlink attempts were not refused')
""")
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['stdout'].splitlines(), ['/ blocked 0', '/tmp blocked 0', '/usr/local blocked 0', '/dev blocked 0'])

    # --- one run per member AND device (founder 11-20): different devices of one account run in parallel ---
    SLEEP = "import time\nt0 = time.time()\ntime.sleep(1.5)\nprint('%.3f %.3f' % (t0, time.time()))"

    def _in_threads(self, jobs):
        import threading
        out = [None] * len(jobs)

        def one(k, kw):
            out[k] = self._run(self.SLEEP, timeout=20, **kw)
        threads = [threading.Thread(target=one, args=(k, kw)) for k, kw in enumerate(jobs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        return out

    @staticmethod
    def _span(res):
        start, end = (float(x) for x in res['stdout'].split())
        return start, end

    def test_09_scripts_on_two_devices_of_one_member_overlap(self):
        a, b = self._in_threads([dict(device='phone-a', devices_up=2), dict(device='phone-b', devices_up=2)])
        self.assertTrue(a['ok'] and b['ok'], (a, b))
        (a0, a1), (b0, b1) = self._span(a), self._span(b)
        self.assertLess(max(a0, b0), min(a1, b1), 'the two scripts did not overlap in time')

    def test_10_two_scripts_on_one_device_do_not_overlap_and_the_second_is_told(self):
        import threading
        import time
        first = {}
        t = threading.Thread(target=lambda: first.update(self._run(self.SLEEP, timeout=20, device='phone-a', devices_up=2)))
        t.start()
        info = RUN.state_dir() / ('run-dev-%s.json' % RUN.device_key('phone-a'))
        for _ in range(200):   # the first script holds the device once its record is written
            if info.exists():
                break
            time.sleep(0.05)
        self.assertTrue(info.exists())
        started = json.loads(info.read_text())
        second = self._run('print(2)', timeout=5, device='phone-a', devices_up=2, out_tokens=256)
        self.assertFalse(second['ok'])
        self.assertEqual(second['error'], 'busy')
        self.assertEqual(second['device'], 'phone-a')
        self.assertEqual(second['running']['run_id'], started['run_id'])
        self.assertRegex(second['running']['since'], r'^\d\d:\d\d:\d\dZ$')
        self.assertIn('device busy: script %s running since' % started['run_id'], second['message'])
        self.assertLessEqual(RUN.result_size(second), 256)
        t.join(60)
        self.assertTrue(first['ok'], first)
        self.assertFalse(info.exists(), 'the holder record is removed when the run ends')

    def test_11_wait_queues_behind_the_running_script_on_the_same_device(self):
        import threading
        import time
        first = {}
        t = threading.Thread(target=lambda: first.update(self._run(self.SLEEP, timeout=20, device='phone-a', devices_up=2)))
        t.start()
        info = RUN.state_dir() / ('run-dev-%s.json' % RUN.device_key('phone-a'))
        for _ in range(200):
            if info.exists():
                break
            time.sleep(0.05)
        second = self._run(self.SLEEP, timeout=20, device='phone-a', devices_up=2, wait=30)
        t.join(60)
        self.assertTrue(first['ok'] and second['ok'], (first, second))
        self.assertGreaterEqual(self._span(second)[0], self._span(first)[1] - 0.05)

    def test_12_member_ceiling_is_the_number_of_devices_up(self):
        import threading
        import time
        calls = []
        first = {}
        t = threading.Thread(target=lambda: first.update(self._run(self.SLEEP, timeout=20, device='phone-a', devices_up=lambda: 1)))
        t.start()
        info = RUN.state_dir() / ('run-dev-%s.json' % RUN.device_key('phone-a'))
        for _ in range(200):
            if info.exists():
                break
            time.sleep(0.05)
        # one device up: a script on a second (owned but down) device still waits for the member's single slot
        second = self._run('print(2)', timeout=5, device='phone-b', devices_up=lambda: calls.append(1) or 1, out_tokens=256)
        self.assertEqual(second['error'], 'busy')
        self.assertEqual(second['limit'], 1)
        self.assertIn('1 device(s) up', second['message'])
        self.assertLessEqual(RUN.result_size(second), 256)
        self.assertEqual(len(calls), 1, 'the device count is read once, and only when the first slot is taken')
        t.join(60)
        self.assertTrue(first['ok'], first)

    def test_13_a_lone_run_never_reads_the_device_count(self):
        def boom():
            raise AssertionError('device count read for a lone run')
        res = self._run('print(1)', timeout=5, device='phone-a', devices_up=boom)
        self.assertTrue(res['ok'], res)

    def test_14_default_device_has_its_own_lock_and_a_dead_holder_is_not_named(self):
        key = RUN.device_key(None)
        self.assertNotEqual(key, RUN.device_key('default-2'))
        lock = RUN.state_dir() / ('run-dev-%s.lock' % key)
        fd = os.open(str(lock), os.O_WRONLY | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (RUN.state_dir() / ('run-dev-%s.json' % key)).write_text(json.dumps({'run_id': 'r-gone', 'pid': 2 ** 22 + 1, 'started': 1.0}))
        res = self._run('print(1)', timeout=5)
        self.assertEqual(res['error'], 'busy')
        self.assertNotIn('r-gone', res['message'])
        self.assertIn('another script is starting', res['message'])
        other = self._run('print(1)', timeout=5, device='phone-a')   # another device is unaffected
        self.assertTrue(other['ok'], other)

    def test_15_wait_is_validated(self):
        for bad in ('x', -1, 601):
            res = self._run('print(1)', timeout=5, wait=bad)
            self.assertEqual(res['error'], 'usage', bad)


if __name__ == '__main__':
    unittest.main()
