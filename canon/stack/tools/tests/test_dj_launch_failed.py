"""DJ trace audit 2026-11-18, section 4 rows 5, 6, 8, 9. The founder's agent ran
    up {app: DJ, minutes: 180, variant: indiummetal, metro: true, clear_state: true, timezone: America/New_York, name: dj-cards}
and got ok:false, state:"ready", error:"launch-failed", message
    app exited before first UI: runner: RuntimeError('actual private DNS-SD socket startup failed: the daemon did not
    report why; see /var/lib/frostline/arm-dnssd/runs/.../stderr.log')
then `cat` of that path: Permission denied; `doctor {}`: ok:true, outcome "alive at end of logs", findings 0;
`logs {source: service, service: list}`: services [], "this run kept no service logs". 5.25 minutes and 12 raw ssh calls
later it found that minutes 60 works. Each test here fails on that code."""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import frostline_errors as ERR   # noqa: E402
import frostline_runs as FRU   # noqa: E402
import session_store_fake as SSF   # noqa: E402

SSF.install()   # the run copy of a session record is the core's: a fake of its _session verb answers

spec = importlib.util.spec_from_file_location('fl_doctor_djlf', HERE / 'frostline_doctor.py')
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)

DENIED = '/var/lib/frostline/arm-dnssd/runs/20261118T162837Z-4f1c/stderr.log'
TRACE = ("app exited before first UI: runner: RuntimeError('actual private DNS-SD socket startup failed: the daemon did not "
         "report why; see %s')" % DENIED)
DAEMON_LINE = "serve.py: error: argument --seconds: invalid choice: 10820 (choose from 1, 2, 3)"


def session(run, minutes, ok, app_run=None):
    s = {'id': 'x', 'state': 'ready', 'run': str(run), 'variant': 'indiummetal', 'app_seconds': minutes * 60, 'recipe_sha256': 'k1',
         'timezone': 'America/New_York', 'app': {'bundle_id': 'com.example.sampleapp', 'metro': False, 'metro_url': None}}
    if ok:
        s.update(ui=True, ready_at=1.0)
    else:
        s.update(ui=False, app_exited_before_ui=1.0, runner_error=TRACE.split('runner: ', 1)[1], reason_ui=TRACE, app_run=app_run)
    return s


class UpResult(unittest.TestCase):
    def test_a_failed_up_never_reports_state_ready(self):
        s = session('/r', 180, False)
        self.assertEqual(s['state'], 'ready')   # what the session file holds, and what the trace's result repeated
        self.assertEqual(ERR.launch_failed_state(s), 'app-exited')
        self.assertEqual(ERR.launch_failed_state({'state': 'ready', 'ui': False}), 'no-ui')
        src = (HERE / 'frostline_commands/up_effects.py').read_text()
        at = src.index("state=host.ERR.launch_failed_state(s)")
        self.assertIn("the session is kept", src[at:at + 900])   # the failing branch sets it before it raises

    def test_the_message_does_not_send_a_member_to_the_daemon_log_they_cannot_open(self):
        def stat_fn(p):
            raise PermissionError(13, 'Permission denied', p)   # the trace's `cat`: Permission denied
        out, hidden = ERR.caller_readable(TRACE, stat_fn=stat_fn, root=False)
        self.assertNotIn('/var/lib/frostline', out)
        self.assertNotIn('see ', out)
        self.assertIn('DNS-SD socket startup failed', out)
        self.assertEqual(hidden, [DENIED])

    def test_a_readable_path_and_an_output_path_that_does_not_exist_yet_stay(self):
        with tempfile.TemporaryDirectory() as d:
            real = os.path.realpath(d)
            if not real.startswith(('/var/', '/home/', '/run/', '/opt/')):
                real = None
            if real:
                p = Path(real) / 'dns-sd.stderr'
                p.write_text('x')
                msg = 'its own last line: %s: usage; write to %s/new.png' % (p, real)
                self.assertEqual(ERR.caller_readable(msg, root=False), (msg, []))
        msg = 'see /var/lib/frostline-nope-%d/x.log' % os.getpid()   # a pointer to nothing is not a next step either
        self.assertEqual(ERR.caller_readable(msg, root=False)[1], ['/var/lib/frostline-nope-%d/x.log' % os.getpid()])
        self.assertEqual(ERR.caller_readable(TRACE, root=True), (TRACE, []))


    def test_a_path_the_caller_typed_is_never_hidden_from_them(self) -> None:
        """4.38.8 smoke: `take /home/m/take-ok` and `--step "screenshot /home/m/x.png"` were answered "cannot write into a log only
        the administrator can read": the service user cannot stat a member's home, so their own path was swapped out. A path in the
        caller's own command line is theirs to read about; a daemon's log still is not."""
        def stat_fn(p: str) -> os.stat_result:
            raise PermissionError(13, 'Permission denied', p)
        argv = ['take', '/home/t4388l/take-ok', '--step', 'screenshot /home/t4388l/x.png', '--frame-step=60']
        typed = ERR.typed_paths(argv)
        self.assertEqual(sorted(typed), ['/home/t4388l/take-ok', '/home/t4388l/x.png'])
        for msg in ('cannot write into /home/t4388l/take-ok',
                    '--step screenshot /home/t4388l/x.png: a step takes no file path (the service user\'s front would write it)'):
            self.assertEqual(ERR.caller_readable(msg, stat_fn=stat_fn, root=False, typed=typed), (msg, []))
            self.assertIn('a log only the administrator can read', ERR.caller_readable(msg, stat_fn=stat_fn, root=False)[0])
        both = 'cannot write into /home/t4388l/take-ok; see ' + DENIED
        out, hidden = ERR.caller_readable(both, stat_fn=stat_fn, root=False, typed=typed)
        self.assertEqual((out, hidden), ('cannot write into /home/t4388l/take-ok', [DENIED]))
        for odd in ('take "unbalanced', '', '--step', 'x' * 5000):   # an argument that does not parse as words is still read
            ERR.typed_paths(['take', odd])


