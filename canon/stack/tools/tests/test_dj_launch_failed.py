"""DJ trace audit 2026-11-18, section 4 rows 5, 6, 8, 9. The founder's agent ran
    up {app: DJ, minutes: 180, variant: indiummetal, metro: true, clear_state: true, timezone: America/New_York, name: dj-cards}
and got ok:false, state:"ready", error:"launch-failed", message
    app exited before first UI: runner: RuntimeError('actual private DNS-SD socket startup failed: the daemon did not
    report why; see /var/lib/frostline/arm-dnssd/runs/.../stderr.log')
then `cat` of that path: Permission denied; `doctor {}`: ok:true, outcome "alive at end of logs", findings 0;
`logs {source: service, service: list}`: services [], "this run kept no service logs". 5.25 minutes and 12 raw ssh calls
later it found that minutes 60 works. Each test here fails on that code."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import frostline_errors as ERR   # noqa: E402
import frostline_runs as FRU   # noqa: E402
import session_store_fake as SSF   # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

SSF.install()   # the run copy of a session record is the core's: a fake of its _session verb answers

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

    def test_a_kept_session_is_named_with_the_line_that_ends_it_and_no_other(self) -> None:
        from frostline_commands import up_effects
        named, solo = cast(Any, SimpleNamespace(DEVICE='ada')), cast(Any, SimpleNamespace(DEVICE=None))
        self.assertEqual((up_effects._on(named), up_effects._down_line(named)), (' on device ada', 'frostline --device ada down'))
        self.assertEqual((up_effects._on(solo), up_effects._down_line(solo)), ('', 'frostline down'))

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


if __name__ == '__main__':
    unittest.main()
