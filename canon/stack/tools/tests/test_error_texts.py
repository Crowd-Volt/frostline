"""tooling lane (TOOLING-GAP-AUDIT section 7): the error messages agents met most now say why and what to run next.
Run: python3 -m unittest canon/stack/tools/tests/test_error_texts.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-err-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

APP = {'display': 'Hello', 'app_name': 'Hello.app'}


def said(answer: tuple[str, dict], device: str | None = None) -> tuple[str, dict]:
    """a sentence of frostline_errors with its fields as the answer holds them"""
    return answer[0], ERR.settled(answer[1], device)


class NoSession(unittest.TestCase):
    def setUp(self) -> None:   # SEC-2703 D-2: the caller's own device and launch unit are no part of these answers
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ('FROSTLINE_LAUNCH_UNIT', 'FROSTLINE_DEVICE'):
            os.environ.pop(name, None)
        self.enterContext(mock.patch.object(F, 'DEVICE', None))   # the core reads FROSTLINE_DEVICE once, at import

    def test_never_started(self):
        msg, x = said(ERR.no_session(None, False))
        self.assertIn('nothing has been started', msg)
        self.assertEqual(x['why'], 'never-started')
        self.assertEqual(x['next'], 'frostline app list')
        for pool, why in (({}, 'starting'), ({'pool': True}, 'standby'), ({'pool': True, 'claimed_at': 5.5}, 'starting')):   # a spare no `up` took is no start of an app
            with self.subTest(pool):
                msg, x = said(ERR.no_session({'state': 'launching', 'standby': pool}, True))
                self.assertEqual((x['why'], msg.startswith('no app is running: ')), (why, why == 'standby'))
        # and one that has ended is no session of the app it was started with
        for state, reason, pool, why in (('ended', 'standby idle expiry', {'pool': True}, 'standby'), ('failed', 'the standby launch ended', {'pool': True}, 'standby'),
                                         ('standby', None, {'pool': True}, 'standby'), ('ended', 'app bound reached', {'pool': True, 'claimed_at': 5.5}, 'minutes')):
            with self.subTest(state=state, reason=reason):
                msg, x = said(ERR.no_session({'state': state, 'reason': reason, 'standby': pool, 'app': {'display': 'Hello'}}, False))
                self.assertEqual((x['why'], 'Hello' in msg), (why, why != 'standby'))

    def test_down(self):
        t = time.mktime(time.strptime('2026-11-17 21:05', '%Y-%m-%d %H:%M')) - time.timezone
        ended = {'id': 's1', 'state': 'ended', 'reason': 'down', 'ended': t, 'app': APP, 'run': '/r/s1'}
        msg, x = said(ERR.no_session(ended, False))
        self.assertEqual(said(ERR.no_session(ended, False, 'd2'), 'd2')[1]['next'], 'frostline --device d2 up Hello')
        self.assertEqual(msg, 'no app is running: Hello was stopped (down) at 21:05 UTC')
        self.assertEqual((x['why'], x['next'], x['last_session']['run']), ('down', 'frostline up Hello', '/r/s1'))

    def test_minutes(self):
        msg, x = said(ERR.no_session({'id': 's1', 'state': 'ended', 'reason': 'app bound reached', 'app_seconds': 600, 'app': APP}, False))
        self.assertIn('its --minutes (10) ran out', msg)
        self.assertEqual(x['why'], 'minutes')
        self.assertEqual((x['next'], x['hint']), ('frostline up Hello --minutes 60', 'a longer session'))

    def test_failed_and_crashed(self):
        msg, x = said(ERR.no_session({'id': 's1', 'state': 'failed', 'reason': 'no first UI', 'app': APP}, False))
        self.assertIn('the launch of Hello failed: no first UI', msg)
        self.assertEqual((x['next'], x['or']), ('frostline autopsy', ['frostline up Hello']))
        msg, x = said(ERR.no_session({'id': 's1', 'state': 'ready', 'app': APP, 'run': '/r/s1'}, False))
        self.assertIn('lost its supervisor', msg)
        self.assertIn('/r/s1', msg)
        self.assertEqual((x['next'], x.get('or'), x['hint']), ('frostline up Hello', None, 'the new start cleans up what is left of this one'))

    def test_a_device_that_is_not_ready_yet_is_waited_for_and_no_up_is_named(self) -> None:
        wait, again = 'frostline --device d2 wait --for ready', 'frostline --device d2 relaunch'
        for record, why, step, words in (
            ({'state': 'relaunching', 'relaunch_abandoned': None}, 'relaunching', wait, 'the device is relaunching'),
            ({'state': 'relaunching', 'relaunch_abandoned': {'t0': 5.0}}, 'relaunch-abandoned', again, 'nothing is finishing it'),
            ({'state': 'launching', 'app': APP}, 'starting', wait, 'the start of Hello is not done yet (state launching)'),
        ):
            with self.subTest(record=record), mock.patch.object(F, 'read_session', lambda r=record: r), \
                    mock.patch.object(F, 'supervisor_alive', lambda s: True), mock.patch.object(F, 'DEVICE', 'd2'):
                with self.assertRaises(F.Fail) as c:
                    F.live_session()
                self.assertEqual((c.exception.kind, c.exception.extra['why'], c.exception.extra['next']), ('no-session', why, step))
                self.assertIn(words, str(c.exception))
                self.assertIs(F.live_session(need_ready=False), record)

    def test_live_session_raises_it(self):
        with mock.patch.object(F, 'read_session', lambda: {'id': 's', 'state': 'ended', 'reason': 'down', 'app': APP}), \
                mock.patch.object(F, 'supervisor_alive', lambda s: False):
            with self.assertRaises(F.Fail) as c:
                F.live_session()
        self.assertEqual(c.exception.kind, 'no-session')
        self.assertEqual(c.exception.extra['state'], 'ended')
        self.assertEqual(c.exception.extra['next'], 'frostline up Hello')

    def test_up_line_uses_the_added_name(self):
        s = {'state': 'ended', 'reason': 'down', 'app': {'display': 'helloswiftui', 'source': '/var/lib/frostline/apps/Hello.app'}}
        self.assertEqual(said(ERR.no_session(s, False))[1]['next'], 'frostline up Hello')

    def test_up_line_quotes_the_name_for_a_shell(self) -> None:
        for display, want in (('Hello App', "frostline up 'Hello App'"), ('$(id)', "frostline up '$(id)'"),
                              ('x; id #', "frostline up 'x; id #'")):
            s = {'state': 'ended', 'reason': 'down', 'app': {'display': display}}
            self.assertEqual(said(ERR.no_session(s, False))[1]['next'], want)

    def test_up_line_names_the_ios_of_the_phone(self) -> None:
        """a phone on another iOS than the default one: its app's `up` without the word would start the default one"""
        s = {'state': 'ended', 'reason': 'app bound reached', 'app': APP, 'app_seconds': 3600}
        for variant, flag in (('device+runtime.ios-27.2-24B8117-arm64', ' --runtime 27.2'), ('runtime.x;y', " --runtime 'x;y'"), ('device', ''), (None, ''), (7, '')):
            with self.subTest(variant=variant):
                self.assertEqual(said(ERR.no_session(dict(s, variant=variant), False, 'd1'), 'd1')[1]['next'],
                                 f'frostline --device d1 up Hello{flag} --minutes 120')

    def test_app_gone(self):
        msg, x = said(ERR.app_gone({'app': APP, 'run': '/r/s1'}))
        self.assertIn('Hello is not running: its process exited while the session stayed up (run record /r/s1)', msg)
        self.assertEqual((x['next'], x['or']), ('frostline autopsy', ['frostline logs --native --tail 40', 'frostline relaunch']))

    def test_app_gone_quotes_the_abort(self):
        # density-5: the step that met a dead app says why it died instead of sending the caller to autopsy for it
        words = 'libc++abi: terminating due to uncaught exception of type facebook::jsi::JSError: Value is undefined'
        gone = {'why': 'app-exited', 'app_exit': {'pid': 7, 'exit_signal': 'SIGABRT', 'abort_reason': words}}
        with mock.patch('frostline_runs.app_gone', lambda s, scrub=None: gone):
            msg, x = ERR.app_gone({'app': APP, 'run': '/r/s1'}, scrub=lambda b: b)
        self.assertEqual(msg, f'Hello is not running: its log says it aborted: "{words}" (run record /r/s1)')
        self.assertEqual((x['why'], x['abort_reason']), ('app-exited', words))

    def test_an_aborted_app_is_said_as_go_says_it(self) -> None:
        # SEC-2608 F4: the reason is the app's own claim, quoted; the table is Go's too (domain/observe, open-url's urlAppGone)
        table = json.loads((HERE.parent.parent / 'go/domain/observe/testdata/aborted-texts.json').read_text())
        for r in table['reasons']:   # the record's reason shown safely, then said
            raw = r['record'].get('abort_reason')
            got = (FRU.guest_words(raw) or '') if isinstance(raw, str) else ''
            said = (FRU.aborted_text(got), FRU.aborted_text(got, also=True)) if got else ('', '')
            self.assertEqual((got, *said), (r['reason'], r['says'], r['also']), r)
        sites = set()
        for m in table['messages']:
            sites.add(m['site'])
            exit_ = {'pid': m.get('pid', 7), 'exit_signal': m.get('how', 'SIGABRT'), 'abort_reason': m['reason']}
            ended = {'app': {'display': m.get('app') or 'Hello'}, 'run': m.get('run') or None, 'state': 'ended',
                     'reason': 'app exited', 'app_exit': exit_}
            if m['site'] == 'not-running':
                gone = {'why': 'app-exited', 'app_exit': exit_}
                with mock.patch('frostline_runs.app_gone', lambda s, scrub=None, gone=gone: gone):
                    got = ERR.app_gone({'app': {'display': m['app']} if m['app'] else {}, 'run': m['run'] or None})[0]
            elif m['site'] == 'exited':
                got = FRU.app_gone(ended)['what']
            else:
                got = F.flow_app_end(ended, m['error'])
            self.assertEqual(got, m['want'], m)
        self.assertEqual(sites, {'not-running', 'exited', 'flow'})

    def test_a_watchdog_kill_keeps_the_abort_it_came_with(self):
        # SEC-2571 N2: a watchdog line the app could have written does not drop the abort reason from the step's error
        words = 'Fatal error: the real reason'
        gone = {'why': 'app-exited', 'killed_by': 'render-watchdog', 'what': 'w', 'next': 'n',
                'app_exit': {'pid': 7, 'exit_signal': 'SIGKILL', 'abort_reason': words}}
        with mock.patch('frostline_runs.app_gone', lambda s, scrub=None: gone):
            msg, x = ERR.app_gone({'app': APP, 'run': '/r/s1'}, scrub=lambda b: b)
        self.assertEqual(msg, 'Hello is not running: w (run record /r/s1)')
        self.assertEqual((x['killed_by'], x['abort_reason']), ('render-watchdog', words))


