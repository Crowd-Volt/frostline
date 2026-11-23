"""Run-sandbox review fixes: one test group per finding.

1 host execution through the broker and the teardown of what a run starts, 2 aggregate bounds (systemd scope, member cap, call
budgets), 3 "no network" (seccomp sockets, host endpoints), 4 broker parsing (fuzz, completion schema), 5 doctor, 6 launcher mode.
Real bubblewrap and a real systemd user scope where the test says so; a fake device backend everywhere."""
import contextlib
import json
import os
import random
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))

import frostline_run as RUN


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.jpath = Path(self.td.name) / 'journal.jsonl'
        env = mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.td.name, 'FROSTLINE_JOURNAL': str(self.jpath)})
        env.start()
        self.addCleanup(env.stop)
        self.no_pol = Path(self.td.name) / 'no-policy'

    def journal(self):
        return [json.loads(line) for line in self.jpath.read_text().splitlines()] if self.jpath.exists() else []


class FakeDevice:
    """a fake `frostline` client: records every inner call; recordings start and stop like the real verbs"""

    def __init__(self, stop_ok=True):
        self.calls, self.stop_ok, self.lock = [], stop_ok, threading.Lock()

    def __call__(self, argv, run_id):
        with self.lock:
            self.calls.append(list(argv))
        if 'record' in argv and '--background' in argv:
            return {'ok': True, 'out': '/take/%d' % len(self.calls)}
        if 'record' in argv and '--stop' in argv:
            return {'ok': True, 'summary': 'stopped'} if self.stop_ok else {'ok': False, 'error': 'busy', 'message': 'would not stop'}
        return {'ok': True, 'rows': []}

    def stops(self):
        return [c[-1] for c in self.calls if '--stop' in c]


# ------------------------------------------------------------------------------------------------ 1. host execution, teardown

class BrokerHasNoHostServices(Base):
    def test_service_start_and_stop_are_not_in_the_allowlist(self):
        cli = FakeDevice()
        for act in ('up', 'down', 'restart'):
            b = RUN.Broker(cli, run_id='r-t', device='d1', journal=False)
            res = b.handle({'op': 'svc', 'args': {'action': act, 'name': 'web'}})
            self.assertEqual((res['ok'], res['error']), (False, 'usage'), act)
        self.assertEqual(cli.calls, [])   # nothing reached the host
        self.assertEqual(RUN.SVC_ACTIONS, ('status', 'logs'))
        b = RUN.Broker(cli, run_id='r-t', device='d1', journal=False)
        self.assertTrue(b.handle({'op': 'svc', 'args': {'action': 'status'}})['ok'])   # read-only verbs stay
        self.assertEqual(cli.calls[-1][-2:], ['svc', 'status'])

    def test_a_script_cannot_name_svc_up_through_the_device_object(self):
        cli = FakeDevice()
        res = RUN.run_script('d.svc("up", "web")', cli, policy_file=self.no_pol, journal=False)
        self.assertFalse(res['ok'])
        self.assertEqual(res['error'], 'usage')
        self.assertEqual(cli.calls, [])

    def test_a_recording_is_always_bounded_and_at_most_two_run_at_once(self):
        cli = FakeDevice()
        b = RUN.Broker(cli, run_id='r-t', device='d1', journal=False)
        self.assertTrue(b.handle({'op': 'take', 'args': {'action': 'start'}})['ok'])
        self.assertEqual(cli.calls[-1][cli.calls[-1].index('--seconds') + 1], str(RUN.DEFAULT_TAKE_S))
        self.assertTrue(b.handle({'op': 'take', 'args': {'action': 'start', 'seconds': 500}})['error'] == 'usage')   # past MAX_TAKE_S
        b = RUN.Broker(cli, run_id='r-t', device='d1', journal=False)
        for _ in range(RUN.MAX_OPEN_TAKES):
            self.assertTrue(b.handle({'op': 'take', 'args': {'action': 'start', 'seconds': 5}})['ok'])
        third = b.handle({'op': 'take', 'args': {'action': 'start', 'seconds': 5}})
        self.assertEqual(third['error'], 'usage')


