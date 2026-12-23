"""tooling round 8: five things an agent could not see through (founder session and labs, 2026-11-18).
(a) `up` quotes the loader's own line when the app dies before its first screen; (b) `add` refuses a Mach-O longer than its
code signature says; (c) `gc` scans every launch-record folder, says what each holds and takes the oldest with --free-to;
(d) a launch that failed in a helper daemon names the daemon's own stderr line; (e) the session limit is said in help and
first-hour, and refused at `up`, for as long as the kit's DNS daemon has it.
Run: cd canon/stack/tools/tests; python3 -m unittest test_see_through_r8"""
import argparse
import inspect
import json
import os
import re
import struct
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-r8-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_cliux as CU  # noqa: E402
import frostline_core as F  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_gc as GC  # noqa: E402
import frostline_human as H  # noqa: E402
from _names import STATE_RUN_DIR
from _scratch import run_folder_tmp  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

BITWARDEN = (
    "objc[77]: Class X is implemented in both a and b\n"
    "dyld[4242]: Library not loaded: @rpath/BitwardenShared.framework/BitwardenShared\n"
    "  Referenced from: <5B0D> /p/Bitwarden.app/Bitwarden\n"
    "  Reason: tried: '/p/Bitwarden.app/Frameworks/BitwardenShared.framework/BitwardenShared' (code signature invalid in "
    "<6E1C> '/p/Bitwarden.app/Frameworks/BitwardenShared.framework/BitwardenShared' (errno=85) codeBlobOffset=0x03B04260, "
    "codeBlobSize=0x00076120), " + ', '.join("'/usr/lib/swift/x%d' (no such file)" % i for i in range(40)) + "\n"
    "later line\n")
ARGPARSE = ('usage: serve.py [-h] --build-record BUILD_RECORD --seconds {1,2,3}\n'
            'serve.py: error: argument --seconds: invalid choice: 7220 (choose from ' + ', '.join(str(i) for i in range(1, 3621)) + ', 86420)\n')


def run_gc(args: argparse.Namespace) -> dict[str, Any]:
    """`frostline gc` as the CLI dispatches it (specs.py: LazyHandler("host_reads", "gc"))"""
    from frostline_commands import host_reads

    return host_reads.gc(args, F.CommandHost(vars(F), entry_file=F.CLI_FILE))


class LoaderLine(unittest.TestCase):
    def test_dyld_complaint_is_quoted_with_its_reason_and_what_to_do(self):
        line, nxt = ERR.loader_line(BITWARDEN)
        self.assertTrue(line.startswith('dyld: Library not loaded: @rpath/BitwardenShared.framework/BitwardenShared'), line)
        self.assertIn('code signature invalid', line)
        self.assertLessEqual(len(line), 540)
        self.assertNotIn('later line', line)
        self.assertIn('export the build again', nxt)

    def test_a_missing_library_and_a_log_without_dyld(self):
        line, nxt = ERR.loader_line("dyld[9]: Library not loaded: @rpath/A.framework/A\n  Reason: tried: '/x/A' (no such file)\nfoo\n")
        self.assertEqual(line, "dyld: Library not loaded: @rpath/A.framework/A Reason: tried: '/x/A' (no such file)")
        self.assertIn('complete .app', nxt)
        self.assertEqual(ERR.loader_line('2026-11-18 app[1:2] hello\n'), (None, None))
        self.assertEqual(ERR.loader_line(''), (None, None))

    def test_the_session_reads_it_from_the_apps_own_log(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'stderr.log').write_text(BITWARDEN)
            line, nxt = F.early_exit_loader_line({'app_run': d})
            self.assertIn('code signature invalid', line)
            self.assertEqual(F.early_exit_loader_line({'app_run': os.path.join(d, 'none')}), (None, None))