class KeptLogs(unittest.TestCase):
    def test_the_failed_helpers_log_is_listed_kept_and_readable_as_a_service(self):
        with tempfile.TemporaryDirectory() as d:
            run, app_run = Path(d) / 'runs' / 'dj-cards', Path(d) / 'app-run'
            run.mkdir(parents=True)
            app_run.mkdir()
            (app_run / 'dns-sd.stderr').write_text('usage: serve.py\n' + DAEMON_LINE + '\n')
            (app_run / 'stderr.log').write_text('the app\n')
            (app_run / 'empty.stderr').write_text('')
            s = session(run, 180, False, str(app_run))
            s['state'] = 'ended'
            self.assertEqual(sorted(FRU.services(run, None, str(app_run))), ['dns-sd'])   # the trace: services []
            self.assertEqual(FRU.keep_helper_logs(str(app_run), run / 'frames-logs'), ['dns-sd'])
            kept = run / 'frames-logs' / 'dns-sd.stderr'
            self.assertEqual(kept.stat().st_mode & 0o777, 0o600)
            for p in app_run.iterdir():
                p.unlink()   # the app run is collected; the run record still answers
            self.assertEqual(sorted(FRU.services(run, None, None)), ['dns-sd'])


class Doctor(unittest.TestCase):
    def make(self, d, good_minutes=60):
        runs = Path(d) / 'runs'
        bad, good = runs / 'dj-cards-4', runs / 'dj-cards-5'
        for p, s in ((bad, session(bad, 180, False)), (good, session(good, good_minutes, True))):
            (p / 'run').mkdir(parents=True)
            SSF.put_run(p, s)   # the core keeps each run's copy of its session record in its store: the good run is the newer
        (bad / 'frames-logs').mkdir()
        (bad / 'frames-logs' / 'dns-sd.stderr').write_text(DAEMON_LINE + '\n')
        return bad, good

    def test_doctor_after_the_failed_launch_says_so_with_a_finding(self):
        with tempfile.TemporaryDirectory() as d:
            bad, _ = self.make(d)
            r = D.analyze(str(bad))
            self.assertNotEqual(r['outcome'], 'alive at end of logs')   # the trace
            self.assertTrue(r['outcome'].startswith('launch failed: app exited before first UI'))
            self.assertGreater(len(r['findings']), 0)   # the trace: findings 0
            f = r['findings'][0]
            self.assertEqual((f['key'], f['severity']), ('launch:failed', 'fatal'))
            self.assertIn('logs --run dj-cards-4 --service dns-sd', f['next_step'])

    def test_doctor_does_not_repeat_the_path_of_the_log_a_member_cannot_open(self):
        # MEASURED on the test VM 2026-11-18 (kit 4.37.7 + this branch): outcome and top still read "see /var/lib/frostline/arm-dnssd/..."
        with tempfile.TemporaryDirectory() as d:
            bad, _ = self.make(d)
            real = ERR.caller_readable
            with mock.patch.object(ERR, 'caller_readable', lambda t, **k: real(t, stat_fn=self.denied, root=False)):
                r = D.analyze(str(bad))
            self.assertNotIn('/var/lib/frostline/arm-dnssd', json.dumps(r['outcome']) + json.dumps(r['findings'][0]['title']) + json.dumps(r['findings'][0]['examples']))
            self.assertEqual(r['findings'][0]['details']['admin_only'], [DENIED])
            self.assertIn('DNS-SD socket startup failed', r['outcome'])

    @staticmethod
    def denied(p):
        raise PermissionError(13, 'Permission denied', p)

    def test_doctor_compares_with_the_last_launch_that_worked_180_failed_60_ok(self):
        with tempfile.TemporaryDirectory() as d:
            bad, _ = self.make(d)
            c = D.analyze(str(bad))['findings'][0]['details']['compared']
            self.assertEqual(c['good_run'], 'dj-cards-5')
            self.assertEqual(c['differs'], {'minutes': [180, 60]})   # dj-cards-4 and dj-cards-5 differed only in minutes
            self.assertIn('minutes 180 (ok at 60)', c['sentence'])
            self.assertIn('--minutes 60', c['try'])

    def test_same_settings_is_said_and_another_kits_launch_is_not_compared(self):
        with tempfile.TemporaryDirectory() as d:
            bad, good = self.make(d, good_minutes=180)
            self.assertIn('not a setting', D.analyze(str(bad))['findings'][0]['details']['compared']['sentence'])
            SSF.put_run(good, dict(SSF.STORE.runs[good.name], recipe_sha256='k2'))
            self.assertNotIn('compared', D.analyze(str(bad))['findings'][0]['details'])

    def test_the_one_line_answer_carries_the_failure_and_a_good_run_is_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            bad, good = self.make(d)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                D.main([str(bad), '-o', str(Path(d) / 'out')])
            row = json.loads(buf.getvalue().strip().splitlines()[-1])['runs'][0]
            self.assertTrue(row['launch_failed'])
            self.assertGreaterEqual(row['findings'], 1)
            self.assertIn('--minutes 60', row['next'])
            self.assertTrue(row['top'][0].startswith('the launch failed'))
            self.assertEqual(D.analyze(str(good))['outcome'], 'alive at end of logs')