class Teardown(Base):
    def test_broker_teardown_stops_each_open_take_once_and_lists_failures(self):
        cli = FakeDevice()
        b = RUN.Broker(cli, run_id='r-t', device='d1', journal=False)
        b.handle({'op': 'take', 'args': {'action': 'start'}})
        b.handle({'op': 'take', 'args': {'action': 'start'}})
        stopped = b.started_takes and sorted(b.started_takes)[0]
        self.assertTrue(b.handle({'op': 'take', 'args': {'action': 'stop', 'dir': stopped}})['ok'])
        b.teardown()
        b.teardown()   # idempotent
        self.assertEqual(sorted(cli.stops()), sorted(b.started_takes))
        self.assertEqual(len(cli.stops()), 2)   # one stopped by the script, one by the teardown: each exactly once
        self.assertEqual(len(b.cleaned), 1)
        self.assertEqual(b.leftover, [])
        failing = FakeDevice(stop_ok=False)
        b = RUN.Broker(failing, run_id='r-t', device='d1', journal=False)
        b.handle({'op': 'take', 'args': {'action': 'start'}})
        b.teardown()
        self.assertEqual([x['what'] for x in b.leftover], ['take'])
        self.assertEqual(b.leftover[0]['error'], 'busy')

    def test_a_call_in_flight_when_the_run_ends_stops_its_own_take(self):
        gate, started = threading.Event(), threading.Event()
        cli = FakeDevice()

        def slow(argv, run_id):
            if '--background' in argv:
                started.set()
                gate.wait(10)
            return cli(argv, run_id)

        b = RUN.Broker(slow, run_id='r-t', device=None, journal=False, cleanup_cli=cli)
        t = threading.Thread(target=lambda: b.handle({'op': 'take', 'args': {'action': 'start'}}))
        t.start()
        self.assertTrue(started.wait(5))
        b.teardown()   # the run is over while the start is still running
        gate.set()
        t.join(5)
        # stopped by its registered folder at the teardown, and once more when the start came back after it
        self.assertEqual(len(cli.stops()), 2, cli.calls)
        self.assertEqual(set(cli.stops()), b.started_takes)

    def test_a_take_whose_start_reply_is_lost_is_still_stopped(self):
        """goru review finding 5: the folder is registered before the start call; a lost reply does not hide the take."""
        cli = FakeDevice()

        def lost(argv, run_id):
            if '--background' in argv:
                cli(argv, run_id)   # the recorder started on the device ...
                return {'ok': False, 'error': 'timeout', 'message': 'inner call reached the run deadline'}   # ... the reply did not come back
            return cli(argv, run_id)

        b = RUN.Broker(lost, run_id='r-t', device='d1', journal=False, cleanup_cli=cli)
        self.assertFalse(b.handle({'op': 'take', 'args': {'action': 'start'}})['ok'])
        started = [c[c.index('record') + 1] for c in cli.calls if '--background' in c]
        b.teardown()
        self.assertEqual(cli.stops(), started)
        self.assertEqual(len(b.cleaned), 1)
        refused = FakeDevice()
        b = RUN.Broker(lambda argv, rid: {'ok': False, 'error': 'usage', 'message': 'no'} if '--background' in argv
                       else refused(argv, rid), run_id='r-t', device='d1', journal=False)
        b.handle({'op': 'take', 'args': {'action': 'start'}})
        b.teardown()
        self.assertEqual((refused.stops(), b.leftover), ([], []))   # refused outright: nothing to stop

    def test_run_that_forgets_its_take_has_it_stopped_and_journaled(self):
        cli = FakeDevice()
        res = RUN.run_script('d.take("start")\nprint("done")', cli, policy_file=self.no_pol)
        self.assertTrue(res['ok'], res)
        self.assertEqual(len(cli.stops()), 1)
        run_row = [r for r in self.journal() if r['kind'] == 'run'][0]
        self.assertEqual(len(run_row['cleaned']), 1)
        self.assertNotIn('leftover', run_row)

    def test_a_take_that_will_not_stop_is_a_journaled_failure(self):
        cli = FakeDevice(stop_ok=False)
        res = RUN.run_script('d.take("start")', cli, policy_file=self.no_pol, out_tokens=512)
        self.assertFalse(res['ok'], res)
        self.assertEqual((res['error'], res['leftover']), ('cleanup-failed', 1))
        rows = self.journal()
        run_row = [r for r in rows if r['kind'] == 'run'][0]
        self.assertFalse(run_row['ok'])
        self.assertEqual(run_row['error'], 'cleanup-failed')
        self.assertEqual(run_row['leftover'][0]['what'], 'take')
        left = [r for r in rows if r['kind'] == 'run_leftover']
        self.assertEqual(len(left), 1)
        self.assertFalse(left[0]['ok'])

    def test_timeout_still_tears_down(self):
        cli = FakeDevice()
        res = RUN.run_script('d.take("start")\nimport time\ntime.sleep(30)', cli, policy_file=self.no_pol, timeout=2)
        self.assertEqual(res['error'], 'timeout', res)
        self.assertEqual(len(cli.stops()), 1)
        self.assertEqual(len([r for r in self.journal() if r['kind'] == 'run'][0]['cleaned']), 1)

    def test_a_failed_script_still_tears_down(self):
        cli = FakeDevice()
        res = RUN.run_script('d.take("start")\nraise RuntimeError("boom")', cli, policy_file=self.no_pol)
        self.assertEqual(res['error'], 'script-error', res)
        self.assertEqual(len(cli.stops()), 1)

    @unittest.skipUnless(threading.current_thread() is threading.main_thread(), 'a signal handler needs the main thread')
    def test_sigterm_to_the_client_tears_down_and_restores_the_handler(self):
        cli = FakeDevice()
        before = signal.getsignal(signal.SIGTERM)
        timer = threading.Timer(1.5, os.kill, (os.getpid(), signal.SIGTERM))
        timer.start()
        self.addCleanup(timer.cancel)
        res = RUN.run_script('d.take("start")\nimport time\ntime.sleep(30)', cli, policy_file=self.no_pol, timeout=30)
        self.assertEqual(res['error'], 'cancelled', res)
        self.assertEqual(len(cli.stops()), 1)
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)


# ------------------------------------------------------------------------------------------------ 2. aggregate bounds

