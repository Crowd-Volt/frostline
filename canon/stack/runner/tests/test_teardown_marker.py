"""lab 3 v163: run.sh writes the teardown marker, and passes the final-save marker's folder, only in the app run's host-owned
control folder R/control/<run name>/; the runner and appdata.py no longer read markers from the prefix, which the device
can write."""

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[4]
RUN_SH = (ROOT / 'canon/stack/runner/run.sh').read_text()
NAME = '20261120T150000Z-abcd'
UNIT = 'ios-linux-app-h85-I-20261120T150000Z-abcdef'   # FROSTLINE_LAUNCH_UNIT; launch.py's controller is app-h85-I-<suffix>


def guest_read_fn():
    m = re.search(r'^fl_guest_read\(\)\{.*\}\n', RUN_SH, re.M)
    return m.group(0) if m else ''   # absent before #2631: the old control_dir runs alone


def observer_stop_loop():
    m = re.search(r'^for o in \$\(.*?"\$RUN/launch.stdout".*?^done\n', RUN_SH, re.S | re.M)
    return m.group(0)


def control_dir_fn():
    m = re.search(r'^control_dir\(\)\{\n.*?^\}\n', RUN_SH, re.S | re.M)
    return m.group(0)


class TeardownMarker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.run = self.r / 'runs/x/run'
        self.run.mkdir(parents=True)
        self.ctl = self.r / 'controller-runs/app-h85-I-20261120T150000Z-abcdef'   # launch.py's controller for UNIT
        self.unit = UNIT
        self.ctl.mkdir(parents=True, mode=0o700)
        (self.run / 'launch.stdout').write_text(json.dumps({'controller': str(self.ctl), 'unit': 'u'}) + '\n')
        self.app = self.r / 'launch/r' / NAME
        self.app.mkdir(parents=True)
        (self.ctl / 'app.stdout').write_text('%s\n' % self.app)

    def lookup(self, r=None):
        p = subprocess.Popen(['bash', '-c', guest_read_fn() + control_dir_fn() + 'control_dir'], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                             env=dict(os.environ, RUN=str(self.run), R=r or str(self.r), FROSTLINE_LAUNCH_UNIT=self.unit))
        try:
            out, _ = p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)   # its own group only: a reader blocked on a FIFO must not outlive the test
            p.communicate()
            self.fail('control_dir hung')
        return out.strip() if p.returncode == 0 else None

    def made(self):
        (self.r / 'control' / NAME).mkdir(parents=True, mode=0o700)
        self.assertEqual(self.lookup(), str(self.r / 'control' / NAME))   # the good case, before each planted one

    def assert_refused_fast(self):
        t0 = time.monotonic()
        self.assertIsNone(self.lookup())
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_a_fifo_does_not_hang_teardown(self):
        """#2631: a FIFO as app.stdout (no writer) used to block head forever"""
        self.made()
        f = self.ctl / 'app.stdout'
        keep = f.read_bytes()
        f.unlink()
        os.mkfifo(f)
        self.assert_refused_fast()
        f.unlink()
        f.write_bytes(keep)
        self.assertEqual(self.lookup(), str(self.r / 'control' / NAME))

    def stop_observers(self):
        """run.sh's observer stop, with systemctl printing the unit it would stop"""
        p = subprocess.Popen(['bash', '-c', guest_read_fn() + 'systemctl(){ echo "$3"; }\n' + observer_stop_loop()],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                             env=dict(os.environ, RUN=str(self.run)))
        try:
            out, _ = p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
            self.fail('the observer stop hung')
        return out.split()

    def test_the_observer_stop_reads_launch_stdout_defensively(self):
        """SEC-2632 F2: teardown's observer stop read launch.stdout with a bare awk (a FIFO blocked it)"""
        f = self.run / 'launch.stdout'
        f.write_text('OBSERVER /x/frames/obs-1\nOWNED_PORTRAIT_FRAME_OBSERVER /y/p-2\n')
        self.assertEqual(self.stop_observers(), ['ios-linux-obs-obs-1.service', 'ios-linux-opobs85-p-2.service'])
        f.unlink()
        os.mkfifo(f)
        t0 = time.monotonic()
        self.assertEqual(self.stop_observers(), [])
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_the_observer_stop_names_literal_observer_units_only(self):
        """SEC-2668: systemctl takes a glob as a pattern over every unit of the account, so OBSERVER /x/* stopped every device's
        observers. Only a plain last name is an observer's, given with .service (a literal name)"""
        f = self.run / 'launch.stdout'
        f.write_text('OBSERVER /x/*\nOBSERVER /x/obs-?\nOWNED_PORTRAIT_FRAME_OBSERVER /y/[a-z]*\nOBSERVER /x/a\\x2a\n'
                     'OBSERVER /x/a@b\nOBSERVER /x/a:b\nOBSERVER\nOBSERVER /x/obs-3/\nOWNED_PORTRAIT_FRAME_OBSERVER p-4\n')
        self.assertEqual(self.stop_observers(), ['ios-linux-obs-obs-3.service', 'ios-linux-opobs85-p-4.service'])

    def test_a_link_to_either_file_or_the_controller_is_refused(self):
        self.made()
        elsewhere = self.r / 'elsewhere'
        elsewhere.mkdir()
        f = self.ctl / 'app.stdout'
        (elsewhere / f.name).write_bytes(f.read_bytes())
        f.unlink()
        f.symlink_to(elsewhere / f.name)
        self.assert_refused_fast()
        f.unlink()
        f.write_bytes((elsewhere / f.name).read_bytes())
        real = self.r / 'controller-runs/c2'
        self.ctl.rename(real)
        self.ctl.symlink_to(real)   # this launch's controller name, but a link to another folder
        self.assert_refused_fast()
        self.ctl.unlink()
        real.rename(self.ctl)
        runs = self.r / 'controller-runs'
        runs.rename(self.r / 'cr-real')
        runs.symlink_to(self.r / 'cr-real')   # controller-runs itself a link
        self.assert_refused_fast()

    def test_a_planted_controller_cannot_point_at_another_run(self):
        """#2631, SEC-2632 F1: the controller is this launch's own (FROSTLINE_LAUNCH_UNIT), never a path a record names. A
        guest folder or another run's controller (each with an app.stdout naming another run whose control folder exists) is
        not used; nor is a unit name that is not a launch unit's."""
        self.made()
        other = '20261120T160000Z-beef'
        (self.r / 'control' / other).mkdir(mode=0o700)
        guest = self.r / 'launch/.local/controller-runs/c1'   # a folder the device can write
        sibling = self.r / 'controller-runs/app-h85-I-20261120T160000Z-beef00'   # another run's controller, same state
        for d in (guest, sibling):
            d.mkdir(parents=True)
            (d / 'app.stdout').write_text('%s\n' % (self.r / 'launch/r' / other))
            (self.run / 'launch.stdout').write_text(json.dumps({'controller': str(d), 'unit': 'u'}) + '\n')
            self.assertEqual(self.lookup(), str(self.r / 'control' / NAME), d)
        for unit in ('', 'u', UNIT + 'x', 'ios-linux-app-h85-I-../../x', 'ios-linux-obs-20261120T150000Z-abcdef'):
            self.unit = unit
            self.assertIsNone(self.lookup(), unit)

    def test_a_state_path_that_is_not_normal_still_finds_it(self):
        """SEC-2632 F1: FROSTLINE_STATE with a trailing / or a // was refused by the string compare"""
        self.made()
        for r in (str(self.r) + '/', str(self.r).replace('/', '//', 1)):
            found = self.lookup(r)
            self.assertTrue(found and os.path.samefile(found, self.r / 'control' / NAME), (r, found))

    def test_large_files_are_read_only_to_64_kib(self):
        big = self.r / 'big'
        big.write_bytes(b'x' * 70000 + b'\n')
        out = subprocess.run(['bash', '-c', guest_read_fn() + 'fl_guest_read "$1"', '-', str(big)], capture_output=True,
                             timeout=20).stdout
        self.assertEqual(len(out), 65536)

    def test_the_python_worker_reads_app_stdout_capped(self):
        src = (ROOT / 'canon/stack/runner/launch.py').read_text()
        self.assertNotIn("(RUN / 'app.stdout').read_text()", src)
        self.assertIn("(RUN / 'app.stdout').open('rb').read(65536)", src)

    def test_found_only_when_the_runner_made_it(self):
        self.assertIsNone(self.lookup())
        (self.r / 'control' / NAME).mkdir(parents=True, mode=0o700)
        self.assertEqual(self.lookup(), str(self.r / 'control' / NAME))

    def test_a_link_or_an_odd_name_is_refused(self):
        (self.r / 'control').mkdir(mode=0o700)
        (self.r / 'control' / NAME).symlink_to(self.app)
        self.assertIsNone(self.lookup())
        (self.ctl / 'app.stdout').write_text('%s\n' % (self.r / 'tmp'))
        self.assertIsNone(self.lookup())

    def teardown_steps(self, freezer):
        """run.sh from the marker to the unit's stop, with programs that write down what each of them finds"""
        self.made()
        home, tools = self.r / 'home', self.r / 'bin'
        (home / 'libexec').mkdir(parents=True)
        tools.mkdir()
        (self.r / 'freezer').write_text(freezer)
        found = '#!/bin/bash\necho "%s $(cat "$R/freezer") $([ -e "$R/control/' + NAME + '/teardown" ] && echo marked)" >> "$R/steps"\n'
        for program, name, more in ((tools / 'systemctl', '$2 $3', 'echo runs > "$R/freezer"\n'), (tools / 'python3', 'stop', ''),
                                    (home / 'libexec/frostline-core', '$1', '')):
            program.write_text(found % name + more)
            program.chmod(0o755)
        text = re.search(r'^UNIT="\$\{FROSTLINE_LAUNCH_UNIT:-\}"\n.*?^\[ -n "\$UNIT" \] && python3 .*? stop .*?\n', RUN_SH, re.S | re.M).group(0)
        env = dict(os.environ, RUN=str(self.run), R=str(self.r), PREFIX='/p', STACK='/s', FROSTLINE_LAUNCH_UNIT=self.unit, FROSTLINE_HOME=str(home),
                   FROSTLINE_APP_DATA_STORE='/store', PATH='%s:%s' % (tools, os.environ['PATH']))
        subprocess.run(['bash', '-uc', guest_read_fn() + control_dir_fn() + text], env=env, stdout=subprocess.DEVNULL, timeout=20, check=True)
        return (self.r / 'steps').read_text().splitlines()

    def test_a_device_that_stands_still_runs_again_before_it_is_asked(self):
        """a frozen device's cfprefsd wrote nothing and its runner did not answer: 4 s for each stop, and the last settings lost. The
        marker comes first, for the core puts no device to sleep that has it (hostfacts/sleep_linux.go, inUse)"""
        self.assertEqual(self.teardown_steps('stands'), ['thaw %s.service stands marked' % self.unit, 'flush-prefs runs marked', 'stop runs marked'])

    def test_no_marker_is_read_or_written_in_the_prefix(self):
        self.assertNotIn('$PREFIX/.frostline-teardown', RUN_SH)
        self.assertIn('--control "$SAVE_CTL"', RUN_SH)
        for rel in ('runtime/app-runner/run.py', 'canon/stack/tools/appdata.py'):
            src = (ROOT / rel).read_text()
            self.assertNotIn("/ '.frostline-teardown'", src, rel)
            self.assertNotIn("/ '.frostline-appdata-final'", src, rel)


if __name__ == '__main__':
    unittest.main()