class Others(unittest.TestCase):
    def test_verify_names_the_first_file(self):
        out = ('kit verify: stack/tools/frostline.py: sha256 differs\nkit verify: stack/runner/run.py: missing\n'
               'kit verify: FAILED (812 kit files, 40 hashed; kit abc, runtime iOS 26.5 23F77 generation 3)\n')
        msg, x = said(ERR.verify_failed('kit_verify.py', out))
        self.assertEqual(msg, 'the installed kit does not match its manifest: stack/tools/frostline.py: sha256 differs (and 1 more)')
        self.assertEqual(x['problems'], 2)
        self.assertEqual((x['next'], x['or']), ('frostline doctor', ['frostline update --rollback', 'frostline setup --derive']))
        msg, x = ERR.verify_failed('seal.py', 'Traceback ...')
        self.assertIn('seal.py verify failed', msg)

    def test_permission_is_a_sentence(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'state' / 'session.json'
            f.parent.mkdir()
            f.write_text('{}')
            f.chmod(0o600)
            e = PermissionError(13, 'Permission denied', str(f))
            msg, x = said(ERR.permission(e, 'status', 'frostline', Path(d) / 'state'))
            self.assertIn('cannot access %s: permission denied' % f, msg)
            self.assertIn('mode 0600', msg)
            self.assertNotIn('PermissionError', msg)
            self.assertEqual(x['path'], str(f))
            self.assertNotIn('next', x)
            self.assertIn('through the installed command', x['hint'])
            msg, x = said(ERR.permission(PermissionError(13, 'Permission denied', str(Path(d) / 'nope' / 'x.png')), 'screenshot'))
            self.assertEqual(x['checked'], d)
            self.assertIn('/var/tmp', x['hint'])
            msg, x = ERR.permission(PermissionError(13, 'Permission denied'), 'status')
            self.assertIn('permission denied', msg)

    def test_main_never_prints_a_raw_permission_error(self):
        code = ('import sys; sys.argv = ["frostline", "status"]; sys.path.insert(0, %r)\n'
                'import frostline_core as F\n'
                'def boom(a, host):\n    raise PermissionError(13, "Permission denied", "/var/lib/frostline/frostline-agent/session.json")\n'
                'from dataclasses import replace\nfrom frostline_commands import registry\nregistry.COMMANDS = tuple(replace(command, handler=boom) if command.name == "status" else command for command in registry.COMMANDS)\nF.main()' % str(HERE))
        p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, FROSTLINE_OUTPUT='json'), timeout=30)
        o = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((o['error'], o['cmd'], p.returncode), ('permission', 'status', 2))
        self.assertNotIn('PermissionError(', o['message'])
        self.assertIn('/var/lib/frostline/frostline-agent/session.json', o['message'])
        self.assertTrue(o['hint'])

    def test_home_not_ready(self):
        now = time.time()
        msg, x = said(ERR.home_not_ready(240, {'launch-start': now - 200, 'app-spawn': now - 30}, {'state': 'building'}, 'launching'))
        self.assertIn('home not ready within 240 s; the session keeps booting', msg)
        self.assertIn('the app process was spawned (app-spawn, 30 s ago)', msg)
        self.assertIn('shared cache: building', msg)
        self.assertEqual((x['next'], x['or']), ('frostline wait --for first-ui --timeout 300', ['frostline down', 'frostline autopsy']))
        self.assertEqual(x['next_options'], ['frostline down', 'frostline autopsy'])   # 0.2.0's field, for the scripts that read it
        msg, x = said(ERR.home_not_ready(240, {'first-ui': now - 5}, {'state': 'ready'}))
        self.assertEqual(x['next'], 'frostline wait --still --timeout 60')
        msg, x = ERR.home_not_ready(60, {}, None)
        self.assertIn('nothing was logged yet', msg)

    def test_sudo_update_says_run_as_yourself(self):   # already fixed by lab 4 t86: pinned here so it stays
        src = (HERE / 'frostline_update.py').read_text()
        self.assertIn('without sudo', src)