class AggregateBounds(Base):
    def test_scope_argv_carries_every_limit(self):
        argv = RUN.scope_argv('r-abc')
        self.assertEqual(argv[:4], [RUN.SYSTEMD_RUN, '--user', '--scope', '--quiet'])
        props = [argv[i + 1] for i, x in enumerate(argv) if x == '-p']
        self.assertEqual(sorted(props), sorted(['MemoryMax=%d' % RUN.SCOPE_MEMORY_MAX_BYTES, 'MemorySwapMax=0', 'TasksMax=64',
                                                'CPUQuota=100%', 'OOMPolicy=kill']))
        self.assertEqual(argv[-1], '--')
        self.assertIn('frostline-run-r-abc', argv)

    def test_a_real_scope_enforces_the_limits_MEASURED(self):
        probe = RUN.scope_probe()
        self.assertTrue(probe['ok'], probe)
        self.assertEqual(probe['limits']['memory.max'], str(1 << 30))
        self.assertEqual(probe['limits']['memory.swap.max'], '0')
        self.assertEqual(probe['limits']['pids.max'], '64')
        self.assertEqual(probe['limits']['cpu.max'], '100000 100000')

    def test_the_guest_is_launched_inside_the_scope(self):
        seen = []
        real = subprocess.Popen

        def spy(cmd, *a, **k):
            if any('frostline-run-r-' in str(x) for x in cmd):
                seen.append(list(cmd))
            return real(cmd, *a, **k)

        with mock.patch.object(RUN.subprocess, 'Popen', spy):
            res = RUN.run_script('print(1)', FakeDevice(), policy_file=self.no_pol, journal=False)
        self.assertTrue(res['ok'], res)
        self.assertEqual(seen[0][0], RUN.SYSTEMD_RUN)
        self.assertTrue(seen[0][seen[0].index('--') + 1].endswith('bwrap'), seen[0][:12])   # bubblewrap runs inside the scope

    def test_no_scope_no_run(self):
        cli = FakeDevice()
        with mock.patch.object(RUN, 'SYSTEMD_RUN', '/nonexistent/systemd-run'), mock.patch.object(RUN, 'scope_argv') as launch:
            res = RUN.run_script('print(1)', cli, policy_file=self.no_pol, journal=False)
        self.assertEqual(res['error'], 'sandbox-unavailable')
        self.assertIn('no run without limits', res['message'])
        launch.assert_not_called()   # no guest was built, let alone started: there is no fallback without limits
        self.assertEqual(cli.calls, [])

    def test_a_scope_that_does_not_take_the_limits_refuses(self):
        fake = Path(self.td.name) / 'systemd-run'
        # starts "fine" and runs the probe with no limits applied: the read-back differs
        fake.write_text('#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n')
        fake.chmod(0o755)
        with mock.patch.object(RUN, 'SYSTEMD_RUN', str(fake)):
            probe = RUN.scope_probe()
        self.assertFalse(probe['ok'])
        self.assertIn('did not enforce', probe['error'])
        broken = Path(self.td.name) / 'systemd-run2'
        broken.write_text('#!/bin/sh\necho "Failed to connect to bus: No medium found" >&2\nexit 1\n')
        broken.chmod(0o755)
        with mock.patch.object(RUN, 'SYSTEMD_RUN', str(broken)):
            probe = RUN.scope_probe()
        self.assertFalse(probe['ok'])
        self.assertIn('Failed to connect to bus', probe['error'])

    def test_member_runs_are_capped_whatever_the_device_count(self):
        held = []
        for k in range(RUN.MAX_MEMBER_RUNS):
            locks, busy = RUN.acquire_run_locks('dev-%d' % k, 50, 'r-%d' % k)
            self.assertIsNotNone(locks, busy)
            held.append(locks)
        self.addCleanup(lambda: [h.release() for h in held])
        locks, busy = RUN.acquire_run_locks('dev-extra', 50, 'r-x')
        self.assertIsNone(locks)
        self.assertEqual(busy, ('ceiling', RUN.MAX_MEMBER_RUNS))
        res = RUN.busy_result('dev-extra', busy, lambda e, m, **d: dict(error=e, message=m, **d))
        self.assertIn('at most %d concurrent runs per member' % RUN.MAX_MEMBER_RUNS, res['message'])

    def test_run_capped_cuts_a_reply_by_size_and_by_time(self):
        out, rc, status = RUN.run_capped([sys.executable, '-c', 'import sys; sys.stdout.write("x" * 5000)'], timeout=10, cap_bytes=1000)
        self.assertEqual(status, 'too-large')
        self.assertLessEqual(len(out), 1000)
        out, rc, status = RUN.run_capped([sys.executable, '-c', 'import sys; sys.stdout.write("ok")'], timeout=10, cap_bytes=1000)
        self.assertEqual((out, status, rc), (b'ok', 'ok', 0))
        t0 = time.monotonic()
        out, rc, status = RUN.run_capped([sys.executable, '-c', 'import time; time.sleep(60)'], timeout=1)
        self.assertEqual(status, 'timeout')
        self.assertLess(time.monotonic() - t0, 8)

    def test_a_reply_past_the_call_budget_is_a_failed_call_not_a_forward(self):
        big = lambda argv, rid: {'ok': True, 'rows': ['x' * 1000] * 10, 'pad': 'y' * 100}
        with mock.patch.object(RUN, 'MAX_CALL_REPLY_BYTES', 2000):
            b = RUN.Broker(big, run_id='r-t', journal=False)
            res = b.handle({'op': 'rows'})
        self.assertEqual((res['ok'], res['error']), (False, 'budget'))
        self.assertIsNotNone(b.first_failure)

    def test_no_inner_call_starts_after_the_run_deadline(self):
        cli = FakeDevice()
        b = RUN.Broker(cli, run_id='r-t', journal=False, deadline=time.monotonic() - 1)
        res = b.handle({'op': 'rows'})
        self.assertEqual(res['error'], 'timeout')
        self.assertEqual(cli.calls, [])

    def test_the_failure_lookup_is_charged_to_the_call_budget(self):
        def failing(argv, rid):
            return {'ok': False, 'error': 'not-found', 'message': 'no such label'} if 'tap-label' in argv else {'ok': True, 'rows': []}
        b = RUN.Broker(failing, run_id='r-t', journal=False, max_calls=10)
        b.handle({'op': 'tap', 'args': {'label': 'x'}})
        self.assertEqual(b.calls, 2)   # the call and the look it triggered


