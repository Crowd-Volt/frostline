"""lab 4 L4-0247: busy refusals say what is running, whose it is, since when and what to do, with `holders` and `next` in the
JSON; error "busy" and exit code 4 are unchanged. Before: "a solo launch holds LAUNCH.lock (devices wait for it to end)" and
"another launch is live (mldr pid N)" (the build stream met both on the team box and could not tell what to do).
Run: python3 -m unittest canon/stack/tools/tests/test_busy_messages.py"""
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
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-busy-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_human as H  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402


class _Box(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.p = [mock.patch.object(F, 'AGENT_ROOT', self.root), mock.patch.object(F, 'supervisor_alive', lambda s: s.get('alive', True)),
                  mock.patch.dict(os.environ, {'SUDO_USER': 'bob'}),
                  mock.patch.object(F.sys, 'argv', ['frostline', 'up', 'Settings', '--minutes', '23'])]
        for x in self.p:
            x.start()
        self.owners = self.enterContext(owner_store())
        self.t0 = time.time() - 12 * 60

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def session(self, device=None, app='Settings.app', owner=None, **kw):
        d = self.root if device is None else self.root / 'devices' / device
        d.mkdir(parents=True, exist_ok=True)
        s = dict({'id': 'S-%s' % (device or 'solo'), 'state': 'ready', 't_up': self.t0, 'app_seconds': 1380,
                  'bound_end': self.t0 + 1400, 'app': {'app_name': app}, 'prefix': str(d / 'dn-0000abcd' / 'p')}, **kw)
        SSF.put(d, s)
        if owner and device is not None:
            self.owners.claim(d, owner)
        elif owner:
            # the solo session's folder is no device or run folder, so the store holds no owner for it; answer for it directly
            # to keep the message wording (who to ask) covered
            real = F.USERS.read_owner
            patch = mock.patch.object(F.USERS, 'read_owner', lambda p: owner if Path(p) == self.root else real(p))
            patch.start()
            self.addCleanup(patch.stop)
        return s

    def refusal(self, fn, *a):
        with self.assertRaises(F.Fail) as c:
            fn(*a)
        f = c.exception
        self.assertEqual(f.kind, 'busy')
        self.assertEqual(F.EXIT[f.kind], 4)   # exit code unchanged
        return f


class SoloHoldsTheBox(_Box):
    def test_names_the_session_owner_time_and_what_to_do(self):
        self.session(owner='alice')
        f = self.refusal(F.busy_solo_holds_box)
        hm = time.strftime('%H:%M', time.localtime(self.t0))
        self.assertIn("A solo session of Settings (alice's, started %s, 12 min ago, ends by" % hm, f.message)
        self.assertIn('is using the whole box; devices can start once it ends', f.message)
        self.assertIn('ask alice to run `frostline down`', f.message)
        self.assertNotIn('LAUNCH.lock', f.message)
        self.assertIn('ask alice', f.extra['next'])
        self.assertEqual(f.extra['holders'][0]['owner'], 'alice')
        self.assertIsNone(f.extra['holders'][0]['device'])

    def test_own_session_says_run_it(self):
        self.session(owner='bob')
        f = self.refusal(F.busy_solo_holds_box)
        self.assertIn('of Settings (you, started', f.message)
        self.assertIn('run `frostline down`', f.message)

    def test_no_live_session_yet(self):
        f = self.refusal(F.busy_solo_holds_box)
        self.assertIn('A solo launch is starting or stopping', f.message)
        self.assertEqual(f.extra['next'], 'frostline status')


class SoloRefusedWhileOthersRun(_Box):
    def test_devices_listed_and_device_auto_offered(self):
        self.session('d1', owner='alice')
        self.session('d2', app='Maps.app')
        self.session('bgcache', app='bg.app')   # the background build is never listed
        f = self.refusal(F.busy_another_launch, 'mldr', '4242')
        self.assertIn('2 device sessions are running on this box: on d1 Settings', f.message)
        self.assertIn('on d2 Maps', f.message)
        self.assertNotIn('bg', f.message)
        self.assertIn('A solo launch needs the whole box', f.message)
        self.assertIn('ask alice to run `frostline --device d1 down`', f.message)
        self.assertIn('run `frostline --device d2 down`', f.message)
        self.assertEqual(f.extra['next'], 'frostline --device auto up Settings --minutes 23')
        self.assertEqual([h['device'] for h in f.extra['holders']], ['d1', 'd2'])
        self.assertNotIn('pid', f.message)

    def test_leftover_process_of_an_ended_session(self):
        s = self.session('d3', alive=False, state='failed')
        env = dict(os.environ, __mldr_vchroot=s['prefix'])
        p = subprocess.Popen(['sleep', '30'], env=env)
        try:
            # A just-started process can show an empty /proc/PID/environ for a moment (seen on GitHub's runner, kernel 7.0:
            # 0 bytes on the first read, the full environment 0.2 s later). A real stray mldr has been running for a while.
            t_end = time.time() + 5
            while time.time() < t_end and not Path('/proc/%d/environ' % p.pid).read_bytes():
                time.sleep(0.05)
            f = self.refusal(F.busy_another_launch, 'mldr', str(p.pid))
            self.assertIn('A launch that did not shut down cleanly is still running (device d3 S-d3, its mldr process is pid %d)'
                          % p.pid, f.message)
            self.assertIn('run `frostline --device d3 down`', f.message)
            self.assertEqual(f.extra['next'], 'frostline --device d3 down')
        finally:
            p.kill()
            p.wait()

    def test_unknown_process(self):
        before = time.strftime('%H:%M')   # the process starts in this minute or, when the clock turns here, in the next
        # ... or, by the product's reckoning, in the one before: it derives the start from the boot time in whole seconds
        # plus clock ticks, which can land a second or two early (failed once, started just after a minute turned)
        earlier = time.strftime('%H:%M', time.localtime(time.time() - 5))
        p = subprocess.Popen(['sleep', '30'])
        try:
            f = self.refusal(F.busy_another_launch, 'mldr', str(p.pid))
            self.assertIn('Another launch is running on this box that this Frostline does not know about (mldr pid %d, user'
                          % p.pid, f.message)
            self.assertTrue(any(', since %s' % t in f.message for t in (earlier, before, time.strftime('%H:%M'))), f.message)
            self.assertEqual(f.extra['next'], 'ps -o pid,user,lstart,args -p %d' % p.pid)
        finally:
            p.kill()
            p.wait()


class Rendering(_Box):
    def test_human_output_shows_the_message_and_next(self):
        self.session(owner='alice')
        f = self.refusal(F.busy_solo_holds_box)
        ui = mock.Mock(mark=lambda k: 'x', c=lambda code, t: t)
        lines = H.failure(ui, 'up', f.kind, f.message, f.extra)
        self.assertTrue(lines[0].startswith('x A solo session'))
        self.assertTrue(any('frostline down' in l for l in lines[1:]))
        self.assertNotIn('One app runs at a time', '\n'.join(lines))

    def test_old_wordings_gone(self):
        src = (HERE / 'frostline_core.py').read_text()
        for old in ("'a solo launch holds LAUNCH.lock (devices wait for it to end)')", "'another launch is live (%s pid %s)'",
                    "'LAUNCH.lock is held by another launch'", "'another relaunch is in progress')"):
            self.assertNotIn('raise Fail(\'busy\', ' + old, src)
        busy = [l for l in src.splitlines() if "raise Fail('busy'" in l]
        self.assertTrue(busy)


if __name__ == '__main__':
    unittest.main()

class OwnerAwareNext(_Box):
    def test_member_next_asks_owner_in_combined_team_mode(self):
        self.session(owner='alice')
        with mock.patch.dict(F.__dict__, MULTI=True, CALLER='bob'), \
                mock.patch.object(F.USERS, 'is_admin', lambda user: False):
            f = self.refusal(F.busy_solo_holds_box)
        self.assertIn('ask alice', f.extra['next'])
        self.assertNotIn('`frostline down`', f.extra['next'])

    def test_admin_next_explicitly_targets_solo(self):
        self.session(owner='alice')
        with mock.patch.dict(F.__dict__, MULTI=True, CALLER='bob'), \
                mock.patch.object(F.USERS, 'is_admin', lambda user: True):
            f = self.refusal(F.busy_solo_holds_box)
        self.assertIn('frostline --solo down', f.extra['next'])

    def test_starting_solo_without_record_has_actionable_team_hint(self):
        with mock.patch.dict(F.__dict__, MULTI=True, CALLER='bob'), \
                mock.patch.object(F.USERS, 'is_admin', lambda user: False):
            f = self.refusal(F.busy_solo_holds_box)
            self.assertIn('ask an admin', f.extra['next'])
        with mock.patch.dict(F.__dict__, MULTI=True, CALLER='bob'), \
                mock.patch.object(F.USERS, 'is_admin', lambda user: True):
            f = self.refusal(F.busy_solo_holds_box)
            self.assertEqual(f.extra['next'], 'frostline --solo status')


class NextContract(unittest.TestCase):
    def test_busy_and_full_without_a_specific_holder_have_a_safe_next_command(self):
        for kind in ('busy', 'full'):
            refusal = F.Fail(kind, 'try later')
            self.assertIsInstance(refusal.extra['next'], str)
            self.assertEqual(refusal.extra['next'], 'frostline devices')