class WishlistRound5(unittest.TestCase):
    def test_a_failed_helper_is_a_sentence_with_a_next_step(self):   # lab 4: bare CalledProcessError(cp -a ...) on 0700 dirs
        e = subprocess.CalledProcessError(1, ['/usr/bin/cp', '-a', '/home/me/Build/Products', '/var/lib/frostline/tmp/x'],
                                          stderr=b"cp: cannot open '/home/me/Build/Products/Flutter.framework': Permission denied\n")
        msg, extra = said(ERR.helper_failed(e, 'test'))
        self.assertIn('helper `cp -a /home/me/Build/Products', msg)
        self.assertIn('Permission denied', msg)
        self.assertNotIn('CalledProcessError', msg)
        self.assertEqual((extra['next'], extra['hint']),
                         ('chmod -R a+rX /home/me/Build/Products', 'the service user must be able to read it; then run it again'))
        msg, extra = said(ERR.helper_failed(subprocess.CalledProcessError(32, ['sudo', '-n', 'python3', '-B', 'frostline_mount.py', 'view-mount'],
                                                                          output='mount: /x: already mounted\n'), 'up'))
        self.assertEqual(extra['next'], 'frostline device list')   # which device holds the mount is not known: none is ended on a guess
        self.assertEqual(extra['helper_exit'], 32)
        msg, extra = said(ERR.helper_failed(subprocess.CalledProcessError(2, 'zstd -d x'), 'add'))
        self.assertIn('helper `zstd -d x` ended with status 2', msg)
        self.assertIn('frostline doctor', extra['next'])

    def test_main_uses_it(self):
        src = (HERE / 'frostline_core.py').read_text()
        self.assertIn('except subprocess.CalledProcessError as e:', src[src.index('def main('):])

    def test_a_blocked_test_launch_is_seen_at_once(self):   # lab 3: `frostline test` ran 10 min after status=blocked
        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            self.assertIsNone(F._test_launch_blocked({'id': 't1', 'state': 'launching'}, 't1', None))
            self.assertIn('view mount', F._test_launch_blocked({'id': 't1', 'state': 'failed', 'reason': 'view mount failed'}, 't1', None))
            self.assertIsNone(F._test_launch_blocked({'id': 'other', 'state': 'failed', 'reason': 'x'}, 't1', None))   # the previous session
            self.assertIsNone(F._test_launch_blocked({'id': 't1'}, 't1', run))   # a run without a result yet
            (run / 'result.json').write_text(json.dumps({'status': 'blocked', 'error': 'view mount: CalledProcessError'}))
            got = F._test_launch_blocked({'id': 't1', 'state': 'ready'}, 't1', run)
            self.assertIn('view mount: CalledProcessError', got)
            self.assertIn('status blocked', got)
            (run / 'result.json').write_text(json.dumps({'status': 'ok'}))
            self.assertIsNone(F._test_launch_blocked({'id': 't1', 'state': 'ready'}, 't1', run))

    def test_test_launch_detects_a_bootstrap_exit_after_the_run_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / 'result.json').write_text(json.dumps({'launch': {'exit': 13}}))
            result = F._test_launch_blocked({'id': 't1', 'state': 'launching'}, 't1', run)
            self.assertIn('device launch exited with status 13', result)
            self.assertIn(str(run / 'result.json'), result)
            self.assertIsNone(F._test_launch_blocked({'id': 'previous', 'state': 'launching'}, 't1', run))

    def test_current_controller_is_checked_even_with_a_partial_run_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            unit = 'ios-linux-app-h85-I-20261210T120000Z-00a1b2'
            ctl = root / 'controller-runs' / 'app-h85-I-20261210T120000Z-00a1b2'   # its unit's (SEC-2632 F1); root is the state
            ctl.mkdir(parents=True, mode=0o700)
            ctl.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
            app_run = root / 'app'
            app_run.mkdir()
            (ctl / 'completion.json').write_text(json.dumps({'app_run': str(app_run), 'actual_native_exit': 2}))
            expected = 'xct-run.py: error: --late-ui-observer requires --seconds 600'
            (ctl / 'app.stderr').write_text('usage: xct-run.py…\n' + expected + '\ncontroller cleanup\n')
            s = {'id': 't1', 'state': 'launching', 'run': str(root), 'unit': unit}
            with mock.patch.object(F, 'R', root), mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(root)}):
                result = F._test_launch_blocked(s, 't1', app_run)
                self.assertIn('runner exited with status 2', result)
                self.assertIn(expected, result)
                self.assertNotIn('controller cleanup', result)
                (ctl / 'app.stderr').unlink()
                self.assertIn('completion.json', F.launch_controller_done(s))

    def test_test_watch_detects_a_late_controller_exit_before_the_runner_starts(self):
        import frostline_test as FT

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(FT.time, 'sleep'), mock.patch.object(FT, 'logs', return_value=''):
            failed = mock.Mock(side_effect=[False, True])
            result = FT.watch(directory, lambda: True, time.time() + 60, launch_failed=failed)
        self.assertEqual(result, 'launch-failed')
        self.assertEqual(failed.call_count, 2)

    def test_test_watch_does_not_reclassify_an_existing_test_result(self):
        import frostline_test as FT

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(FT, 'logs', return_value="Test Case '-[Demo testWorks]' started.\n"):
            failed = mock.Mock(return_value=True)
            result = FT.watch(directory, lambda: False, time.time() + 60, launch_failed=failed)
        self.assertEqual(result, 'exit')
        failed.assert_not_called()

    def test_a_used_test_name_says_how_to_go_on(self):   # lab 4: "usage: test directory exists" with next `frostline test --help`
        src = (HERE / 'frostline_core.py').read_text()
        self.assertNotIn("'test directory exists: %s'", src)
        a = F.parser().parse_args(['test', 'xctest', '/x', '--name', 'n1', '--replace'])
        self.assertTrue(a.replace)


if __name__ == '__main__':
    unittest.main()