# ------------------------------------------------------------------------------------------------ 3. "no network"

class NoNetwork(Base):
    FAMILIES = {'inet': 2, 'inet6': 10, 'netlink': 16, 'packet': 17, 'tipc': 30, 'bluetooth': 31, 'vsock': 40}

    def test_every_family_but_unix_is_denied_in_a_real_guest_MEASURED(self):
        script = (
            'import errno, socket\n'
            'out = {}\n'
            'for name, fam in %r.items():\n'
            '    for call in (lambda f: socket.socket(f, socket.SOCK_STREAM), lambda f: socket.socketpair(f, socket.SOCK_STREAM)):\n'
            '        try:\n'
            '            call(fam)\n'
            '            out[name] = "CREATED"\n'
            '        except OSError as e:\n'
            '            out.setdefault(name, errno.errorcode.get(e.errno, e.errno))\n'
            'a = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n'
            'p, q = socket.socketpair()\n'
            'out["unix"] = "ok"\n'
            'try:\n'
            '    a.connect("/run/host.sock")\n'
            'except OSError as e:\n'
            '    out["unix_path"] = errno.errorcode[e.errno]\n'
            'print(out)\n'
        ) % self.FAMILIES
        res = RUN.run_script(script, FakeDevice(), policy_file=self.no_pol, journal=False, out_tokens=2000)
        self.assertTrue(res['ok'], res)
        got = eval(res['stdout'])   # noqa: S307 - our own fixture's print()
        for name in self.FAMILIES:
            self.assertEqual(got[name], 'EPERM', (name, got))
        self.assertEqual(got['unix'], 'ok')
        self.assertEqual(got['unix_path'], 'ENOENT')   # no filesystem endpoint to reach

    def test_a_host_abstract_unix_socket_is_not_reachable(self):
        name = b'\0frostline-test-%d' % os.getpid()
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(name)
        srv.listen(1)
        self.addCleanup(srv.close)
        script = ('import socket\ns = socket.socket(socket.AF_UNIX)\n'
                  'try:\n    s.connect(%r)\n    print("REACHED")\nexcept OSError as e:\n    print("blocked", e.errno)\n') % (name,)
        res = RUN.run_script(script, FakeDevice(), policy_file=self.no_pol, journal=False)
        self.assertTrue(res['ok'], res)
        self.assertIn('blocked', res['stdout'])
        self.assertNotIn('REACHED', res['stdout'])

    def test_the_canary_proves_the_filter_and_the_mounts(self):
        bwrap, _ = RUN.selfcheck()
        self.assertIsNotNone(bwrap)
        res = RUN.run_canary(bwrap)
        self.assertTrue(res['ok'], res)
        for name in ('socket_denied_inet', 'socket_denied_inet6', 'socket_denied_netlink', 'socket_denied_packet', 'socket_denied_vsock',
                     'unix_socketpair_allowed', 'no_unix_endpoint_mounts'):
            self.assertTrue(res['probes'][name]['pass'], (name, res['probes'].get(name)))

    def test_no_host_unix_endpoint_may_be_bind_mounted(self):
        path = Path(self.td.name) / 'host.sock'
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(path))
        self.addCleanup(srv.close)
        for flag in RUN.BIND_FLAGS:
            with self.subTest(flag=flag), self.assertRaises(RUN.SandboxPolicyError) as raised:
                RUN.assert_no_host_endpoints(['bwrap', flag, str(path), '/run/x.sock', '--', '/usr/bin/python3'])
            self.assertIn('Unix socket', str(raised.exception))
        with self.assertRaises(RUN.SandboxPolicyError):   # not a socket, but not the runtime either
            RUN.assert_no_host_endpoints(['bwrap', '--bind', self.td.name, '/data'])
        RUN.assert_no_host_endpoints(['bwrap', '--ro-bind', '/usr', '/usr', '--', '/usr/bin/python3'])

    def test_the_real_command_line_binds_only_the_runtime(self):
        with RUN.seccomp_program() as fd:
            argv = RUN.bwrap_argv('/usr/bin/bwrap', fd, sock_fd=7)
        binds = [argv[i + 1] for i, x in enumerate(argv) if x in RUN.BIND_FLAGS]
        self.assertTrue(binds and set(binds) <= set(RUN.BIND_SOURCES), binds)
        self.assertNotIn('--share-net', argv)
        self.assertIn('--unshare-all', argv)

    def test_a_policy_error_refuses_the_run(self):
        with mock.patch.object(RUN, 'BIND_SOURCES', ('/lib',)):
            res = RUN.run_script('print(1)', FakeDevice(), policy_file=self.no_pol, journal=False)
        self.assertEqual(res['error'], 'sandbox-unavailable', res)


# ------------------------------------------------------------------------------------------------ 4. broker parsing

