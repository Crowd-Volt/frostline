"""Cache failure evidence and advice on CLI and MCP."""
import argparse
import contextlib
import io
import json
import shutil
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import session_store_fake as SSF  # noqa: E402
from _scratch import run_folder_tmp
from frostline_commands import host_reads as HR  # noqa: E402
from frostline_commands import status as STATUS_STEP  # noqa: E402
from test_wait import Clock, F

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


def words(argv: list[str], stdin: str | None = None) -> list[str]:
    """the words of the launch a background build asked for: the runtime's `_runtime up` request (`boot.run`) carries them"""
    return json.loads(stdin or '{}')['spec']['words'] if '_runtime' in argv else argv


MEMBER = 'cache-fixture-member'
ATTRIBUTION = {
    'FROSTLINE_CALLER': MEMBER,
}
CANARY_WARM_APP = '/var/lib/frostline/cache/runtimes/ios-26.5-23F77-arm64/RuntimeRoot/Applications/Preferences.app'
CANARY_BUSY = ('Preferences is already running on device bgcache (started 10:26, ends by 10:49). '
               'End it first (run `frostline --device bgcache down`), or start another on a free device with `--device auto`.')


class CacheFailure(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        patches = mock.patch.multiple(
            F, R=root, AGENT_ROOT=root, BG_RECORD=root / 'bgcache.json', BG_WANT=root / 'bgcache.want',
            BG_STARTING=root / 'bgcache.starting', BG_HOLDER=root / 'bgcache.holder', BG_LOCK=root / 'bgcache.lock',
            INSTALLED=True, DEVICE=None, read_session=lambda: None, stored_sessions=lambda *_: {},
            BG_RETRY_PAUSE_S=0.05,   # a refused launch is looked at again at once here
        )
        patches.start()
        self.addCleanup(patches.stop)
        # a worker that queues a retry starts it as it ends: record it here, never a real detached `_cache-build`
        self.retries: list[dict] = []
        retry = mock.patch.object(F, '_bg_yield_to_build', side_effect=lambda: self.retries.append(F._bg_want_take() or {}) or None)
        retry.start()
        self.addCleanup(retry.stop)

    def build(self, up, final_cache=None, check_app: Callable[[Mapping[str, str], str], None] | None = None):
        runtime_run = self.root / 'native-run'
        runtime_run.mkdir()
        (runtime_run / 'dyld-cache-builder.log').write_text('builder started\n' + 'could not open kit inputs\n')

        def launch(argv: list[str], env: dict[str, str], timeout: float, stdin: str | None = None, cancel: object = None) -> tuple:
            if 'down' in argv:
                if final_cache is not None:
                    (runtime_run / 'result.json').write_text(json.dumps({'dyld_cache': final_cache}))
                return '', '', 0, None
            if check_app:
                check_app(env, words(argv, stdin)[words(argv, stdin).index('--app') + 1])
            build_session = self.root / 'devices' / F.BG_DEVICE / 'session.json'
            build_session.parent.mkdir(parents=True)
            SSF.put(build_session, {'id': words(argv, stdin)[words(argv, stdin).index('--name') + 1]})
            return up

        with mock.patch.object(F, '_bg_launch', side_effect=launch), mock.patch.object(F, 'own_app_run', return_value=runtime_run), \
                mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None), \
                mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'}):
            return F.cmd_cache_build(argparse.Namespace(app=str(self.root / 'Settings.app'), variant='', why='test'))

    def test_a_build_killed_for_memory_ends_failed_at_once_saying_so(self) -> None:
        """Round 3 (lab 9): the kernel killed the build's unit; the record said `building` until the 1700 s bound of its launch. Now the
        watch sees the kill, the launch is ended, and the record is failed with the limit and the peak."""
        gib = 1 << 30
        runtime_run = self.root / 'native-run'
        runtime_run.mkdir()
        started = time.monotonic()

        def launch(argv: list[str], env: dict[str, str], timeout: float, stdin: str | None = None, cancel: threading.Event | None = None) -> tuple:
            if 'down' in argv:
                return '', '', 0, None
            build_session = self.root / 'devices' / F.BG_DEVICE / 'session.json'
            build_session.parent.mkdir(parents=True)
            SSF.put(build_session, {'id': words(argv, stdin)[words(argv, stdin).index('--name') + 1]})
            assert cancel is not None and cancel.wait(20), 'nothing ended the launch of a killed build'
            return '', '', 124, 'the launch was ended: its build was killed'

        killed = {'unit': 'ios-linux-app-x', 'kills': 1, 'limit': int(5.4 * gib), 'peak': int(5.4 * gib)}
        with (mock.patch.object(F, '_bg_launch', side_effect=launch), mock.patch.object(F, 'own_app_run', return_value=runtime_run),
              mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None),
              mock.patch.object(F._bb(), 'take', return_value=(None, None)), mock.patch.object(F, 'BG_OOM_POLL_S', 0.05),
              mock.patch.object(F._bb(), 'oom_kill', return_value=killed),
              mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'})):
            out = F.cmd_cache_build(argparse.Namespace(app=str(self.root / 'Settings.app'), variant='', why='test'))
        self.assertLess(time.monotonic() - started, 10)
        self.assertFalse(out['ok'])
        rec = json.loads((self.root / 'bgcache.json').read_text())
        self.assertEqual(rec['state'], 'failed')
        self.assertIn('ran out of memory', rec['result']['message'])
        self.assertIn('limited to 5.4 GiB', rec['result']['message'])
        self.assertFalse(F._bg_busy())   # and the lock is gone: the next build can start

    def test_a_build_that_did_not_get_its_turn_ends_failed_without_a_launch(self) -> None:
        launched = []
        with (mock.patch.object(F, '_bg_launch', side_effect=lambda *a, **k: launched.append(a) or ('', '', 0, None)),
              mock.patch.object(F._bb(), 'take', return_value=(None, 'the shared-cache build did not start: no memory in 40 minutes')),
              mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None),
              mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'})):
            out = F.cmd_cache_build(argparse.Namespace(app=str(self.root / 'Settings.app'), variant='', why='test'))
        self.assertFalse(out['ok'])
        self.assertEqual(launched, [])
        rec = json.loads((self.root / 'bgcache.json').read_text())
        self.assertEqual(rec['state'], 'failed')
        self.assertIn('no memory in 40 minutes', rec['result']['message'])

    def test_bg_launch_can_be_ended_and_still_delivers_input_and_output(self) -> None:
        self.assertEqual(F._bg_launch(['cat'], {}, 10, stdin='hello'), ('hello', '', 0, None))
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        started = time.monotonic()
        _out, _err, code, error = F._bg_launch(['sleep', '30'], {}, 60, cancel=cancel)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((code, bool(error)), (124, True))
        _out, _err, code, error = F._bg_launch(['sleep', '30'], {}, 1)
        self.assertEqual((code, error), (124, 'launch command timed out after 1 s'))

    def test_the_kernels_memory_kill_is_read_from_the_unit_or_its_stop_record(self) -> None:
        unit = 'ios-linux-app-h85-I-20261210T120000Z-00a1b2'
        cg = self.root / 'app.slice'
        (cg / f'{unit}.service').mkdir(parents=True)
        session = {'run': str(self.root / 'run-x'), 'id': 'bgcache-1'}
        (self.root / 'run-x' / 'run').mkdir(parents=True)
        session['unit'] = unit
        self.assertIsNone(F._bb().oom_kill(session, cg))
        (cg / f'{unit}.service' / 'memory.events').write_text('low 0\nhigh 0\nmax 9\noom 1\noom_kill 1\n')
        (cg / f'{unit}.service' / 'memory.max').write_text('5800000000\n')
        (cg / f'{unit}.service' / 'memory.peak').write_text('5799000000\n')
        self.assertEqual(F._bb().oom_kill(session, cg), {'unit': unit, 'kills': 1, 'limit': 5800000000, 'peak': 5799000000})
        # the unit is gone (--collect): the stop hook's record is what is left
        ctl = self.root / 'controller-runs' / 'app-h85-I-20261210T120000Z-00a1b2'   # its unit's (SEC-2632 F1)
        ctl.mkdir(parents=True, mode=0o700)
        ctl.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
        (ctl / 'unit-cgroup.json').write_text(json.dumps({'cgroup': {'memory': {'oom_kill': 1, 'max': 5, 'peak': 6}}}))
        with mock.patch.dict(F.os.environ, {'FROSTLINE_STATE': str(self.root)}):
            gone = F._bb().oom_kill(session, self.root / 'none')
        self.assertIsNotNone(gone)
        self.assertEqual((gone or {}).get('kills'), 1)

    def test_cache_worker_does_not_inherit_member_attribution(self) -> None:
        with (mock.patch.dict(F.os.environ, ATTRIBUTION),
              mock.patch.object(F.subprocess, 'Popen') as spawn,
              mock.patch.object(F, '_bg_build_cpus', return_value=[0])):
            spawn.return_value.pid = 42
            F._cache_spawn('Settings.app', '', why='test')
            child = spawn.call_args.kwargs['env']
            self.assertFalse(ATTRIBUTION.keys() & child.keys())
            self.assertEqual(child['FROSTLINE_OUTPUT'], 'json')
            self.assertEqual(F.os.environ['FROSTLINE_CALLER'], MEMBER)


    def test_warm_wait_reuses_a_cache_admitted_for_the_active_kit(self) -> None:
        with (mock.patch.object(F, '_admitted_shared_cache', return_value='a' * 64),
              mock.patch.object(F, '_cache_kick_app') as kick):
            result = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=10))
        kick.assert_not_called()
        self.assertEqual(result['dyld_cache'], 'admitted')
        self.assertEqual(result['state'], 'done')

    def adoption(self, *, alive: list[bool], cache: dict | None = None, session_extra: dict | None = None,
                 early: bool = True, supervisor_cli: bytes | None = None, during: Callable[[], None] | None = None,
                 ) -> tuple[dict, mock.MagicMock, str]:
        """Run cmd_cache_build against a live same-kit warm-up whose worker is gone. alive: what supervisor_alive answers on each look."""
        session_id = 'bgcache-20261125T102600'
        session = self.root / 'devices' / F.BG_DEVICE / 'session.json'
        session.parent.mkdir(parents=True)
        cli = supervisor_cli or str(Path(F.CLI_FILE).resolve()).encode()
        prior = dict({'id': session_id, 'state': 'ready', 'supervisor_pid': 42, 'variant': '', 'app': {'source': CANARY_WARM_APP},
                      'supervisor_cli': cli.decode()}, **(session_extra or {}))
        busy = {'ok': False, 'cmd': 'up', 'error': 'busy', 'session': session_id, 'message': CANARY_BUSY}
        looks = iter(alive)
        pending = [during]

        def look(_session: dict) -> bool:
            live = next(looks, False)
            if live and pending[0]:   # the worker is watching the session now: let the test look at the box once
                check, pending[0] = pending[0], None
                check()
            return live

        def launch(argv: list[str], _env: dict[str, str], _timeout: float, stdin: str | None = None, cancel: object = None) -> tuple[str, str, int, None]:
            if '_runtime' in argv:
                SSF.put(session, prior)
                return json.dumps(busy), '', 4, None
            return '', '', 0, None

        if early:
            SSF.put(session, prior)
        with (mock.patch.object(F, 'supervisor_alive', side_effect=look),
              mock.patch.object(F, 'ADOPT_POLL_S', 0.01),
              mock.patch.object(F, '_bg_launch', side_effect=launch) as launched,
              mock.patch.object(F, '_launch_caches', return_value={'dyld_cache': cache} if cache else {}),
              mock.patch.object(F, '_ls_pending', return_value=False),
              mock.patch.object(F, '_bg_restale_drain', return_value=None),
              mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'})):
            result = F.cmd_cache_build(argparse.Namespace(app=CANARY_WARM_APP, variant='', why='setup'))
        return result, launched, session_id

    def test_setup_worker_watches_a_warm_up_whose_worker_died_and_records_its_failure(self) -> None:
        # REVIEW-1559 B1: a duplicate used to record `superseded` and leave; the orphan's later failure was never recorded
        for case, early in (('live at the early check', True), ('seen at the busy refusal', False)):
            with self.subTest(case=case):
                self.tearDown_record()
                result, launched, session_id = self.adoption(alive=[True, True, True, False], early=early)
                self.assertFalse(result['ok'])
                self.assertEqual(launched.call_count, 0 if early else 1)   # never a second `up`, never a `down` of a finished session
                self.assertFalse(any('down' in c.args[0] for c in launched.call_args_list))
                record = F._bg_record()
                self.assertEqual(record['state'], 'failed')
                self.assertEqual(record['exit_status'], F.EXIT['error'])
                self.assertIn(session_id, record['result']['message'])
                self.assertIn('ended without admitting the shared cache', record['result']['message'])
                self.assertFalse(F._bg_busy())
                with mock.patch.object(F, '_admitted_shared_cache', return_value=None):
                    self.assertEqual(F._shared_cache_state()['background'], 'failed')

    def test_setup_worker_watches_a_warm_up_that_is_still_launching(self) -> None:
        # MEASURED lab 3 12-08 04:36Z: a worker stopped mid-launch (as an installer does) left its warm-up `launching`; the next
        # worker's early check and its busy refusal both skipped it (only booting/ready counted), so it recorded failed in 0.7 s and
        # the warm-up stayed live, watched by nobody, for its 23 minutes
        for state in ('launching', 'launch-pending', 'relaunching'):
            for case, early in (('live at the early check', True), ('seen at the busy refusal', False)):
                with self.subTest(state=state, case=case):
                    self.tearDown_record()
                    doc = self.root / 'devices' / F.BG_DEVICE / 'session.json'

                    def drawn(doc: Path = doc) -> None:   # the warm-up reaches its first screen while the worker watches it
                        SSF.put(doc, dict(SSF.STORE.docs[F.BG_DEVICE], state='ready'))

                    result, launched, session_id = self.adoption(alive=[True] * 50, cache={'state': 'admitted', 'key': 'k1'},
                                                                 session_extra={'state': state, 'bound_end': F.time.time() + 1380},
                                                                 early=early, during=drawn)
                    self.assertTrue(result['ok'], F._bg_record().get('result'))
                    downs = [c.args[0][-5:-2] for c in launched.call_args_list if 'down' in c.args[0]]
                    self.assertEqual(downs, [['down', '--session', session_id]])

    def test_a_core_restart_is_not_the_end_of_the_warm_up_a_worker_watches(self) -> None:
        # REVIEW-1746 S3: an unreachable core read as an empty record, so the adopted warm-up "ended" and the build failed
        def restart() -> None:
            SSF.STORE.fail_for = 5

        result, launched, session_id = self.adoption(alive=[True] * 50, cache={'state': 'admitted', 'key': 'k1'},
                                                     session_extra={'bound_end': F.time.time() + 1380}, during=restart)
        self.assertTrue(result['ok'], F._bg_record().get('result'))
        (call,) = launched.call_args_list   # still live: the worker takes the session down itself
        self.assertEqual(call.args[0][-5:-2], ['down', '--session', session_id])
        self.assertEqual(SSF.STORE.fail_for, 0)

    def outage(self, down_exits: list[int], calls_unanswered: int) -> tuple[dict, list[str], str]:
        """A build whose core stops answering as its `up` returns, for the next CALLS_UNANSWERED bounded waits;
        DOWN_EXITS: what each `down` exits with."""
        runtime_run = self.root / 'native-run'
        runtime_run.mkdir()
        ran: list[str] = []
        exits = iter(down_exits)
        unanswered = [0]
        read = F.SS.read

        def launch(argv: list[str], _env: dict[str, str], _timeout: float, stdin: str | None = None, cancel: object = None) -> tuple:
            if 'down' in argv:
                ran.append('down')
                (runtime_run / 'result.json').write_text(json.dumps({'dyld_cache': {'state': 'admitted', 'key': 'k1'}}))
                return '', '', next(exits), None
            ran.append('up')
            session = self.root / 'devices' / F.BG_DEVICE / 'session.json'
            session.parent.mkdir(parents=True)
            SSF.put(session, {'id': words(argv, stdin)[words(argv, stdin).index('--name') + 1], 'state': 'ready'})
            unanswered[0] = calls_unanswered
            return '{"ok":true}\n', '', 0, None

        def stored(device: str) -> dict | None:
            if unanswered[0]:
                unanswered[0] -= 1
                raise F.SS.SessionStoreError(5, 'frostline-core did not answer: test')
            return read(device)

        out = io.StringIO()
        with mock.patch.object(F, '_bg_launch', side_effect=launch), mock.patch.object(F, 'own_app_run', return_value=runtime_run), \
                mock.patch.object(F.SS, 'read', side_effect=stored), mock.patch.object(F.SS, 'retry', lambda call: call()), \
                mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None), \
                mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'}), contextlib.redirect_stdout(out):
            result = F.cmd_cache_build(argparse.Namespace(app=str(self.root / 'Settings.app'), variant='', why='test'))
        self.assertIn('frostline-core did not answer', out.getvalue())
        self.assertFalse(F._bg_busy())
        return result, ran, F._bg_record()['state']

    def test_a_core_silent_past_the_bound_after_up_still_gets_the_down_and_a_record(self) -> None:
        # REVIEW-1746b N1: the read after `up` raised, so the build skipped its own `down` and ended in a traceback
        result, ran, state = self.outage(down_exits=[1], calls_unanswered=1000)
        self.assertEqual((result['ok'], ran, state), (False, ['up', 'down'], 'failed'))
        message = F._bg_record()['result']['message']
        self.assertIn('frostline-core did not answer', message)
        self.assertIn('ends by itself within its 23 minutes', message)

    def test_a_core_back_by_the_down_gives_the_build_its_normal_result(self) -> None:
        result, ran, state = self.outage(down_exits=[0], calls_unanswered=1)
        self.assertEqual((result['ok'], ran, state), (True, ['up', 'down'], 'done'))

    def test_a_down_that_failed_while_the_core_was_silent_runs_again_once_it_is_back(self) -> None:
        result, ran, state = self.outage(down_exits=[1, 0], calls_unanswered=1)
        self.assertEqual((result['ok'], ran, state), (True, ['up', 'down', 'down'], 'done'))

    def test_a_build_failed_only_by_an_unreachable_core_is_no_try_and_queues_a_retry(self) -> None:
        # BUG-cache-build-under-load (lab 10): the core was killed by its watchdog while 16 uncached launches thrashed the box; the
        # failure took one of the key's two tries, so the box stayed uncached until `frostline setup`
        result, ran, state = self.outage(down_exits=[1], calls_unanswered=1000)
        self.assertEqual((result['ok'], state), (False, 'failed'))
        record = F._bg_record()
        self.assertNotIn('k1', record.get('tries') or {})
        self.assertEqual(record['core_lost'], {str(F.CFG.home): 1})
        self.assertIn('a build is queued', record['result']['message'])
        self.assertEqual([r.get('why') for r in self.retries], ['retry: frostline-core was unreachable during the last build'])

    def test_automatic_retries_after_core_losses_are_bounded(self) -> None:
        F._bg_write({'core_lost': {str(F.CFG.home): F.CORE_LOST_RETRIES}})
        result, ran, state = self.outage(down_exits=[1], calls_unanswered=1000)
        record = F._bg_record()
        self.assertEqual(record['core_lost'], {str(F.CFG.home): F.CORE_LOST_RETRIES + 1})
        self.assertIn('no retry left', record['result']['message'])
        self.assertIn('frostline setup', record['result']['message'])
        self.assertEqual(self.retries, [{}])   # nothing was queued

    def lost_core(self, up_reply: str, live: bool, cache: dict | None, during: Callable[[], None] | None = None) -> tuple[dict, list[str]]:
        """A build whose `_runtime up` answers UP_REPLY (the core was lost under it) while its warm-up session is LIVE or not."""
        runtime_run = self.root / 'native-run'
        runtime_run.mkdir()
        ran: list[str] = []
        session = self.root / 'devices' / F.BG_DEVICE / 'session.json'
        looks = [0]

        def caches(_run: object) -> dict:   # the warm-up admits only after a few looks: only a worker that watches it sees that
            looks[0] += 1
            return {'dyld_cache': cache if looks[0] > 3 else {'state': 'not-admitted', 'key': 'k1'}} if cache else {}

        def launch(argv: list[str], _env: dict[str, str], _timeout: float, stdin: str | None = None, cancel: object = None) -> tuple:
            if 'down' in argv:
                ran.append('down')
                return '', '', 0, None
            ran.append('up')
            if during:
                during()
            session.parent.mkdir(parents=True, exist_ok=True)
            SSF.put(session, {'id': words(argv, stdin)[words(argv, stdin).index('--name') + 1], 'state': 'ready', 'supervisor_pid': 42,
                              'bound_end': F.time.time() - 115})   # a watch ends 120 s past the bound: 5 s here
            return up_reply, '', 1, None

        with mock.patch.object(F, '_bg_launch', side_effect=launch), mock.patch.object(F, 'own_app_run', return_value=runtime_run), \
                mock.patch.object(F, 'supervisor_alive', return_value=live), mock.patch.object(F, 'ADOPT_POLL_S', 0.01), \
                mock.patch.object(F, '_launch_caches', side_effect=caches), \
                mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None), \
                mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'}):
            result = F.cmd_cache_build(argparse.Namespace(app=str(self.root / 'Settings.app'), variant='', why='test'))
        return result, ran

    STORE_LOST = json.dumps({'ok': False, 'cmd': '_runtime', 'error': 'internal', 'message': 'frostline _runtime hit an internal error '
                             '(SessionStoreError: [Errno 5] the session store (frostline-core) did not answer: timed out)'})

    def test_a_launch_that_lost_the_core_fails_without_a_try_and_queues_a_retry(self) -> None:
        for reply in (self.STORE_LOST, json.dumps({'ok': False, 'error': 'service_restarting', 'message': 'restarting'})):
            with self.subTest(reply=reply[:40]):
                self.tearDown_record()
                with contextlib.suppress(FileNotFoundError):
                    (self.root / 'native-run' / 'result.json').unlink()
                with contextlib.suppress(OSError):
                    (self.root / 'native-run').rmdir()
                self.retries.clear()
                result, ran = self.lost_core(reply, live=False, cache={'state': 'not-admitted', 'key': 'k1'})
                record = F._bg_record()
                self.assertFalse(result['ok'])
                self.assertNotIn('k1', record.get('tries') or {})
                self.assertIn('a build is queued', record['result']['message'])
                self.assertEqual(len(self.retries), 1)

    def test_after_its_retries_a_build_the_core_failed_counts_as_a_try_and_a_success_resets_the_count(self) -> None:
        # REV-2322 1: past its retries the failure counts, so _cache_lazy's two tries still bound the rebuilds
        F._bg_write({'core_lost': {str(F.CFG.home): F.CORE_LOST_RETRIES}})
        result, ran = self.lost_core(self.STORE_LOST, live=False, cache={'state': 'not-admitted', 'key': 'k1'})
        self.assertEqual(F._bg_record()['tries'], {'k1': 1})
        self.assertEqual(self.retries, [{}])
        self.tearDown_record()
        F._bg_write({'core_lost': {str(F.CFG.home): 1}})
        with contextlib.suppress(OSError):
            for f in (self.root / 'native-run').iterdir():
                f.unlink()
            (self.root / 'native-run').rmdir()
        result = self.build(('{"ok":true}\n', '', 0, None), final_cache={'state': 'admitted', 'key': 'k1'})
        self.assertTrue(result['ok'], F._bg_record().get('result'))
        self.assertNotIn('core_lost', F._bg_record())

    def test_a_retry_never_replaces_a_build_already_queued(self) -> None:
        self.lost_core(self.STORE_LOST, live=False, cache={'state': 'not-admitted', 'key': 'k1'},
                       during=lambda: F._bg_want_write('/other/App.app', 'v2', 'queued by an add'))   # queued while this build ran
        self.assertEqual([(r.get('app'), r.get('why')) for r in self.retries], [('/other/App.app', 'queued by an add')])

    BUSY = {'state': 'not-admitted', 'key': 'k1', 'reason': "CacheBusy('dyld cache namespace is busy')"}

    def busy_build(self, cache: dict[str, Any]) -> dict[str, Any]:
        """one build whose own start came up without the cache for the reason that CACHE has"""
        shutil.rmtree(self.root / 'native-run', ignore_errors=True)
        shutil.rmtree(self.root / 'devices', ignore_errors=True)
        self.retries.clear()
        self.build(('{"ok":true}\n', '', 0, None), final_cache=cache)
        return F._bg_record()

    def test_a_build_that_never_had_the_cache_to_itself_comes_again_and_is_no_try(self) -> None:
        """12-25, two machines: another start held the cache's lock. The build was a failed one, counted against the cache, and nobody asked again"""
        for n in (1, 2):
            record = self.busy_build(self.BUSY)
            self.assertEqual((record['state'], record.get('tries') or {}, record.get('cache_busy')), ('failed', {}, {str(F.CFG.home): n}), record)
            self.assertIn('another start or an update had the shared cache in hand', record['result']['message'])
            self.assertIn('a build is queued', record['result']['message'])
            self.assertEqual([r.get('why') for r in self.retries], ['retry: the shared cache was in use by another start for the whole of the last build'])
        record = self.busy_build(self.BUSY)   # not for ever
        self.assertEqual((record['tries'], self.retries), ({'k1': 1}, [{}]))
        self.assertIn('no retry left: frostline setup starts one', record['result']['message'])

    def test_warm_wait_goes_on_while_a_busy_build_comes_again(self) -> None:
        """the installer's wait took the first word of a build that was already queued again"""
        for n, message in ((1, 'was not admitted within'), (F.CACHE_BUSY_RETRIES + 1, 'the last word of that build')):
            def build(_app: str, n: int = n) -> dict[str, Any]:   # it ended before the wait looks again
                F._bg_write({'state': 'failed', 'pid': 43, 'started': time.time(), 'kit': str(F.CFG.home), 'cache_busy': {str(F.CFG.home): n},
                             'result': {'message': 'the last word of that build'}})
                return {'shared_cache': {'state': 'building'}}
            F.BG_RECORD.unlink(missing_ok=True)
            with (self.subTest(n), mock.patch.object(F, '_runtime_settings_app', return_value=self.root), mock.patch.object(F, 'HUMAN', False),
                  mock.patch.object(F, '_cache_kick_app', side_effect=build), mock.patch.object(F, '_bg_building', return_value=True)):
                self.assertIn(message, F.cmd_warm_wait(argparse.Namespace(since=None, timeout=0.2))['message'])

    def test_a_busy_word_counts_only_where_the_build_did_nothing(self) -> None:
        carried = dict(self.BUSY, reason="CacheAbsent('k1')", carry={'state': 'carried-not-admitted', 'reason': "CacheBusy('x')"})
        self.assertEqual(self.busy_build(carried)['cache_busy'], {str(F.CFG.home): 1})
        built = dict(carried, state='generation-failed', reason="ValueError('builder exited 1')")
        record = self.busy_build(built)
        self.assertNotIn('cache_busy', record)
        self.assertEqual((record['tries'], self.retries), ({'k1': 1}, [{}]))
        self.assertNotIn('cache_busy', self.busy_build({'state': 'admitted', 'key': 'k1'}))

    def test_a_stopped_build_is_never_a_lost_core(self) -> None:
        # REV-2322 r2 3 / REV-2322-opus 5: a build someone stopped is no try and no retry, even if the core restarted meanwhile
        reply = json.dumps({'ok': False, 'error': 'service_restarting', 'message': 'stop requested'})
        _, ran = self.lost_core(reply, live=False, cache={'state': 'not-admitted', 'key': 'k1'})
        self.assertEqual(ran, ['up', 'down'])   # never launched again
        record = F._bg_record()
        self.assertNotIn('core_lost', record)
        self.assertNotIn('k1', record.get('tries') or {})
        self.assertEqual(self.retries, [{}])

    def test_a_store_word_in_a_real_failure_is_not_a_lost_core(self) -> None:
        reply = json.dumps({'ok': False, 'error': 'timeout', 'message': 'no first screen (last log: SessionStoreError retried)'})
        self.lost_core(reply, live=False, cache={'state': 'not-admitted', 'key': 'k1'})
        self.assertEqual(F._bg_record()['tries'], {'k1': 1})

    def test_a_launch_that_failed_by_itself_is_still_a_try_and_no_retry(self) -> None:
        reply = json.dumps({'ok': False, 'cmd': '_runtime', 'error': 'timeout', 'message': 'no first screen in 1500 s'})
        result, ran = self.lost_core(reply, live=True, cache={'state': 'not-admitted', 'key': 'k1'})
        record = F._bg_record()
        self.assertFalse(result['ok'])
        self.assertEqual(record['tries'], {'k1': 1})
        self.assertNotIn('core_lost', record)
        self.assertEqual(ran, ['up', 'down'])   # taken down at once, never watched
        self.assertEqual(self.retries, [{}])

    def test_a_silent_core_is_never_a_quiet_host(self) -> None:
        with mock.patch.object(F, 'stored_sessions', side_effect=F.SS.SessionStoreError(5, 'test')), \
                mock.patch.object(F, 'REORDER_LOAD_MAX', 0):
            self.assertFalse(F._fg_quiet()[0])

    def test_the_build_watchdog_outlives_a_core_restart(self) -> None:
        # its freeze release reads every session: unguarded, the first outage ended the thread, and a paused build stayed paused
        ticks, seen = [], threading.Event()
        real_wait = threading.Event.wait

        def quick(event: threading.Event, timeout: float | None = None) -> bool:
            return real_wait(event, 0.005 if timeout == 5 else timeout)

        def release() -> None:
            ticks.append(1)
            if len(ticks) > 2:
                seen.set()
            else:
                raise F.SS.SessionStoreError(5, 'frostline-core did not answer: test')

        def during() -> None:
            self.assertTrue(real_wait(seen, 5), f'the watchdog stopped after {len(ticks)} ticks')

        with mock.patch.object(threading.Event, 'wait', quick), mock.patch.object(F, '_bg_release_if_due', side_effect=release):
            # early=False: the first look is after this worker's own `up`, so the watchdog is running by then
            self.adoption(alive=[True, True, True, False], early=False, during=during)

    def test_setup_worker_takes_down_an_admitted_warm_up_instead_of_waiting_for_it_to_expire(self) -> None:
        # the original worker runs `down` as soon as `up` returns; an adopter must not hold the lock for the whole 23 minutes
        result, launched, session_id = self.adoption(alive=[True] * 50, cache={'state': 'admitted', 'key': 'k1'},
                                                     session_extra={'bound_end': F.time.time() + 1380})
        self.assertTrue(result['ok'])
        record = F._bg_record()
        self.assertEqual(record['state'], 'done')
        self.assertNotIn('k1', record.get('tries') or {})   # it worked: no try
        (call,) = launched.call_args_list
        self.assertEqual(call.args[0][-5:-2], ['down', '--session', session_id])
        self.assertLess(record['seconds'], 5)

    @staticmethod
    def watchdogs() -> set[threading.Thread]:
        return {t for t in threading.enumerate() if 'watchdog' in t.name}

    def assert_no_watchdog_left(self, before: set[threading.Thread]) -> None:
        """Only the threads started since `before` count, each joined: a count also fell when a thread an earlier test left
        ended mid-test, and the equality failed under load (2026-12-03)."""
        started = self.watchdogs() - before
        for thread in started:
            thread.join(30)
        self.assertEqual([t.name for t in started if t.is_alive()], [])

    def test_a_build_that_raises_still_stops_its_watchdog_and_releases_the_lock(self) -> None:
        before = self.watchdogs()
        with mock.patch.object(F, '_bg_cache_diagnostics', side_effect=RuntimeError('boom')), self.assertRaises(RuntimeError):
            self.adoption(alive=[True, True, False])
        self.assertFalse(F._bg_busy())
        self.assert_no_watchdog_left(before)

    def test_setup_worker_records_the_admission_of_a_warm_up_that_ended_by_itself(self) -> None:
        result, launched, _ = self.adoption(alive=[True, True, False], cache={'state': 'admitted', 'key': 'k1'},
                                            session_extra={'state': 'booting'})
        self.assertTrue(result['ok'])
        self.assertEqual(F._bg_record()['state'], 'done')
        self.assertEqual(launched.call_count, 0)

    def test_a_finished_build_leaves_no_watchdog_thread_behind(self) -> None:
        # REVIEW-1559 r2: a leaked watchdog kept calling the globally patched time.sleep of later tests
        before = self.watchdogs()
        self.adoption(alive=[True, True, False])
        self.assert_no_watchdog_left(before)

    def test_setup_worker_takes_down_a_warm_up_that_outlives_its_bound(self) -> None:
        past = F.time.time() - 300
        result, launched, session_id = self.adoption(alive=[True, True, True], session_extra={'bound_end': past})
        self.assertFalse(result['ok'])
        (call,) = launched.call_args_list
        self.assertEqual(call.args[0][-5:-2], ['down', '--session', session_id])
        self.assertIn('did not end within its bound', F._bg_record()['result']['message'])

    def test_setup_worker_does_not_watch_another_kits_warm_up(self) -> None:
        result, launched, _ = self.adoption(alive=[True, True, True], supervisor_cli=b'/opt/older-kit/stack/tools/frostline.py')
        self.assertFalse(result['ok'])
        self.assertEqual(launched.call_count, 2)   # its own `up` (refused as busy), then its own `down`
        record = F._bg_record()
        self.assertEqual(record['state'], 'failed')
        self.assertEqual(record['result']['up_error'], 'busy')

    LOCK_BUSY = json.dumps({'ok': False, 'cmd': '_runtime', 'error': 'busy', 'message': 'Device bgcache is busy: another `up` or `down` '
                            'on it is in progress. Pick a free device with `--device auto`, or wait a moment and try again.'})

    def transient(self, replies: list[str], orphan_after: int | None = None, cache: dict | None = None,
                  alive: Callable[[dict], bool] = lambda _s: True) -> tuple[dict, list[str]]:
        """A build whose `_runtime up` answers each of REPLIES in turn (then ok). ORPHAN_AFTER: after that many `up`s the launch an
        installer's stopped worker left in flight is recorded on bgcache (same kit, live, admitted)."""
        runtime_run = self.root / 'native-run'
        runtime_run.mkdir()
        ran: list[str] = []
        session = self.root / 'devices' / F.BG_DEVICE / 'session.json'
        session.parent.mkdir(parents=True)
        orphan = 'bgcache-20261208T033820'
        answers = iter(replies)
        ups = [0]

        def launch(argv: list[str], _env: dict[str, str], _timeout: float, stdin: str | None = None, cancel: object = None) -> tuple:
            if 'down' in argv:
                ran.append('down ' + argv[argv.index('--session') + 1])
                return '', '', 0, None
            ran.append('up')
            ups[0] += 1
            if orphan_after is not None and ups[0] >= orphan_after:
                SSF.put(session, {'id': orphan, 'state': 'ready', 'supervisor_pid': 42, 'supervisor_cli': cli.decode(), 'variant': '',
                                  'app': {'source': CANARY_WARM_APP},
                                  'bound_end': F.time.time() + 1380})
            reply = next(answers, None)
            if reply is not None:
                return reply, '', 4 if '"busy"' in reply else 1, None
            SSF.put(session, {'id': words(argv, stdin)[words(argv, stdin).index('--name') + 1], 'state': 'ready'})
            return '{"ok":true}\n', '', 0, None

        cli = str(Path(F.CLI_FILE).resolve()).encode()
        with (mock.patch.object(F, '_bg_launch', side_effect=launch), mock.patch.object(F, 'own_app_run', return_value=runtime_run),
              mock.patch.object(F, 'supervisor_alive', side_effect=alive), mock.patch.object(F, 'ADOPT_POLL_S', 0.01),
              mock.patch.object(F, '_launch_caches', return_value={'dyld_cache': cache or {'state': 'admitted', 'key': 'k1'}}),
              mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None),
              mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'})):
            result = F.cmd_cache_build(argparse.Namespace(app=CANARY_WARM_APP, variant='', why='setup (already set up)'))
        return result, ran

    def test_a_launch_lock_held_by_a_stopped_workers_launch_is_watched_not_a_failure(self) -> None:
        # 12-08 lab 4 03:38Z (and golden 4.38.33, 12-07 17:43Z): an installer stopped the setup's worker while its launch was still
        # starting; the restarted worker's `up` met that launch's lock ("busy", no session named), recorded failed in 30 s and took
        # down only its own name, and the stopped worker's warm-up stayed live, unwatched, for its 23 minutes
        result, ran = self.transient([self.LOCK_BUSY], orphan_after=1)
        self.assertTrue(result['ok'], F._bg_record().get('result'))
        self.assertEqual(F._bg_record()['state'], 'done')
        self.assertEqual(ran, ['up', 'down bgcache-20261208T033820'])   # the orphan is watched and taken down, not left 23 minutes

    def test_a_launch_refused_while_the_core_restarts_is_launched_again(self) -> None:
        # 12-07 lab 4 22:27Z: `the session store refused merge: the Frostline service is restarting` failed the build in 2.4 s
        restarting = json.dumps({'ok': False, 'cmd': '_runtime', 'error': 'internal', 'message': 'frostline _runtime hit an internal error '
                                 '(SessionStoreError: [Errno 5] the session store refused merge: the Frostline service is restarting)'})
        for reply in (restarting, self.LOCK_BUSY):
            with self.subTest(reply=reply[:60]):
                self.tearDown_record()
                with contextlib.suppress(OSError):
                    for f in (self.root / 'native-run').iterdir():
                        f.unlink()
                    (self.root / 'native-run').rmdir()
                with contextlib.suppress(OSError):
                    (self.root / 'devices' / F.BG_DEVICE / 'session.json').unlink()
                    (self.root / 'devices' / F.BG_DEVICE).rmdir()
                result, ran = self.transient([reply])
                self.assertTrue(result['ok'], F._bg_record().get('result'))
                self.assertEqual(ran[:2], ['up', 'up'])

    def test_a_launch_killed_for_memory_is_not_launched_again_whatever_it_answered(self) -> None:
        runtime_run = self.root / 'native-run'
        runtime_run.mkdir()
        ups: list[str] = []

        def launch(argv: list[str], env: dict[str, str], timeout: float, stdin: str | None = None, cancel: threading.Event | None = None) -> tuple:
            if 'down' in argv:
                return '', '', 0, None
            ups.append('up')
            doc = self.root / 'devices' / F.BG_DEVICE / 'session.json'
            doc.parent.mkdir(parents=True, exist_ok=True)
            SSF.put(doc, {'id': words(argv, stdin)[words(argv, stdin).index('--name') + 1]})
            assert cancel is not None and cancel.wait(20), 'nothing ended the launch of a killed build'
            return self.LOCK_BUSY, '', 4, None

        killed = {'unit': 'ios-linux-app-x', 'kills': 1, 'limit': 1 << 30, 'peak': 1 << 30}
        with (mock.patch.object(F, '_bg_launch', side_effect=launch), mock.patch.object(F, 'own_app_run', return_value=runtime_run),
              mock.patch.object(F, '_ls_pending', return_value=False), mock.patch.object(F, '_bg_restale_drain', return_value=None),
              mock.patch.object(F._bb(), 'take', return_value=(None, None)), mock.patch.object(F, 'BG_OOM_POLL_S', 0.05),
              mock.patch.object(F._bb(), 'oom_kill', return_value=killed), mock.patch.dict(F.os.environ, {'FROSTLINE_BG_REORDER': 'off'})):
            out = F.cmd_cache_build(argparse.Namespace(app=str(self.root / 'Settings.app'), variant='', why='test'))
        self.assertFalse(out['ok'])
        self.assertEqual(ups, ['up'])
        self.assertIn('ran out of memory', F._bg_record()['result']['message'])

    def test_a_busy_refusal_on_the_last_attempt_still_adopts_the_warm_up_it_names(self) -> None:
        # REV-2370 r2 S1: the last refusal names the stopped worker's warm-up; it is watched, not left live for 23 minutes
        named = json.dumps({'ok': False, 'cmd': '_runtime', 'error': 'busy', 'session': 'bgcache-20261208T033820',
                            'message': 'Preferences is already launching on device bgcache'})
        result, ran = self.transient([self.LOCK_BUSY] * F.BG_LAUNCH_RETRIES + [named], orphan_after=F.BG_LAUNCH_RETRIES + 1)
        self.assertTrue(result['ok'], F._bg_record().get('result'))
        self.assertEqual(ran, ['up'] * (F.BG_LAUNCH_RETRIES + 1) + ['down bgcache-20261208T033820'])

    def test_a_launch_failure_that_only_quotes_restarting_is_not_launched_again(self) -> None:
        # REV-2370 r2 S2: a real failure whose message quotes a log line is final, not a core restart
        failed = json.dumps({'ok': False, 'cmd': '_runtime', 'error': 'timeout', 'message': 'no first screen (last log: backboardd restarting)'})
        result, ran = self.transient([failed], cache={'state': 'not-admitted', 'key': 'k1'})
        self.assertFalse(result['ok'])
        self.assertEqual(ran.count('up'), 1)

    def test_transient_launch_refusals_are_retried_a_bounded_number_of_times(self) -> None:
        result, ran = self.transient([self.LOCK_BUSY] * 10, cache={'state': 'not-admitted', 'key': 'k1'})
        self.assertFalse(result['ok'])
        self.assertEqual(ran.count('up'), 1 + F.BG_LAUNCH_RETRIES)
        record = F._bg_record()
        self.assertEqual((record['state'], record['result']['up_error']), ('failed', 'busy'))

    def chore(self, looks: list[bool], cache: dict | None = None) -> tuple[dict, list[str]]:
        """a build that is refused while the maps are fetched on the account's other background device; LOOKS: whether that one still lives"""
        refused = json.dumps({'ok': False, 'cmd': '_runtime', 'error': 'busy', 'session': 'bgcache-20261230T183100', 'reason': 'slots',
                              'message': f'ana already runs {F._bb().proto.CHORE_RUNS}'})
        maps = self.root / 'devices' / F.LS_DEVICE / 'session.json'
        maps.parent.mkdir(parents=True)
        SSF.put(maps, {'id': 'prewarm-20261230T183059-abcdef', 'state': 'ready', 'supervisor_pid': 43})
        lives = iter(looks)
        with mock.patch.object(F, 'BG_CHORE_WAIT_S', 0.3):
            return self.transient([refused], cache=cache, alive=lambda s: next(lives, False) if str(s.get('id')).startswith('prewarm-') else True)

    def test_a_build_refused_beside_the_accounts_other_background_job_starts_after_it(self) -> None:
        result, ran = self.chore([True, True, False])
        self.assertTrue(result['ok'], F._bg_record().get('result'))
        self.assertEqual((F._bg_record()['state'], ran.count('up')), ('done', 2))

    def test_a_build_does_not_wait_for_ever_for_the_other_background_job(self) -> None:
        result, ran = self.chore([True] * 10_000, cache={'state': 'not-admitted', 'key': 'k1'})
        self.assertFalse(result['ok'])
        self.assertEqual(ran.count('up'), 1)

    def test_warm_wait_returns_the_failure_of_a_warm_up_it_watched(self) -> None:
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.root)}}))
        t0 = F.time.time()

        def kick(_: str) -> dict:
            self.tearDown_record()
            return {'shared_cache': self.adoption(alive=[True, True, False])[0]['shared_cache']}

        with (mock.patch.object(F, '_cache_tools_problem', return_value=None),
              mock.patch.object(F, '_admitted_shared_cache', return_value=None),
              mock.patch.object(F, '_cache_kick_app', side_effect=kick)):
            result = F.cmd_warm_wait(argparse.Namespace(since=t0 - 1, timeout=600))
        self.assertFalse(result['ok'])
        self.assertEqual(result['state'], 'failed')
        self.assertLess(result['seconds'], 30)
        self.assertIn('ended without admitting the shared cache', result['message'])

    def tearDown_record(self) -> None:
        Path(F.BG_RECORD).unlink(missing_ok=True)
        SSF.STORE.docs.pop(F.BG_DEVICE, None)
        with contextlib.suppress(OSError):
            (self.root / 'devices' / F.BG_DEVICE).rmdir()

    def test_ready_status_and_doctor_replay_the_canary_busy_receipt(self) -> None:
        # Reduced from RESULT-9763fa3fb-bgcache.json. stdout is already truncated in the on-disk receipt.
        result = {'up_ok': False, 'exit_status': 4, 'down_exit_status': 0, 'dyld_cache': {}, 'message': CANARY_BUSY,
                  'output_tail': {'builder': [], 'stderr': [], 'stdout': ['"cmd":"up","error":"busy"']}}
        recorded = {'kit': str(F.CFG.home), 'state': 'failed', 'exit_status': 1, 'app': CANARY_WARM_APP,
                    'why': 'setup', 'started': 1795602452.6621091, 'result': result}
        F._bg_write(recorded)
        previous_launch = self.root / 'session.json'
        previous_launch.write_text(json.dumps({'device': 'member-device', 'app_run': str(self.root)}))
        (self.root / 'result.json').write_text(json.dumps({'dyld_cache': {'state': 'admitted'}}))
        with (mock.patch.object(F, '_admitted_shared_cache', return_value='a' * 64),
              mock.patch.object(F, 'stored_sessions', return_value={'member-device': {'device': 'member-device', 'app_run': str(self.root)}}),
              mock.patch.object(F, 'own_app_run', return_value=self.root)):
            status = STATUS_STEP.extras(F.CommandHost(vars(F)))['shared_cache']
            assert isinstance(status, dict)
            self.assertTrue(status['ready'])
            self.assertEqual(status['last_launch'], 'admitted')
            self.assertEqual(status['background'], 'superseded')
            self.assertTrue(self.doctor()['ok'])
        with mock.patch.object(F, '_admitted_shared_cache', return_value=None):
            self.assertEqual(F._shared_cache_state()['background'], 'failed')
            self.assertEqual(self.doctor()['status'], 'fail')
        self.assertEqual(F._bg_record(), recorded)
        with mock.patch.object(F, '_admitted_shared_cache', return_value='a' * 64):
            for failure in (dict(result, down_error='teardown failed'), dict(result, up_error='busy'),
                            dict(result, message='host busy'), dict(result, output_tail={'stdout': ['"error":"full"']})):
                F._bg_write(dict(recorded, result=failure))
                self.assertEqual(F._shared_cache_state()['background'], 'failed')

    def test_warm_wait_rejects_an_old_receipt_without_current_admission(self) -> None:
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.root)}}))
        F._bg_write({'state': 'done', 'started': F.time.time(), 'result': {'dyld_cache': {'state': 'admitted'}}})
        clock = Clock()
        with (mock.patch.multiple(F.time, time=clock.now, monotonic=clock.now, sleep=clock.sleep),
              mock.patch.object(F, '_cache_tools_problem', return_value=None),
              mock.patch.object(F, '_admitted_shared_cache', return_value=None),
              mock.patch.object(F, '_cache_kick_app', return_value={})):
            result = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=10))
        self.assertFalse(result['ok'])
        self.assertIn('not admitted within 10 s', result['message'])

    def test_warm_wait_ignores_a_preceding_failure_after_starting_a_new_worker(self) -> None:
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.root)}}))
        now = F.time.time()
        earlier = json.dumps({'state': 'failed', 'pid': 41, 'started': now, 'kit': str(F.CFG.home)})
        current = json.dumps({'state': 'done', 'pid': 42, 'started': now})
        for kick in ({'pid': 42}, {'state': 'queued'}, {'pid': 43}):
            with self.subTest(kick=kick):
                clock = Clock()
                with (mock.patch.object(F, '_bg_record', side_effect=map(json.loads, [earlier, earlier, current])),
                      mock.patch.object(F, '_cache_tools_problem', return_value=None),
                      mock.patch.object(F, '_admitted_shared_cache', side_effect=[None, None, 'a' * 64]),
                      mock.patch.multiple(F.time, time=clock.now, monotonic=clock.now, sleep=clock.sleep),
                      mock.patch.object(F, '_cache_kick_app', return_value={'shared_cache': kick})):
                    result = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=10))
                self.assertTrue(result['ok'])
                self.assertEqual(result['dyld_cache'], 'admitted')

    def test_warm_wait_rekicks_after_a_different_kits_worker(self) -> None:
        clock = Clock()
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.root)}}))
        prior = {'state': 'building', 'pid': 41, 'kit': '/old-kit', 'started': clock.now()}
        F._bg_write(prior)

        def kick(_: str) -> dict:
            if spawn.call_count == 1:
                F._bg_write(dict(prior, state='done'))
                return {'shared_cache': {'state': 'building'}}
            F._bg_write({'state': 'failed', 'pid': 42, 'kit': str(F.CFG.home), 'started': clock.now(),
                         'result': {'message': 'current builder failed'}})
            return {'shared_cache': {'pid': 42}}

        with (mock.patch.multiple(F.time, time=clock.now, monotonic=clock.now, sleep=clock.sleep),
              mock.patch.object(F, '_cache_tools_problem', return_value=None),
              mock.patch.object(F, '_admitted_shared_cache', return_value=None),
              mock.patch.object(F, '_cache_kick_app', side_effect=kick) as spawn):
            result = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=15))
        self.assertEqual(spawn.call_count, 2)
        self.assertFalse(result['ok'])
        self.assertEqual(result['message'], 'current builder failed')

    def test_warm_wait_uses_only_current_failures_since_a_queued_kick(self) -> None:
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.root)}}))
        current_kit = str(F.CFG.home)
        for label, kit, age, kick, fails in (
            ('old attempt published late', current_kit, -1, {'state': 'queued'}, False),
            ('different kit with matching pid', '/old-kit', 0, {'pid': 42}, False),
            ('current attempt failed', current_kit, 1, {'state': 'queued'}, True),
        ):
            with self.subTest(label=label):
                clock = Clock()
                receipt = {'state': 'failed', 'pid': 42, 'kit': kit, 'started': clock.now() + age,
                           'result': {'message': 'worker failed'}}
                with (mock.patch.object(F, '_bg_record', side_effect=[{}, receipt, receipt]),
                      mock.patch.object(F, '_cache_tools_problem', return_value=None),
                      mock.patch.object(F, '_admitted_shared_cache', side_effect=[None, None, 'a' * 64]),
                      mock.patch.multiple(F.time, time=clock.now, monotonic=clock.now, sleep=clock.sleep),
                      mock.patch.object(F, '_cache_kick_app', return_value={'shared_cache': kick})):
                    result = F.cmd_warm_wait(argparse.Namespace(since=clock.now() - 10, timeout=10))
                if fails:
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['message'], 'worker failed')
                else:
                    self.assertTrue(result['ok'])
                    self.assertEqual(result['dyld_cache'], 'admitted')

    def test_warm_wait_caps_the_busy_host_wait_and_explains_timeout(self) -> None:
        clock = Clock()
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.root)}}))
        with (mock.patch.multiple(F.time, time=clock.now, monotonic=clock.now, sleep=clock.sleep),
              mock.patch.object(F, '_cache_tools_problem', return_value=None),
              mock.patch.object(F, '_admitted_shared_cache', return_value=None),
              mock.patch.object(F, '_cache_kick_app', return_value={'shared_cache': {'state': 'queued'}})):
            result = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=5))
        self.assertFalse(result['ok'])
        self.assertEqual(result['seconds'], 5)
        self.assertIn('within 5 s; a busy host', result['message'])
        self.assertIn('frostline wait --for cache-ready', result['message'])

    def test_installer_warm_progress_stays_on_stderr_in_json_mode(self) -> None:
        clock = Clock()
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.root)}}))
        stderr = io.StringIO()
        with (mock.patch.multiple(F.time, time=clock.now, monotonic=clock.now, sleep=clock.sleep),
              mock.patch.object(F, 'HUMAN', False),
              mock.patch.dict(F.os.environ, {'FROSTLINE_WARM_PROGRESS': '1'}),
              mock.patch.object(F, '_cache_tools_problem', return_value=None),
              mock.patch.object(F, '_admitted_shared_cache', return_value=None),
              mock.patch.object(F, '_cache_kick_app', return_value={}),
              contextlib.redirect_stderr(stderr)):
            F.cmd_warm_wait(argparse.Namespace(since=0, timeout=17))
        self.assertIn('warming up: 0 s', stderr.getvalue())
        self.assertIn('warming up: 15 s', stderr.getvalue())

    def test_build_records_exit_output_and_native_reason_flushed_at_down(self):
        out = self.build(('{"ok":true}\n', 'up note\n', 0, None),
                         {'state': 'generation-failed', 'reason': 'kit inputs unreadable\npermission denied'})
        record = F._bg_record()
        self.assertFalse(out['ok'])
        self.assertEqual(record['state'], 'failed')
        self.assertEqual(record['exit_status'], F.EXIT['error'])
        self.assertEqual(record['result']['exit_status'], 0)
        self.assertEqual(record['result']['message'], 'kit inputs unreadable permission denied')
        self.assertEqual(record['result']['output_tail'],
                         {'stdout': ['{"ok":true}'], 'stderr': ['up note'],
                          'builder': ['builder started', 'could not open kit inputs']})

    def test_successful_uncached_launch_names_missing_runtime_tools(self):
        base = self.root / 'runtime'
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(base)}}))
        result = self.build(('{"ok":true}\n', '', 0, None))['shared_cache']['result']
        self.assertEqual(result['exit_status'], 0)
        self.assertIn(str(base) + '.tools', result['message'])
        self.assertEqual({k: result[k] for k in ('next', 'hint')}, F.CACHE_TOOLS_REPAIR.said())
        cache = STATUS_STEP.extras(F.CommandHost(vars(F)))['shared_cache']
        assert isinstance(cache, dict)
        self.assertEqual(cache['next'].said(), F.CACHE_TOOLS_REPAIR.said())

    def on_two_file_systems(self) -> str:
        """machine.json's runtime on /proc, the account's views beside it: two file systems, as with a store on a tmpfs (issue #3)"""
        views = self.root / 'protected/views'
        views.mkdir(parents=True)
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': '/proc'}}))
        for where, name, value in ((F, '_cache_tools_problem', lambda: None), (F.CFG, 'protected', views.parent)):
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        why = F._cache_apart()
        assert why is not None
        self.assertIn('iOS is on one disk (/proc, proc)', why)
        self.assertIn(f"your phones' files on another ({views}, ", why)
        self.assertEqual([F._bb().as_a_person_sees('/var/lib/frostline/' + x) for x in ('cache/runtimes/ios-26.5/RuntimeRoot', 'protected/views')],
                         ['/var/lib/frostline-store', '~/.local/state/frostline'])   # what `df` takes in the person's own shell
        return why

    def test_two_file_systems_are_named_before_a_build_and_none_starts(self) -> None:
        why = self.on_two_file_systems()
        with mock.patch.object(F.subprocess, 'Popen', side_effect=AssertionError('a build was started')):
            started = F._cache_spawn('/x/Settings.app', '', why='setup')
        self.assertEqual((started['state'], started['note'], started['next']), ('unavailable', why, F._bb().ONE_FILE_SYSTEM))
        with mock.patch.object(F, '_cache_kick_app', side_effect=AssertionError('a build was asked for')):
            waited = F.cmd_warm_wait(argparse.Namespace(since=None, timeout=600))
        self.assertEqual((waited['ok'], waited['message']), (False, why))

    def test_two_file_systems_are_what_status_doctor_and_up_say_whatever_the_last_build_said(self) -> None:
        self.write_failure()
        why = self.on_two_file_systems()
        cache = STATUS_STEP.extras(F.CommandHost(vars(F)))['shared_cache']
        assert isinstance(cache, dict)
        self.assertEqual((cache['reason'], cache['next']), (why, F._bb().ONE_FILE_SYSTEM))
        doctor = self.doctor()
        self.assertEqual((doctor['ok'], doctor['status']), (True, 'warn'))   # the installer's self-test ends an install on a failure
        row = doctor['checks'][0]
        self.assertIn(why, row['saw'])
        self.assertEqual(row['fix'], F.ERR.in_a_line(F._bb().ONE_FILE_SYSTEM.said()))
        with contextlib.redirect_stderr(io.StringIO()):
            warning = F._cache_launch_warning('')
        self.assertIn(why, warning)
        self.assertNotIn('frostline setup', warning)

    def test_a_cache_from_before_the_second_disk_is_none_and_one_file_system_says_nothing(self) -> None:
        """MEASURED 12-23: the store moved with its cache to a second disk. `wait --for cache-ready` said ready, and the phone ran without"""
        self.on_two_file_systems()
        apart = F._cache_apart
        with mock.patch.object(F, '_cache_apart', side_effect=apart) as asked:
            self.assertIsNone(F._admitted_shared_cache())
            asked.assert_called_once()   # before it looks for a published one
        for path in (str(self.root), str(self.root / 'gone')):   # the same file system; a runtime that is not there (another message's)
            (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': path}}))
            self.assertIsNone(F._cache_apart())
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': '/proc'}}))
        with mock.patch.object(F, '_cache_tools_problem', return_value='runtime cache tools missing'):
            self.assertIsNone(F._cache_apart())   # a runtime image: its own message and fix

    def test_exit_timeout_and_no_result_have_reasons(self):
        for exit_status, error, stderr, expected in (
            (124, 'launch command timed out after 1700 s', 'warming\n', 'timed out'),
            (7, None, 'cannot open runner\n', 'cannot open runner'),
            (0, None, '', 'did not record a shared cache admission'),
        ):
            with self.subTest(exit_status=exit_status):
                reason, tail = F._bg_cache_diagnostics({'ok': exit_status == 0}, {}, exit_status, error, '', stderr, None)
                self.assertIn(expected, reason)
                self.assertEqual(tail['stderr'], stderr.splitlines())

    def write_failure(self):
        F._bg_write({'state': 'failed', 'pid': 42, 'result': {'up_ok': True, 'dyld_cache': {}, 'message': 'builder inputs missing'}})

    def doctor(self) -> dict:
        with (mock.patch('frostline_hostcheck.run', return_value={'ok': True, 'status': 'ok', 'checks': []}),
              mock.patch.object(F, 'selftest_checks', return_value=({}, [])),   # the machine's own rows (the kit, setup, disk) are not this test's
              mock.patch('frostline_hostcheck.codemode_check', return_value={'name': 'code mode sandbox', 'status': 'ok'}),   # nor the worker
              mock.patch.object(F, 'HUMAN', False)):
            return HR.doctor(argparse.Namespace(run=None, host=True), F.CommandHost(vars(F)))

    def test_status_doctor_and_mcp_keep_failed_cache_reason(self):
        self.write_failure()
        status = STATUS_STEP.extras(F.CommandHost(vars(F)))
        assert isinstance(status["shared_cache"], dict)
        note = 'cache: failed (builder inputs missing), launches are uncached'
        self.assertEqual(status['shared_cache']['note'], note)
        self.assertFalse(status['shared_cache']['ready'])
        doctor = self.doctor()
        self.assertFalse(doctor['ok'])
        self.assertEqual(doctor['status'], 'fail')
        self.assertEqual(doctor['checks'][0]['saw'], note + '; WebGL in web views is off in them')
        self.assertEqual(doctor['checks'][0]['status'], 'fail')
        self.assertIn('_warm-wait --timeout', doctor['checks'][0]['fix'])
        self.assertNotIn('sudo', doctor['checks'][0]['fix'])
        default = F.parser(command='_warm-wait').parse_args(['_warm-wait']).timeout
        self.assertEqual(default, 2700)
        self.assertIn(f'_warm-wait --timeout {default:g} --json', doctor['checks'][0]['fix'])

    def test_doctor_warns_before_first_build(self) -> None:
        for missing in (None, 'missing cache tools'):
            with (self.subTest(missing=missing),
                  mock.patch.object(F, '_cache_tools_problem', return_value=missing)):
                doctor = self.doctor()
                self.assertTrue(doctor['ok'])
                self.assertEqual(doctor['status'], 'warn')
                self.assertIn(F.ERR.in_a_line(F.CACHE_TOOLS_REPAIR.said()) if missing else '_warm-wait', doctor['checks'][0]['fix'])
        with mock.patch.object(F, '_admitted_shared_cache', return_value='a' * 64):
            self.assertTrue(self.doctor()['ok'])
        with mock.patch.dict(F.os.environ, {'FROSTLINE_DYLD_CACHE': 'off'}):
            self.assertTrue(self.doctor()['ok'])

    def test_doctor_shows_pending_cache_work_ahead_of_an_old_failure(self) -> None:
        self.write_failure()
        for phase in ('queued', 'starting', 'building'):
            with (self.subTest(phase=phase),
                  mock.patch.object(F, '_bg_starting', return_value=phase == 'starting'),
                  mock.patch.object(F, '_bg_building', return_value=phase == 'building')):
                if phase == 'queued':
                    F.BG_WANT.write_text('{}')
                else:
                    F.BG_WANT.unlink(missing_ok=True)
                doctor = self.doctor()
                self.assertTrue(doctor['ok'])
                self.assertEqual(doctor['status'], 'warn')
                row = doctor['checks'][0]
                self.assertEqual(row['name'], 'shared cache')
                self.assertEqual(row['status'], 'warn')
                self.assertIn(phase, row['saw'])
                self.assertIn('launches are uncached', row['saw'])
                self.assertIn('WebGL in web views is off in them', row['saw'])
                self.assertEqual(row['fix'], 'frostline status')

    def test_doctor_fails_for_an_interrupted_build(self) -> None:
        F._bg_write({'state': 'building'})
        with (mock.patch.object(F, '_bg_building', return_value=False),
              mock.patch.object(F, '_bg_busy', return_value=False)):
            self.assertFalse(self.doctor()['ok'])

    def test_doctor_ignores_a_failed_receipt_when_the_cache_is_admitted(self) -> None:
        # launches use the admitted key, so doctor passes; the state still names the failure and its retry (12-07 golden 4.38.33:
        # `wait --for cache-ready` read "admitted" and answered ok over a build that had failed, so its passes never ran)
        self.write_failure()
        with mock.patch.object(F, '_admitted_shared_cache', return_value='a' * 64):
            row = F._shared_cache_state()
            self.assertEqual(row['background'], 'failed')
            self.assertEqual((row['reason'], row['next']), ('builder inputs missing', F.CACHE_RETRY))
            self.assertIn('build failed (builder inputs missing)', row['note'])
            self.assertFalse(row.get('uncached'))
            doctor = self.doctor()
        self.assertTrue(doctor['ok'])
        self.assertNotIn('shared_cache', doctor)
        self.assertNotIn('shared cache', {row['name'] for row in doctor['checks']})

    def test_an_old_failure_is_not_told_over_a_cache_that_is_there(self) -> None:
        """12-25: `wait --for cache-ready` answered "internal" until the next `setup`, beside phones that started with the cache"""
        key = 'a' * 64
        receipt = F.CFG.protected / 'dyld' / key / 'receipt.json'
        failed = {'state': 'failed', 'pid': 42, 'started': 100, 'finished': 200}
        launched: dict[str, Any] = {}
        real_stat = Path.stat
        published: list[float] = []

        def stat(path: Path, **kw: Any) -> Any:  # noqa: ANN401
            if path == receipt:
                if not published:
                    raise FileNotFoundError(path)
                return SimpleNamespace(st_mtime=published[0])
            return real_stat(path, **kw)

        def said() -> tuple[str, bool]:
            state = F._shared_cache_state()
            return state['background'], F._cache_ready(state)

        with (mock.patch.object(F, '_admitted_shared_cache', return_value=key), mock.patch.object(Path, 'stat', stat),
              mock.patch.object(F, 'stored_sessions', lambda *_: launched), mock.patch.object(F, 'own_app_run', side_effect=lambda s: s),
              mock.patch.object(F, '_launch_caches', side_effect=lambda s: {'dyld_cache': s['took']})):
            F._bg_write(dict(failed, result={'dyld_cache': self.BUSY, 'message': 'busy'}))
            self.assertEqual(said(), ('superseded', True))
            # 12-07, golden 4.38.33: the build published the cache and then failed, so its passes did not run. That is still told
            F._bg_write(dict(failed, result={'up_ok': False, 'message': 'the warm-up did not reach ready'}))
            published[:] = [150]
            self.assertEqual(said()[0], 'failed')
            launched['one'] = {'device': 'one', 't_up': 190, 'took': {'state': 'admitted', 'key': key}}   # it began before the build ended
            launched['build'] = {'device': F.BG_DEVICE, 't_up': 300, 'took': {'state': 'admitted', 'key': key}}
            launched['bare'] = {'device': 'bare', 't_up': 300, 'took': {'state': 'not-admitted', 'key': key}}
            launched['other'] = {'device': 'other', 't_up': 300, 'took': {'state': 'admitted', 'key': 'b' * 64}}
            self.assertEqual(said()[0], 'failed')
            launched['two'] = {'device': 'two', 't_up': 300, 'took': {'state': 'admitted', 'key': key}}
            self.assertEqual(said()[0], 'superseded')
            launched.clear()
            self.assertEqual(said()[0], 'failed')
            published[:] = [250]   # another start brought it after the build had ended
            self.assertEqual(said()[0], 'superseded')

    def test_status_and_doctor_name_a_stored_copy_that_did_not_pass(self) -> None:
        views = self.root / 'views'
        record = views / ('c' * 64) / 'record.json'
        record.parent.mkdir(parents=True)
        record.write_text('{}')
        held = record.stat()
        note = views / f'.aside-{"c" * 64}.json'
        note.write_text(json.dumps({'record': [held.st_ino, held.st_size, held.st_mtime_ns], 'at': 1798200000.0}))
        with mock.patch.object(F.CFG, 'protected', self.root), \
                mock.patch.object(F, '_doctor_shared_cache', return_value=None):
            told = STATUS_STEP.extras(F.CommandHost(vars(F)))['stored_views']
            assert isinstance(told, dict)
            self.assertEqual((told['views'], told['at']), (['c' * 16], 1798200000.0))
            self.assertIn('A stored copy of iOS did not pass its check', told['note'])
            row = next(r for r in self.doctor()['checks'] if r['name'] == 'stored copies of iOS')
            self.assertEqual((row['status'], row['saw']), ('warn', told['note']))
            self.assertTrue(row['fix'].startswith('frostline gc'), row['fix'])
            record.write_text('{"built": "again"}')   # repaired: nothing to say
            self.assertNotIn('stored_views', STATUS_STEP.extras(F.CommandHost(vars(F))))
            self.assertNotIn('stored copies of iOS', {r['name'] for r in self.doctor()['checks']})

    def test_a_stale_published_generation_points_at_gc_not_setup(self) -> None:
        # lab 10 12-14: a published generation whose view was built again can never be admitted, and `frostline setup` only builds
        # the same key again; the store's prune (frostline gc) is what drops it
        F._bg_write({'state': 'failed', 'pid': 42, 'result': {'dyld_cache': {
            'reason': "ValueError('a published generation cannot be relocated in place')"}}})
        row = F._shared_cache_state()
        self.assertEqual(row['background'], 'failed')
        self.assertEqual(row['next'], F.CACHE_GC)
        self.assertEqual(F.CACHE_GC.said()['next'], 'frostline gc')
        F._bg_write({'state': 'failed', 'pid': 42, 'result': {'dyld_cache': {'reason': 'x'}, 'next': 'recorded fix'}})
        self.assertEqual(F._shared_cache_state()['next'].said(), {'hint': 'recorded fix'})   # what the build recorded still wins

    def test_a_build_refused_as_stale_published_heals_once_through_the_store_prune(self) -> None:
        # root 12-14: a user rolling back to an old kit is never told to run gc; the build asks the store prune itself, once
        import frostline_store
        key, refusal = 'a' * 64, "ValueError('a published generation cannot be relocated in place')"
        calls = []

        def prune(dry_run: bool) -> dict:
            calls.append(dry_run)
            return {'accounts': [{'removed': [key, 'b' * 64], 'stale': [key]}]}

        rec: dict = {}
        with mock.patch.object(frostline_store, 'ask_to_prune', prune), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(F._bb().heal_stale(rec, str(F.CFG.home), key, 'builder inputs missing'))   # another refusal: nothing asked
            self.assertEqual(calls, [])
            self.assertEqual(F._bb().heal_stale(rec, str(F.CFG.home), key, refusal)['dropped'], [key])
            self.assertEqual(calls, [False])
            self.assertIsNone(F._bb().heal_stale(rec, str(F.CFG.home), key, refusal))   # once per kit and key
            self.assertEqual(calls, [False])
        self.assertIn('dropped the published generation aaaaaaaaaaaa', err.getvalue())

    def test_what_a_new_cache_replaced_goes_when_it_is_admitted(self) -> None:
        # 12-24: after an update by the install line the retired kit's cache and view (5.4 GB) stayed until the next update
        import frostline_store
        gone = {'count': 2, 'gb': 5.36, 'accounts': [{'removed': ['a' * 64], 'views': {'removed': ['b' * 64], 'bytes': 2090000000}}]}
        for cache, installed, reply, asked in (
            ({'state': 'admitted', 'key': 'k1'}, True, gone, [False]),
            ({'state': 'admitted', 'key': 'k1'}, True, {'count': 0, 'gb': 0.0, 'accounts': []}, [False]),
            ({'state': 'admitted', 'key': 'k1'}, True, None, [False]),   # nothing published, or no namespace
            ({'state': 'admitted', 'key': 'k1'}, True, {'error': 'the namespace service did not answer: x'}, [False]),
            ({'state': 'admitted', 'key': 'k1'}, False, gone, []),   # a checkout never cleans up the store of the kit beside it
            ({'state': 'not-admitted', 'key': 'k1', 'reason': 'x'}, True, gone, []),   # the next try starts from that cache
        ):
            with self.subTest(cache=cache['state'], installed=installed, reply=reply):
                calls: list[bool] = []
                self.tearDown_record()
                shutil.rmtree(self.root / 'native-run', ignore_errors=True)
                with mock.patch.object(F, 'INSTALLED', installed), contextlib.redirect_stderr(io.StringIO()) as err, \
                        mock.patch.object(frostline_store, 'ask_to_prune', lambda dry, reply=reply, calls=calls: calls.append(dry) or reply):
                    result, _ran = self.transient([], cache=cache)
                self.assertEqual((calls, result['ok']), (asked, cache['state'] == 'admitted'))
                cleared = F._bg_record().get('cleared') or {}
                if asked and reply is gone:
                    self.assertEqual((cleared['what'], cleared['gb']), ('1 shared cache and 1 view no kit uses', 5.36))
                    self.assertIn('frostline: removed 1 shared cache and 1 view no kit uses, 5.36 GB', err.getvalue())
                else:
                    self.assertEqual(cleared, {})

    def test_a_stale_heal_of_another_key_is_no_heal_of_this_one(self) -> None:
        # SEC-3120 F4 (M11): the prune dropped a stale generation, but not the one this build failed on
        import frostline_store
        reply = {'accounts': [{'removed': ['b' * 64], 'stale': ['b' * 64]}]}
        with mock.patch.object(frostline_store, 'ask_to_prune', lambda dry_run: reply), contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(F._bb().heal_stale({}, str(F.CFG.home), 'a' * 64, 'a published generation cannot be relocated in place'))

    def test_a_prune_that_could_not_judge_the_key_is_asked_again(self) -> None:
        # SEC-3120 F5: the account's folder was locked (a build or admission of its own), or the service did not answer
        import frostline_store
        key, refusal, calls = 'a' * 64, 'a published generation cannot be relocated in place', []
        replies = [{'accounts': [{'removed': [], 'kept': {key: "the account's shared-cache folder is locked (...)"}}]},
                   {'error': 'the namespace service did not answer: x'},
                   {'accounts': [{'removed': [key], 'stale': [key]}]}]

        def prune(dry_run: bool) -> dict:
            calls.append(dry_run)
            return replies[len(calls) - 1]

        rec: dict = {}
        with mock.patch.object(frostline_store, 'ask_to_prune', prune), contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(F._bb().heal_stale(rec, str(F.CFG.home), key, refusal))
            self.assertIsNone(F._bb().heal_stale(rec, str(F.CFG.home), key, refusal))
            self.assertEqual(F._bb().heal_stale(rec, str(F.CFG.home), key, refusal)['dropped'], [key])
            self.assertIsNone(F._bb().heal_stale(rec, str(F.CFG.home), key, refusal))
        self.assertEqual(len(calls), 3)

    def test_the_gc_hint_reads_the_cache_reason_not_a_builder_line(self) -> None:
        # SEC-3120 F3: the combined message can end in a line of the guest-written builder log
        F._bg_write({'state': 'failed', 'pid': 42, 'result': {'dyld_cache': {'reason': 'build failed'},
                                                              'message': 'x: a published generation cannot be relocated in place'}})
        self.assertEqual(F._shared_cache_state()['next'], F.CACHE_RETRY)

    def test_an_account_error_in_the_prune_is_asked_again(self) -> None:
        import frostline_store
        key, rec = 'a' * 64, {}
        reply = {'accounts': [{'uid': 1, 'removed': [], 'kept': {}, 'error': 'RecursionError: x'}]}
        with mock.patch.object(frostline_store, 'ask_to_prune', lambda dry_run: reply), contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(F._bb().heal_stale(rec, str(F.CFG.home), key, 'a published generation cannot be relocated in place'))
        self.assertNotIn(str(F.CFG.home), rec.get('stale_heal', {}))

    def test_the_build_heals_on_the_cache_reason_and_queues_one_build(self) -> None:
        # SEC-3120 F3 and F6: the heal gets the dyld_cache record's own reason; a queued build is not written over
        seen = []
        dc = {'key': 'a' * 64, 'reason': 'the cache reason'}
        with mock.patch.object(F._bb(), 'heal_stale', lambda rec, kit, key, reason: seen.append((key, reason)) or {'dropped': [key]}):
            F.BG_WANT.unlink(missing_ok=True)
            rec = {'result': {'message': 'a combined message'}}
            self.assertTrue(F._bg_heal_after_build(rec, dc, 'App.app', ''))
            self.assertEqual(seen, [('a' * 64, 'the cache reason')])
            self.assertEqual(rec['healed'], {'dropped': ['a' * 64]})
            self.assertIn('view was built again', F.BG_WANT.read_text())
            F.BG_WANT.write_text('{"app": "queued"}\n')
            F._bg_heal_after_build({}, dc, 'App.app', '')
            self.assertEqual(F.BG_WANT.read_text(), '{"app": "queued"}\n')
            F.BG_WANT.unlink()

    def test_a_stale_heal_that_drops_nothing_says_so(self) -> None:
        import frostline_store
        with mock.patch.object(frostline_store, 'ask_to_prune', lambda dry_run: {'accounts': [{'removed': [], 'stale': ['a' * 64]}]}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(F._bb().heal_stale({}, str(F.CFG.home), 'a' * 64, 'a published generation cannot be relocated in place'))
        self.assertIn('dropped no stale generation', err.getvalue())

    def test_every_host_doctor_check_matches_the_row_schema(self) -> None:
        stack = self.root / 'stack'
        (stack / 'tools').mkdir(parents=True)
        (stack / 'tools/kit_verify.py').touch()
        runtime = self.root / 'runtime'
        runtime.mkdir()
        (runtime / 'receipt.json').write_text('{}')
        (self.root / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(runtime)}}))
        cfg = SimpleNamespace(home=self.root, stack=stack, state=self.root, protected=self.root, cache=self.root, installed=True)

        def broken_extension(*, issues: list[str]) -> tuple:
            issues.append('invalid fixture manifest')
            return ()

        with (mock.patch.object(F, 'CFG', cfg), mock.patch.object(F, 'HUMAN', False),
              mock.patch('frostline_hostcheck.platform.machine', return_value='aarch64'),
              mock.patch('frostline_hostcheck.platform.release', return_value='7.0.0-1020-azure'),
              mock.patch('frostline_hostcheck.cpu_features', return_value=(set(), 'fixture CPU')),
              mock.patch('frostline_hostcheck.subprocess.run', return_value=SimpleNamespace(
                  returncode=0, stdout='kit verify: OK (1/1)\nkillrun.py', stderr='')),
              mock.patch('frostline_ext.shipped_extensions', side_effect=broken_extension),
              mock.patch.object(F, '_doctor_shared_cache') as cache,
              mock.patch.object(F, 'native_raw_orphans', return_value={'count': 1, 'gb': 3.0})):
            for status, hint in (('warn', {}), ('fail', {'next': '   '})):
                cache.return_value = {'check_status': status, 'note': 'shared cache receipt has no repair hint', **hint}
                rows = json.loads(json.dumps(F.ERR.settled(HR.doctor(argparse.Namespace(run=None, host=True), F.CommandHost(vars(F))))))['checks']
                by_name = {row['name']: row for row in rows}
                self.assertTrue({'arch', 'kernel PROCMAP_QUERY', 'kernel PIDFD_GET_INFO', 'runtime', 'kit', 'host tools',
                                 'extension manifests', 'shared cache', 'native recording scratch',
                                 'code mode sandbox'} <= by_name.keys())
                for row in rows:
                    with self.subTest(name=row['name'], cache_status=status):
                        self.assertEqual(row.keys(), {'name', 'status', 'saw', 'fix'})
                        self.assertIn(row['status'], {'ok', 'warn', 'fail'})
                        for field in ('name', 'saw'):
                            self.assertIsInstance(row[field], str)
                            self.assertTrue(row[field].strip())
                        if row['status'] != 'ok' or row['fix'] is not None:
                            self.assertIsInstance(row['fix'], str)
                            self.assertTrue(row['fix'].strip())
                self.assertEqual(by_name['shared cache']['status'], status)
                self.assertIn('frostline status', by_name['shared cache']['fix'] or '')

    def test_launch_and_ui_test_advice_goes_to_stderr(self):
        self.write_failure()
        for xct, ui_test in [(False, False), (True, False), (True, True)]:
            with self.subTest(xct=xct, ui_test=ui_test), contextlib.redirect_stderr(io.StringIO()) as stderr:
                warning = F._cache_launch_warning('', xct=xct, ui_test=ui_test)
            self.assertEqual(stderr.getvalue().splitlines(), [warning])
            self.assertIn('launching uncached (builder inputs missing)', warning)
            self.assertIn('Fix: frostline setup   (', warning)
            self.assertIn('wait until the cache is ready', warning)
            self.assertEqual('has not loaded accessibility' in warning, ui_test)
        F._bg_write({'state': 'done'})
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertIsNone(F._cache_launch_warning(''))
        self.assertEqual(stderr.getvalue(), '')

    def test_a_failed_build_over_an_admitted_key_is_no_uncached_warning(self) -> None:
        # the build published its key and then failed: launches use the cache, so none of them is told it runs uncached
        self.write_failure()
        with mock.patch.object(F, '_admitted_shared_cache', return_value='a' * 64), contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertIsNone(F._cache_launch_warning(''))
        self.assertEqual(stderr.getvalue(), '')