class KitRow(unittest.TestCase):
    """A check that one of the kit's own rows refuses (an iOS build whose frameworks lie only in Apple's library cache) reaches the person who typed `up`."""

    def test_the_first_refusal_is_told_with_what_to_do(self) -> None:
        line, nxt = ERR.kit_row_line('x\n[1] ' + ERR.KIT_ROW + 'iOS build T1, /a: -[A one] lies at 0x244, its row says 0x240\n' + ERR.KIT_ROW + 'later\n')
        self.assertEqual(line, 'this kit has a wrong entry for this iOS, so it stopped before it drew anything: '
                               'iOS build T1, /a: -[A one] lies at 0x244, its row says 0x240')
        self.assertIn('without --runtime', str(nxt))
        self.assertEqual((ERR.kit_row_line(BITWARDEN), ERR.kit_row_line(None)), ((None, None), (None, None)))

    def test_up_says_it_in_its_own_words_and_the_loader_as_before(self) -> None:
        up = {'ui_timeout': 300, 'loader_line': 'L', 'loader_next': 'N'}
        self.assertEqual([ERR.no_first_ui(up, 'L'), ERR.no_first_ui(up, None)], ['no first UI: L', 'no first UI within 300 s'])
        self.assertEqual(ERR.loader_says(up), {'why': 'kit', 'next': 'N'})
        up['app_exited_before_ui'] = 1
        self.assertEqual([ERR.no_first_ui(up, 'L'), ERR.no_first_ui(up, None)], ['app exited before first UI: L', 'app exited before first UI'])
        self.assertEqual(ERR.no_first_ui(up | {'runner_error': 'R'}, 'L'), 'app exited before first UI: runner: R: L')
        self.assertEqual(ERR.loader_says(up), {'why': 'loader', 'loader': 'L', 'next': 'N; then frostline down'})

    def test_the_display_host_the_monitor_and_up_know_one_line(self) -> None:
        root = Path(__file__).resolve().parents[4]
        header = (root / 'runtime/arm-genuine-ca/cached_images.h').read_text()
        self.assertEqual(header.count('fprintf(stderr, "' + ERR.KIT_ROW), 3)
        self.assertEqual(header.count('fprintf('), 3)
        self.assertIn(f"    b'{ERR.KIT_ROW}': 'kit-row',", (root / 'canon/stack/tools/monitor.py').read_text())
        wait = inspect.getsource(F.cmd_supervise).split("if 'marker:kit-row' in ev:")
        self.assertEqual((len(wait), wait[-1].split('\n')[1].strip()), (2, 'break'))   # `up` waits no longer for a picture
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'timeline.jsonl').write_text('{"event": "marker", "marker": "kit-row", "wall": 5.0}\n')
            self.assertIn('marker:kit-row', F.timeline(Path(d)))
            Path(d, 'stderr.log').write_text(BITWARDEN + ERR.KIT_ROW + 'iOS build T1\n')
            self.assertIn('iOS build T1', F.early_exit_loader_line({'app_run': d}, ERR.kit_row_line)[0])

    def test_the_kits_line_goes_from_the_log_to_the_answer_of_up(self) -> None:
        self.assertIn('ui=False, ready_at=time.time(), boot=boot, **no_picture_why(s),', inspect.getsource(F.cmd_supervise))
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'stderr.log').write_text(BITWARDEN + ERR.KIT_ROW + 'iOS build T1\n')
            Path(d, 'result.json').write_text('{}')
            for gone, why, words in ((None, 'kit', 'iOS build T1'), (1, 'loader', 'code signature invalid')):
                s = {'id': 's1', 'state': 'ready', 'ui': False, 'ui_timeout': 300, 'app_run': d, 'app_exited_before_ui': gone}
                s.update(F.no_picture_why(s))
                self.assertIn(words, str(s['reason_ui']))
                host = mock.Mock(Fail=F.Fail, ERR=ERR, DEVICE='d1', HUMAN=False, RUNS=Path(d))
                host.read_session.return_value, host.own_app_run.return_value = s, d
                carry: dict[str, Any] = dict(session='s1', run=d, budget=300, app_seconds=600, lifetime={}, free_gb=10, cache_warning=None, recipe_app=None, given={},
                             replayed={}, t_start=100)
                with self.assertRaises(F.Fail) as said:
                    up_effects.finish_launch(argparse.Namespace(no_wait=False), host, carry, running=True, transient={})
                self.assertEqual((said.exception.extra['why'], words in said.exception.message), (why, True))
                self.assertTrue(said.exception.extra['next'].startswith(s['loader_next']))
            Path(d, 'stderr.log').write_text('')
            self.assertEqual(F.no_picture_why({'app_run': d, 'ui_timeout': 300}), {'reason_ui': 'no first UI within 300 s'})


class HelperLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_daemons_own_error_line_with_its_file(self):
        (self.d / 'dns-sd.stderr').write_text(ARGPARSE)
        (self.d / 'stderr.log').write_text('error: the app said this\n')
        (self.d / 'map-host.stderr').write_text('')
        got = ERR.helper_stderr_line(str(self.d), 'actual private DNS-SD socket startup failed: the daemon did not report why')
        self.assertTrue(got.startswith(str(self.d / 'dns-sd.stderr') + ': serve.py: error: argument --seconds: invalid choice: 7220'), got)
        self.assertLess(len(got), len(str(self.d)) + 360)

    def test_nothing_to_quote(self):
        self.assertIsNone(ERR.helper_stderr_line(str(self.d), 'x'))
        self.assertIsNone(ERR.helper_stderr_line(str(self.d / 'none'), 'x'))
        (self.d / 'other.stderr').write_text('listening on 5353\n')   # not named by the error, nothing that reads as one
        self.assertIsNone(ERR.helper_stderr_line(str(self.d), 'DNS-SD socket startup failed'))
        (self.d / 'dns-sd.stderr').write_text('bound, then gone\n')   # named by the error: its last line, whatever it says
        self.assertIn('bound, then gone', ERR.helper_stderr_line(str(self.d), 'DNS-SD socket startup failed'))

    def test_up_carries_it_in_the_runner_error(self):
        # the session's own controller: self.d is the state root, the unit the session's
        s = {'unit': 'ios-linux-app-h85-I-20261118T000000Z-00aaaa'}
        ctl, app_run = self.d / 'controller-runs' / 'app-h85-I-20261118T000000Z-00aaaa', self.d / 'r' / '20261118T000000Z-aaaa'
        for p in (ctl, app_run):
            p.mkdir(parents=True)
        ctl.chmod(0o700)
        ctl.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
        self.enterContext(mock.patch.object(F, 'R', self.d))
        self.enterContext(mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(self.d)}))   # the controllers' state root
        (ctl / 'app.stderr').write_text('Traceback ...\n')
        (ctl / 'completion.json').write_text(json.dumps({'app_run': str(app_run)}))
        (app_run / 'result.json').write_text(json.dumps({'error': 'RuntimeError(actual private DNS-SD socket startup failed: the daemon '
                                                                  'did not report why; see /x/stderr.log)'}))
        self.assertNotIn('its own last line', F.launch_controller_done(s))
        (app_run / 'dns-sd.stderr').write_text(ARGPARSE)
        got = F.launch_controller_done(s)
        self.assertIn('its own last line: %s: serve.py: error: argument --seconds: invalid choice: 7220' % (app_run / 'dns-sd.stderr'), got)


def macho(extra=0, signed=True, body=4096):
    """a thin arm64 Mach-O with one load command: LC_CODE_SIGNATURE covering the last 64 bytes (or LC_UUID when unsigned)"""
    cmd = struct.pack('<IIII', 0x1d, 16, body - 64, 64) if signed else struct.pack('<II', 0x1b, 24) + b'\0' * 16
    head = struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 2, 1, len(cmd), 0, 0) + cmd
    return head + b'\0' * (body - len(head)) + b'\x41' * extra


class Signature(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, data):
        p = self.d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)






    def test_install_lock_rejects_symlinks_in_private_registry(self) -> None:
        cfg = SimpleNamespace(state=self.d / 'state')
        installed = self.d / 'apps'
        installed.mkdir()
        path = installed / '.app-install.lock'
        target = self.d / 'target'
        target.touch()
        path.symlink_to(target)
        with mock.patch.object(H, 'apps_dir', return_value=installed), self.assertRaises(OSError):
            with H.app_install_lock(cfg):
                self.fail('symlink was used as a lock')