def _junk(rng, depth=0):
    kind = rng.randrange(14)
    if kind == 0:
        return rng.choice([10 ** 400, -10 ** 400, 10 ** 308, 2 ** 64, -1, 0, 1, 2 ** 31])
    if kind == 1:
        return rng.choice([float('nan'), float('inf'), -float('inf'), 1e308, -0.0, 0.5, 1e-320])
    if kind == 2:
        return rng.choice(['\ud800', 'a\udfffb', 'x\x00y', '\x1b[2J', 'é' * 300, '', ' ', '-x', '../../etc', '\u2028', 'a' * 70000])
    if kind == 3:
        return rng.choice([True, False, None])
    if kind == 4 and depth < 4:
        return [_junk(rng, depth + 1) for _ in range(rng.randrange(4))]
    if kind == 5 and depth < 4:
        return {rng.choice(['x', 'y', 'label', 'text', 'ref', 'name', 'only', 'seconds', 'dir', 'env', 'ms', 'hold', 'action', 'query', 'tail']):
                _junk(rng, depth + 1) for _ in range(rng.randrange(4))}
    return rng.choice(['tap', 'type', 'swipe', 'key', 'rows', 'tree', 'look', 'locate', 'recipe', 'svc', 'take', 'wait', 'back', '@e1~s1', 'all',
                       'buttons', 'start', 'stop', 'status', 'logs', 'a b', 'Ω', '7'])


def _guest_envelope(rng):
    ops = ['tap', 'type', 'swipe', 'key', 'back', 'wait', 'rows', 'tree', 'look', 'locate', 'recipe', 'svc', 'take', 'exec', 'add', 7, None, [], '']
    if rng.random() < 0.15:
        return _junk(rng)   # not an envelope at all
    env = {'op': rng.choice(ops)}
    if rng.random() < 0.9:
        env['args'] = {rng.choice(('x', 'y', 'x1', 'y1', 'x2', 'y2', 'ms', 'label', 'text', 'ref', 'name', 'only', 'seconds', 'hold', 'count',
                                   'timeout', 'wait', 'index', 'hold_ms', 'action', 'dir', 'env', 'query', 'tail', 'target', 'submit', 'via',
                                   'labels', 'image', 'diff', 'all', 'compact', 'video', 'still', 'gone', 'contains', 'replace')): _junk(rng)
                       for _ in range(rng.randrange(5))}
    if rng.random() < 0.1:
        env[rng.choice(('x', 'status', 'ok', 'next'))] = _junk(rng)
    return env