class Bisect(unittest.TestCase):
    """item T6: what the agent did by hand (HelloFrostline at 5 minutes ok, the Release app ok, 180 fails, 60 works)"""
    FAILED = {'app': '/apps/DJ.app', 'minutes': 180, 'tokens': ['indiummetal', 'tz.America.New_York'], 'metro_url': None}

    def run_with(self, rule, failed=None, **kw):
        calls = []

        def launch(p):
            calls.append(p)
            ok = rule(p)
            return ok, None if ok else "actual private DNS-SD socket startup failed"
        return ERR.bisect_launch(failed or self.FAILED, launch, **kw), calls

    def test_the_trace_sessions_over_60_minutes_fail_and_doctor_finds_it_is_the_minutes(self):
        r, calls = self.run_with(lambda p: p['minutes'] <= 60)
        self.assertEqual(r['verdict'], 'option')
        self.assertEqual(r['culprits'], ['minutes 180'])
        self.assertLessEqual(r['ok_up_to'], 60)
        self.assertGreater(r['fails_from'], 60)
        self.assertIn('session length', r['sentence'])
        self.assertIn('--minutes %d' % r['ok_up_to'], r['next'])
        self.assertEqual(calls[0]['app'], 'settings')                        # the plain-app control first
        self.assertEqual((calls[1]['minutes'], calls[1]['tokens']), (23, []))   # then this app with defaults
        self.assertLessEqual(len(calls), 8)
        self.assertTrue(all(len(c['tokens']) <= 1 for c in calls))          # one option at a time

    def test_host_app_token_and_not_reproduced(self):
        self.assertEqual(self.run_with(lambda p: False)[0]['verdict'], 'host')
        self.assertEqual(self.run_with(lambda p: p['app'] == 'settings')[0]['verdict'], 'app')
        r, _ = self.run_with(lambda p: 'indiummetal' not in p['tokens'])
        self.assertEqual((r['verdict'], r['culprits']), ('option', ['variant token indiummetal']))
        r, calls = self.run_with(lambda p: True)
        self.assertEqual(r['verdict'], 'not-reproduced')
        self.assertEqual(calls[-1]['tokens'], ['indiummetal', 'tz.America.New_York'])   # the last try is the failed launch itself
        r, _ = self.run_with(lambda p: not (p['minutes'] == 180 and len(p['tokens']) == 2))
        self.assertEqual(r['verdict'], 'combination')

    def test_it_stops_at_the_launch_budget_and_says_what_it_tried(self):
        r, calls = self.run_with(lambda p: True, max_launches=3)
        self.assertEqual((r['verdict'], len(calls)), ('budget', 3))
        self.assertIn('stopped after 3 launches', r['sentence'])



if __name__ == '__main__':
    unittest.main()