class GcBox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runs = self.root / 'runs'
        self.runs.mkdir()
        self.now = time.time()
        # sizes as lengths: what a file system reports as blocks right after a write differs (compression, delayed allocation)
        by_len = mock.patch.object(GC, 'tree_bytes', lambda path, cap=0: (sum(f.stat().st_size for f in Path(path).rglob('*') if f.is_file()), True))
        by_len.start()
        self.addCleanup(by_len.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def mk(self, d, age_h, size=8192, pin=False):
        d.mkdir(parents=True)
        (d / 'stderr.log').write_bytes(b'x' * size)
        if pin:
            (d / 'KEEP').write_text('')
        t = self.now - age_h * 3600
        for x in list(d.iterdir()) + [d]:
            os.utime(x, (t, t))

    def test_launch_records_are_scanned_under_state_launch_r(self):
        a = self.root / STATE_RUN_DIR / 'r'
        self.mk(a / '20261101T000000Z-aaaa', 300)
        self.assertEqual(GC.launch_roots(self.root), [a])
        pl = GC.plan(self.runs, GC.launch_roots(self.root), [], GC.pins(self.root, {}), 72, 0, self.now)
        self.assertEqual([x['name'] for x in pl['remove']], ['20261101T000000Z-aaaa'])
        done, refused = GC.remove(pl['remove'], self.runs, GC.launch_roots(self.root), GC.pins(self.root, {}), [])
        self.assertEqual((len(done), refused), (1, []))

    def test_records_says_what_each_folder_holds_even_when_nothing_is_old_enough(self):
        lr = self.root / STATE_RUN_DIR / 'r'
        for i in range(6):
            self.mk(lr / ('2026111%dT000000Z-aaaa' % i), 10 + i, size=1 << 20)
        self.mk(self.runs / 'agent-a', 5)
        pl = GC.plan(self.runs, [lr], [], GC.pins(self.root, {}), 72, 2, self.now)
        self.assertEqual(pl['remove'], [])
        rec = {r['kind']: r for r in pl['roots']}
        self.assertEqual((rec['launch']['records'], rec['launch']['candidates'], rec['launch']['path']), (6, 0, str(lr)))
        self.assertEqual(rec['launch']['bytes'], 4 << 20)   # the four beyond --keep 2, 1 MB each: measured though kept
        self.assertTrue(rec['launch']['bytes_complete'])
        slow = iter(range(0, 10000, 100))   # a box where measuring is slow: the answer says it is partial
        pl = GC.plan(self.runs, [lr], [], GC.pins(self.root, {}), 72, 2, self.now, budget_s=50, clock=lambda: next(slow))
        self.assertFalse({r['kind']: r for r in pl['roots']}['launch']['bytes_complete'])

    def test_free_to_takes_the_oldest_first_and_never_what_the_rules_protect(self):
        lr = self.root / STATE_RUN_DIR / 'r'
        mb = 1 << 20
        self.mk(lr / 'old-48h', 48, mb)
        self.mk(lr / 'old-30h', 30, mb)
        self.mk(lr / 'pinned-40h', 40, mb, pin=True)
        self.mk(lr / 'live-45h', 45, mb)
        self.mk(lr / 'mid-20h', 20, mb)
        self.mk(lr / 'new-2h', 2, mb)          # the newest of the rest: --keep 1 holds it
        self.mk(lr / 'fresh-5min', 0.08, mb)   # may still be written (it is the newest: also kept)
        self.mk(lr / '20261031T113315Z-9c74', 400, mb)
        args = (self.runs, [lr], [str(lr / 'live-45h')], GC.pins(self.root, {}), 72, 1, self.now)
        self.assertEqual(GC.plan(*args)['remove'], [])
        pl = GC.plan(*args, need_bytes=int(1.5 * mb))
        self.assertEqual([x['name'] for x in pl['remove']], ['old-48h', 'old-30h'])
        self.assertEqual(set(x['by'] for x in pl['remove']), {'free-to'})
        self.assertEqual(pl['short_bytes'], 0)
        pl = GC.plan(*args, need_bytes=100 * mb)   # more than there is: everything allowed, and it says how much is missing
        self.assertEqual([x['name'] for x in pl['remove']], ['old-48h', 'old-30h', 'mid-20h', 'new-2h'][:len(pl['remove'])])
        names = {x['name'] for x in pl['remove']}
        self.assertFalse(names & {'pinned-40h', 'live-45h', 'fresh-5min', '20261031T113315Z-9c74'})
        self.assertGreater(pl['short_bytes'], 90 * mb)

    def test_cmd_gc_points_at_free_to_and_mcp_passes_it(self):
        lr = self.root / STATE_RUN_DIR / 'r'
        for i in range(4):
            self.mk(lr / ('r%d' % i), 10 + i, size=1 << 20)
        p = F.parser()
        # the box's free space is fixed for the test: the real one moved between the first read and gc's own (other lanes write to it)
        free_gb = 100.0
        vfs = types.SimpleNamespace(f_bavail=int(free_gb * 1e9 / 4096), f_frsize=4096)
        with mock.patch.object(F.os, 'statvfs', return_value=vfs), mock.patch.object(F, 'RUNS', self.runs), mock.patch.object(F, 'R', self.root), \
                mock.patch.object(F, 'stored_sessions', lambda *_: {}):
            o = run_gc(p.parse_args(['gc', '--keep', '0']))
            self.assertEqual(o['count'], 0)
            self.assertEqual([(r['kind'], r['records']) for r in o['records']], [('run', 0), ('launch', 4)])
            self.assertIn('older-than 24', o['next'])   # 4 MB: not worth a --free-to
            with mock.patch.object(GC, 'tree_bytes', lambda path, cap=0: (13 * 10 ** 9, True)):   # lab 3: 52 GB, none 72 h old
                o = run_gc(p.parse_args(['gc', '--keep', '0']))
                self.assertEqual(o['count'], 0)
                self.assertIn('the records hold 52.0 GB', o['next'])
                self.assertIn('frostline gc --dry-run --free-to', o['next'])
                o = run_gc(p.parse_args(['gc', '--keep', '0', '--free-to', str(free_gb + 20)]))
                self.assertEqual([x['name'] for x in o['candidates']], ['r3', 'r2'])   # 26 GB covers the 20 asked: the two oldest
                self.assertIn('frostline gc --free-to', o['next'])
                self.assertNotIn('warning', o)
                o = run_gc(p.parse_args(['gc', '--keep', '0', '--free-to', str(free_gb + 500)]))
                self.assertEqual(o['count'], 4)
                self.assertIn('less than --free-to', o['warning'])
            self.assertTrue((lr / 'r3').is_dir())   # every call above was a dry run
            o = run_gc(p.parse_args(['gc', '--keep', '0', '--free-to', str(free_gb + 0.001), '--yes']))
            self.assertEqual((o['removed'], o['refused']), (1, []))
            self.assertFalse((lr / 'r3').exists())
            self.assertTrue((lr / 'r2').is_dir())
            self.assertTrue(H.r_gc(F.UIO, dict(o, cmd='gc'), None))


OLD_SERVE = "    parser.add_argument('--seconds', type=int, default=90, choices=list(range(1, 3621)) + [86420])\n"
NEW_SERVE = "    parser.add_argument('--seconds', type=int, default=90, choices=range(1, 86421), metavar='1..86420')\n"


class SessionLimit(unittest.TestCase):
    def kit(self, text, checkout=False):
        d = Path(scratch_dir(prefix='fl-r8-kit-'))
        self.addCleanup(__import__('shutil').rmtree, d, True)
        stack = d / ('canon/stack' if checkout else 'stack')
        stack.mkdir(parents=True)
        serve = d / ('runtime' if checkout else 'frostline/runtime') / 'arm-dnssd' / 'serve.py'
        if text is not None:
            serve.parent.mkdir(parents=True)
            serve.write_text(text)
        return stack

    def test_read_from_the_kits_own_daemon_script(self):
        for checkout in (False, True):
            lim = CU.session_limit(self.kit(OLD_SERVE, checkout))
            self.assertEqual((lim['max'], lim['also']), (60, [1440]))
            self.assertIn('61 to 1439', lim['why'])
            self.assertIsNone(CU.session_limit(self.kit(NEW_SERVE, checkout)), 'the fixed daemon: no limit, no text, no refusal')
        self.assertIsNone(CU.session_limit(self.kit(None)))   # no script to read: nothing is claimed

    def test_which_lengths_are_refused(self):
        lim = CU.session_limit(self.kit(OLD_SERVE))
        for ok in (1, 23, 60, 1440):
            self.assertIsNone(CU.session_minutes_refusal(ok, lim))
        self.assertEqual(CU.session_minutes_refusal(61, lim)[1], 60)
        self.assertEqual(CU.session_minutes_refusal(120, lim)[1], 60)
        self.assertEqual(CU.session_minutes_refusal(1439, lim)[1], 1440)
        self.assertIn('--minutes 120 cannot start on this kit', CU.session_minutes_refusal(120, lim)[0])
        self.assertIsNone(CU.session_minutes_refusal(120, None))

    def test_first_hour_and_help_say_it_only_while_it_holds(self):
        lim = CU.session_limit(self.kit(OLD_SERVE))
        fh = CU.first_hour('4.37.7', lim)
        self.assertEqual(fh['limits']['session_minutes']['max'], 60)
        self.assertTrue(any('Session length: --minutes 1 to 60, or exactly 1440' in r for r in fh['rules']))
        self.assertTrue(any('Session length' in l for l in CU.first_hour_lines(lim)))
        self.assertNotIn('limits', CU.first_hour('4.37.8', None))
        self.assertEqual(len(CU.first_hour('4.37.8')['rules']), len(CU.FIRST_HOUR_RULES))
        self.assertFalse(any('Session length' in l for l in CU.first_hour_lines()))
        self.assertEqual(len(CU.FIRST_HOUR_RULES), 3, 'first_hour() must not grow the shared list')
        hj = CU.help_json(F.parser(), F.EXIT, '4.37.7', 'up', limit=lim)
        self.assertEqual(hj['limits']['session_minutes']['also'], [1440])
        self.assertIn('Session length', hj['units']['minutes'])
        self.assertNotIn('limits', CU.help_json(F.parser(), F.EXIT, '4.37.8', 'up'))
        for st in CU.FIRST_HOUR:   # the path itself never asks for a length the limit refuses
            if minutes := re.search(r'--minutes (\d+)', str(st['cli'])):
                self.assertIsNone(CU.session_minutes_refusal(int(minutes[1]), lim))

    def test_up_refuses_before_anything_starts_and_names_the_line_to_run(self):
        lim = CU.session_limit(self.kit(OLD_SERVE))
        a = F.parser().parse_args(['up', 'MyApp', '--minutes', '120'])
        with mock.patch.object(CU, 'session_limit', lambda stack: lim):
            with self.assertRaises(F.Fail) as c:
                from frostline_commands import up_effects

                up_effects.execute(a, F.CommandHost(vars(F)))
        e = c.exception
        self.assertEqual((e.kind, e.extra['why'], e.extra['next']), ('usage', 'session-limit', 'frostline up MyApp --minutes 60'))
        self.assertIn('61 to 1439', e.message)

    def test_the_longer_session_hint_never_names_a_length_that_cannot_start(self):
        lim = CU.session_limit(self.kit(OLD_SERVE))
        self.assertEqual((ERR._longer(23), ERR._longer(60), ERR._longer(10, lim)), (60, 120, 60))
        self.assertEqual((ERR._longer(40, lim), ERR._longer(60, lim), ERR._longer(720, lim)), (60, 1440, 1440))
        s = {'state': 'ended', 'reason': 'app bound reached', 'app_seconds': 3600, 'app': {'app_name': 'MyApp.app'}}
        self.assertIn('--minutes 1440', ERR.no_session(s, False, None, lim)[1]['next'])
        self.assertIn('--minutes 120', ERR.no_session(s, False)[1]['next'])


if __name__ == '__main__':
    unittest.main()