class BrokerFuzz(Base):
    def test_every_envelope_is_charged_valid_or_not(self):
        cli = FakeDevice()
        for bad in ([], 'str', 7, None, {'op': 'rows', 'extra': 1}, {'args': {}}, {'op': 7}):
            b = RUN.Broker(cli, run_id='r-t', journal=False, max_calls=5)
            self.assertFalse(b.handle(bad)['ok'])
            self.assertEqual(b.calls, 1, bad)
            self.assertEqual(len(b.trace), 1)
        self.assertEqual(cli.calls, [])
        # and a guest that keeps sending after its run failed is cut off, never answered forever
        b = RUN.Broker(cli, run_id='r-t', journal=False, max_calls=10 ** 6)
        for _ in range(RUN.MAX_AFTER_FAILURE + 5):
            b.handle([])
        self.assertTrue(b.hangup)
        self.assertEqual(b.calls, 1)

    def test_the_call_budget_counts_invalid_envelopes_end_to_end(self):
        script = ('send = d._call.__globals__["_send"]\n'
                  'recv = d._call.__globals__["_recv"]\n'
                  'for _ in range(5):\n    send([1, 2, 3]); recv()\n')
        res = RUN.run_script(script, FakeDevice(), policy_file=self.no_pol, max_calls=3, journal=False)
        self.assertFalse(res['ok'])
        self.assertEqual(res['calls'], 1)   # the first invalid envelope is a protocol failure: the run stops there
        self.assertEqual(res['error'], 'usage')

    def test_fuzzed_envelopes_never_raise_and_never_reach_the_backend_malformed(self):
        rng = random.Random(20261121)
        reached = []

        def cli(argv, rid):
            reached.append(argv)
            return {'ok': True, 'rows': []}

        outcomes = set()
        for _ in range(4000):
            b = RUN.Broker(cli, run_id='r-t', device='d1', journal=False)
            try:
                reply = b.handle(_guest_envelope(rng))
            except BaseException as error:   # noqa: BLE001
                self.fail('handle raised %r' % (error,))
            self.assertIsInstance(reply, dict)
            self.assertIn('ok', reply)
            self.assertGreaterEqual(b.calls, 1)   # every envelope is charged
            outcomes.add(reply.get('error') if not reply['ok'] else 'ok')
        self.assertIn('usage', outcomes)
        self.assertIn('ok', outcomes)
        for argv in reached:   # whatever got through is plain, encodable text without NUL
            self.assertTrue(all(isinstance(x, str) for x in argv), argv)
            for x in argv:
                x.encode('utf-8')
                self.assertNotIn('\0', x)

    def test_numeric_and_unicode_conversion_errors_are_usage_not_crashes(self):
        cli = FakeDevice()
        for op, args in (('tap', {'x': 10 ** 400, 'y': 1}), ('swipe', {'x1': 0, 'y1': 0, 'x2': -10 ** 400, 'y2': 1}),
                         ('tap', {'x': float('nan'), 'y': 1}), ('tap', {'label': 'a\ud800b'}), ('type', {'text': '\udfff'}),
                         ('locate', {'query': 'q\ud83d'}), ('take', {'action': 'start', 'seconds': 10 ** 400}),
                         ('wait', {'label': 'x', 'timeout': float('inf')}), ('key', {'name': 'a', 'count': 10 ** 400})):
            b = RUN.Broker(cli, run_id='r-t', journal=False)
            res = b.handle({'op': op, 'args': args})
            self.assertEqual((res['ok'], res['error']), (False, 'usage'), (op, args))
        self.assertEqual(cli.calls, [])

    def test_a_raw_frame_with_a_lone_surrogate_or_a_huge_number_is_a_protocol_error_end_to_end(self):
        script = (
            'import struct\n'
            'sock = d._call.__globals__["_sock"]\n'
            'raw = b\'{"op":"type","args":{"text":"\\\\ud800"}}\'\n'
            'sock.sendall(struct.pack("!I", len(raw)) + raw)\n'
            'd._call.__globals__["_recv"]()\n')
        res = RUN.run_script(script, FakeDevice(), policy_file=self.no_pol, journal=False)
        self.assertFalse(res['ok'], res)
        self.assertEqual(res['error'], 'usage', res)

    def test_frames_of_random_bytes_are_a_validation_error_or_a_clean_close(self):
        rng = random.Random(99)
        for k in range(300):
            a, b = socket.socketpair()
            with contextlib.closing(a), contextlib.closing(b):
                kind = k % 6
                if kind == 0:
                    body = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200)))
                elif kind == 1:
                    body = b'{"op": "rows", "args": ' + b'[' * rng.randrange(1000, 5000) + b'}'
                elif kind == 2:
                    body = b'{"op":"tap","args":{"x":' + b'9' * 6000 + b'}}'
                elif kind == 3:
                    body = '{"op":"type","args":{"text":"%s"}}' % '\\ud800'
                    body = body.encode()
                elif kind == 4:
                    body = b'\xff\xfe{"op"}'
                else:
                    body = b'{"op":"rows","args":{}}'
                a.sendall(struct.pack('!I', len(body)) + body)
                a.shutdown(socket.SHUT_WR)
                try:
                    frame = RUN.recv_frame(b)
                except ValueError:
                    continue   # a validation error: the loop turns it into a protocol failure
                if kind in (0, 1, 4):
                    self.assertTrue(frame is None or isinstance(frame, (dict, list, int, float, str, bool)))
        a, b = socket.socketpair()
        with contextlib.closing(a), contextlib.closing(b):
            a.sendall(struct.pack('!I', RUN.MAX_REQ_BYTES + 1))
            with self.assertRaises(ValueError):
                RUN.recv_frame(b)
        a, b = socket.socketpair()
        with contextlib.closing(a), contextlib.closing(b):
            a.sendall(b'\x00\x00')
            a.close()
            with self.assertRaises(ValueError):   # a truncated header is a broken stream, not a close (goru review finding 6)
                RUN.recv_frame(b)
        for partial in (b'\x00\x00\x00\x10{"op"', b'\x00\x00\x00\x10'):
            a, b = socket.socketpair()
            with contextlib.closing(a), contextlib.closing(b):
                a.sendall(partial)
                a.close()
                with self.assertRaises(ValueError):   # a truncated body likewise
                    RUN.recv_frame(b)
        a, b = socket.socketpair()
        with contextlib.closing(a), contextlib.closing(b):
            a.close()
            self.assertIsNone(RUN.recv_frame(b))   # a close at a frame boundary is the clean end

    def test_completion_schema_table(self):
        ok = RUN.validate_completion({'done': True, 'ok': True})
        self.assertEqual(ok, {'done': True, 'ok': True})
        good = RUN.validate_completion({'done': True, 'ok': False, 'error': 'script-error', 'exception': 'KeyError', 'message': 'm', 'line': 3})
        self.assertEqual((good['error'], good['exception'], good['line']), ('script-error', 'KeyError', 3))
        long = RUN.validate_completion({'done': True, 'ok': False, 'error': 'script-error', 'message': 'x' * 5000})
        self.assertEqual(len(long['message']), RUN.MAX_MESSAGE_CHARS)
        # a class the host owns can not be claimed: it becomes script-error with the claimed name beside it
        for claimed in ('timeout', 'busy', 'call-limit', 'cleanup-failed', 'sandbox-unavailable', 'device-error', 'NameError'):
            got = RUN.validate_completion({'done': True, 'ok': False, 'error': claimed, 'message': 'x'})
            self.assertEqual((got['error'], got['exception']), ('script-error', claimed), claimed)
        for bad in (
            None, [], 'done', {'done': True}, {'done': 1, 'ok': True}, {'done': True, 'ok': 1}, {'done': True, 'ok': 'yes'},
            {'done': True, 'ok': True, 'status': 'ok'}, {'done': True, 'ok': True, 'error': 'x'}, {'done': True, 'ok': True, 'message': 'm'},
            {'done': True, 'ok': False, 'error': 'script-error', 'message': 'm', 'status': 'passed'},
            {'done': True, 'ok': False, 'error': 'script-error', 'message': 'm', 'next': 'run this'},
            {'done': True, 'ok': False, 'error': 'script-error', 'message': 'm', 'rows': []},
            {'done': True, 'ok': False, 'message': 'm'}, {'done': True, 'ok': False, 'error': 'script-error'},
            {'done': True, 'ok': False, 'error': 7, 'message': 'm'}, {'done': True, 'ok': False, 'error': 'a b', 'message': 'm'},
            {'done': True, 'ok': False, 'error': 'x' * 200, 'message': 'm'}, {'done': True, 'ok': False, 'error': 'e', 'message': 5},
            {'done': True, 'ok': False, 'error': 'e', 'message': 'a\ud800'}, {'done': True, 'ok': False, 'error': 'e', 'message': 'm', 'line': True},
            {'done': True, 'ok': False, 'error': 'e', 'message': 'm', 'line': -1}, {'done': True, 'ok': False, 'error': 'e', 'message': 'm', 'line': 10 ** 12},
            {'done': True, 'ok': False, 'error': 'e', 'message': 'm', 'exception': 'a b'}, {'done': True, 'ok': False, 'error': 'e', 'message': 'm', 'exception': 3},
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                RUN.validate_completion(bad)

    def test_a_guest_cannot_forge_host_results_with_its_completion_record(self):
        def forged(record):
            return ('import json\nd._call.__globals__["_send"](%r)\n' % record)

        cli = FakeDevice()
        # a clean success record with an extra field: protocol error, not ok
        res = RUN.run_script(forged({'done': True, 'ok': True, 'status': 'passed', 'message': 'all good'}), cli, policy_file=self.no_pol, journal=False)
        self.assertFalse(res['ok'], res)
        self.assertEqual(res['error'], 'protocol-error')
        # a failure claiming the host's `timeout` class: reported as the script's own error
        res = RUN.run_script(forged({'done': True, 'ok': False, 'error': 'timeout', 'message': 'x'}), cli, policy_file=self.no_pol,
                             journal=False)
        self.assertEqual((res['error'], res.get('exception')), ('script-error', 'timeout'), res)
        # a failure with fields of its own
        res = RUN.run_script(forged({'done': True, 'ok': False, 'error': 'script-error', 'message': 'x', 'next': 'sudo rm -rf /'}), cli,
                             policy_file=self.no_pol, journal=False)
        self.assertEqual(res['error'], 'protocol-error')
        self.assertNotIn('next', res)

    def test_terminal_control_characters_are_escaped_for_display(self):
        shown = RUN.format_run_human({'ok': False, 'stdout': 'a\x1b]0;owned\x07b\x1b[2J\n', 'error': 'script-error',
                                      'message': 'x\x9b31m', 'trace': [{'verb': 'tap', 'target': '\x1b[31m', 'ms': 1.0, 'ok': True}]})
        for ch in ('\x1b', '\x07', '\x9b'):
            self.assertNotIn(ch, shown)
        self.assertIn('\\x1b', shown)
        self.assertIn('\n', shown)


# ------------------------------------------------------------------------------------------------ 5. doctor

class DoctorRunsTheActiveCheck(Base):
    def test_missing_bubblewrap_is_never_ok(self):
        nothing = Path(self.td.name) / 'absent'
        for multi in (False, True):
            chk = RUN.doctor_sandbox_check(multi_user=multi, bwrap_copy=nothing, bwrap_stock=nothing, policy_file=self.no_pol)
            self.assertNotEqual(chk['status'], 'ok')
            self.assertFalse(chk['ok'])
            self.assertIn('not installed', chk['saw'])
            self.assertIn('apt-get install', chk['fix'])

    def test_a_failed_active_check_is_never_ok(self):
        broken = Path(self.td.name) / 'bwrap'
        broken.write_text('#!/bin/sh\necho "bwrap: no user namespaces" >&2\nexit 1\n')
        broken.chmod(0o755)
        nothing = Path(self.td.name) / 'absent'
        chk = RUN.doctor_sandbox_check(multi_user=False, bwrap_copy=nothing, bwrap_stock=broken, policy_file=self.no_pol)
        self.assertEqual(chk['status'], 'warn')
        self.assertFalse(chk['ok'])
        self.assertIn('active sandbox check failed', chk['saw'])
        self.assertIn('no user namespaces', chk['saw'])

    def test_the_active_check_runs_by_default_and_a_pass_is_ok_MEASURED(self):
        chk = RUN.doctor_sandbox_check(multi_user=False, policy_file=self.no_pol)
        self.assertEqual(chk['status'], 'ok', chk)
        self.assertTrue(chk['ok'])
        self.assertIsNotNone(chk['bwrap_active'])
        self.assertTrue(chk['selfcheck']['scope']['ok'])

    def test_a_containment_probe_that_ran_and_failed_is_a_fail_while_run_is_on(self):
        with mock.patch.object(RUN, 'selfcheck', return_value=(None, {'ok': False, 'error': 'x: canary probes failed: socket_denied_inet'})):
            chk = RUN.doctor_sandbox_check(multi_user=False, policy_file=self.no_pol)
        self.assertEqual(chk['status'], 'fail')

    def test_no_active_check_means_unchecked_not_ok(self):
        chk = RUN.doctor_sandbox_check(multi_user=False, policy_file=self.no_pol, run_check=False)
        self.assertEqual(chk['status'], 'unchecked')
        self.assertFalse(chk['ok'])

    def test_the_member_probe_round_trips_and_is_validated(self):
        chk = RUN.doctor_sandbox_check(multi_user=False, policy_file=self.no_pol)
        back = RUN.parse_doctor_probe(RUN.doctor_probe_json(chk))
        self.assertEqual((back['status'], back['checked_as']), (chk['status'], 'member'))
        for bad in ('x', '[]', '{"status":"great"}', '{"status":"ok"}' + ' ' * 9000):
            with self.assertRaises(ValueError):
                RUN.parse_doctor_probe(bad)


    def _service_doctor(self, *probe):
        state = Path(self.td.name) / 'state'
        state.mkdir(exist_ok=True)
        env = dict(os.environ, FROSTLINE_STATE=str(state), FROSTLINE_HOME=str(TOOLS.parent))
        p = subprocess.run([sys.executable, '-B', str(TOOLS / 'frostline.py'), 'doctor', '--host', '--json', *probe], env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, cwd=self.td.name)
        record = json.loads(p.stdout.decode().strip().splitlines()[-1])
        return next(c for c in record['checks'] if c['name'] == 'run sandbox')

    def test_the_doctor_row_is_the_members_active_check_never_a_silent_ok(self):
        good = RUN.doctor_probe_json(RUN.doctor_sandbox_check(multi_user=False, policy_file=self.no_pol))
        self.assertEqual(self._service_doctor('--sandbox-probe', good)['status'], 'ok')
        bad = json.dumps({'status': 'warn', 'saw': 'the active sandbox check failed: no user namespaces', 'fix': 'sudo frostline sandbox install',
                          'enabled': True})
        row = self._service_doctor('--sandbox-probe', bad)
        self.assertEqual((row['status'], row['fix']), ('warn', 'sudo frostline sandbox install'))
        self.assertIn('no user namespaces', row['saw'])
        # a probe that does not parse is ignored, and the service side runs the check itself and says whose it is
        row = self._service_doctor('--sandbox-probe', 'garbage')
        self.assertIn('checked as the service account', row['saw'])
        self.assertIn(row['status'], ('ok', 'warn', 'fail'))

    def test_the_member_client_hands_its_own_active_check_to_doctor(self):
        import frostline_client_main as CM
        import frostline_users as USERS
        seen = []
        with mock.patch.object(sys, 'argv', ['frostline', 'doctor', '--host', '--json']), \
                mock.patch.object(CM, 'handover', side_effect=lambda args, *a, **k: (seen.append(list(args)), sys.exit(0))), \
                mock.patch.object(CM, 'sudo_argv', side_effect=lambda args, *a, **k: (seen.append(list(args)), ['/bin/true'])[1]), \
                mock.patch.object(CM.os, 'execve', side_effect=SystemExit(0)), mock.patch.object(CM.subprocess, 'call', return_value=0), \
                mock.patch.object(USERS, 'multi_user', return_value=False):
            with self.assertRaises(SystemExit):
                CM.main()
        self.assertEqual(seen[0][:3], ['doctor', '--host', '--json'])
        self.assertEqual(seen[0][3], '--sandbox-probe')
        self.assertEqual(RUN.parse_doctor_probe(seen[0][4])['checked_as'], 'member')


# ------------------------------------------------------------------------------------------------ 6. launcher

class LauncherMode(Base):
    def _install(self, **kw):
        src = Path(self.td.name) / 'bwrap-src'
        src.write_bytes(b'#!/bin/sh\necho bwrap\n')
        src.chmod(0o755)
        dst = Path(self.td.name) / 'opt/bin/frostline-bwrap'
        prof = Path(self.td.name) / 'etc/apparmor.d/opt.frostline.bin.frostline-bwrap'
        res = RUN.sandbox_install(bwrap_src=src, bwrap_dst=dst, profile_dst=prof, run_parser=False, check_root=False, **kw)
        return res, src, dst

    def test_team_install_makes_the_launcher_root_only(self):
        res, _src, dst = self._install(multi_user=True)
        self.assertTrue(res['ok'], res)
        self.assertEqual(stat.S_IMODE(dst.stat().st_mode), 0o700)
        self.assertTrue(any('root-only' in step for step in res['steps']))

    def test_single_owner_install_stays_owner_group_only(self):
        res, _src, dst = self._install(multi_user=False)
        self.assertEqual(stat.S_IMODE(dst.stat().st_mode), 0o750)

    def test_group_privacy_is_checked(self):
        import grp
        import pwd
        shared = grp.struct_group(('frostline-users', 'x', 4242, ['alice', 'bob']))
        private = grp.struct_group(('owner', 'x', 4243, ['alice']))
        with mock.patch.object(RUN.grp, 'getgrgid', side_effect=lambda g: shared if g == 4242 else private), \
                mock.patch.object(RUN.pwd, 'getpwall', return_value=[]):
            self.assertFalse(RUN._launcher_group_is_private(4242))
            self.assertTrue(RUN._launcher_group_is_private(4243))
        with mock.patch.object(RUN.grp, 'getgrgid', side_effect=KeyError):
            self.assertFalse(RUN._launcher_group_is_private(1))

    def test_a_root_only_launcher_is_not_this_callers_and_the_distro_binary_serves(self):
        _res, src, dst = self._install(multi_user=True)
        real_access = os.access
        with mock.patch.object(RUN.os, 'access', lambda p, m, **k: False if str(p) == str(dst) else real_access(p, m, **k)):
            chosen, res = RUN.selfcheck(bwrap_copy=dst, bwrap_stock=Path('/usr/bin/bwrap'))
        self.assertEqual(str(chosen), '/usr/bin/bwrap', res)

    def test_doctor_warns_when_a_team_install_still_has_a_group_launcher(self):
        _res, src, dst = self._install(multi_user=False)
        chk = RUN.doctor_sandbox_check(multi_user=True, bwrap_copy=dst, bwrap_stock=src, policy_file=self.no_pol, run_check=False)
        self.assertTrue(any('group-executable on a team install' in w for w in chk['warnings']), chk['warnings'])

    def test_the_profile_that_grants_the_launcher_attaches_to_that_path_only(self):
        text = RUN.APPARMOR_TEXT
        launcher = text.split('profile frostline-bwrap-guest')[0]
        self.assertEqual(launcher.count('profile '), 1)
        self.assertIn('profile frostline-bwrap /opt/frostline/bin/frostline-bwrap ', launcher)
        for broad in ('userns,', 'capability,', 'mount,'):
            self.assertIn(broad, launcher)
        guest = text.split('profile frostline-bwrap-guest')[1]
        self.assertIn('deny capability', guest)
        self.assertIn('deny userns', guest)
        self.assertNotIn('mount,', guest)


if __name__ == '__main__':
    unittest.main()
