"""D355: a device's processes run as the simulator's user (uid 501, gid 20). The off switch is variant guestroot for one device,
or root in the box admin's /etc/frostline/guest-ids for every device. This file checks:

  launch.py   the box setting (only a trusted file that says root turns it off) and the token -> run.py --guest-root
  run.py      --guest-root is the only way DARLINGSERVER_GUEST_ROOT reaches darlingserver; the record says which ids ran
  nsd         copies the admin's file into the namespace with root's other settings

Run under pr_check (--suite canon/stack/runner --only test_guest_ids)."""
import os
import re
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
RUN = ROOT / 'runtime/demoapp-launch/run.py'
LAUNCH = (ROOT / 'canon/stack/runner/launch.py').read_text()
NSD = ROOT / 'canon/stack/tools/frostline_nsd.py'


def box_setting_fn():
    m = re.search(r"^GUEST_IDS_SETTING = .*\n\n\ndef guest_ids_box_setting\(.*\n(?:(?:    .*|)\n)+", LAUNCH, re.M)
    assert m, 'launch.py has no guest_ids_box_setting'
    word = re.search(r"^def box_setting_word\(.*\n(?:(?:    .*|)\n)+", LAUNCH, re.M)
    assert word, 'launch.py has no box_setting_word'
    ns = {'Path': Path, 'os': os, 'stat': stat}
    exec(word.group(0) + m.group(0), ns)
    return ns


def launch_flags(tokens, box='user'):
    m = re.search(r"^    flags \+= \['--guest-root'\] .*\n", LAUNCH, re.M)
    assert m, 'launch.py lost the --guest-root line'
    ns = {'tokens': set(tokens), 'flags': [], 'guest_ids_box_setting': lambda: box}
    exec(m.group(0).strip(), ns)
    return ns['flags']


class LaunchTokens(unittest.TestCase):
    def test_the_default_is_the_simulator_user(self):
        self.assertEqual(launch_flags(set()), [])
        self.assertEqual(launch_flags({'device', 'norelaunch'}), [])

    def test_the_variant_or_the_box_keeps_root(self):
        self.assertEqual(launch_flags({'guestroot'}), ['--guest-root'])
        self.assertEqual(launch_flags(set(), box='root'), ['--guest-root'])
        self.assertEqual(launch_flags({'guestroot'}, box='root'), ['--guest-root'])

    def test_guestroot_is_a_known_token(self):
        self.assertRegex(LAUNCH, r"'nopark', 'guestroot',", "guestroot is not in launch.py's variant tokens")


class BoxSetting(unittest.TestCase):
    def setUp(self):
        self.ns = box_setting_fn()
        self.t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)

    def read(self, text='root\n', mode=0o644, uid=None):
        p = self.t / 'guest-ids'
        p.write_text(text)
        p.chmod(mode)
        return self.ns['guest_ids_box_setting'](p, os.getuid() if uid is None else uid)

    def test_only_the_admins_root_keeps_root(self):
        self.assertEqual(str(self.ns['GUEST_IDS_SETTING']), '/etc/frostline/guest-ids')
        self.assertEqual(self.read(), 'root')
        for text in ('user\n', '', 'off\n', 'rootx\n', 'root user\n', '0\n'):
            self.assertEqual(self.read(text), 'user', text)

    def test_a_file_that_cannot_be_trusted_never_gives_root(self):
        self.assertEqual(self.read(mode=0o664), 'user')
        self.assertEqual(self.read(mode=0o646), 'user')
        self.assertEqual(self.read(uid=os.getuid() + 1), 'user')
        f = self.ns['guest_ids_box_setting']
        self.assertEqual(f(self.t / 'missing', os.getuid()), 'user')
        self.assertEqual(f(self.t, os.getuid()), 'user')
        target = self.t / 'target'
        target.write_text('root\n')
        target.chmod(0o644)
        (self.t / 'link').symlink_to(target)
        self.assertEqual(f(self.t / 'link', os.getuid()), 'user')


class Runner(unittest.TestCase):
    def setUp(self):
        if not RUN.is_file():
            self.skipTest('run.py is outside this buildkit-only copy')
        self.run_py = RUN.read_text()

    def test_only_guest_root_sets_the_server_switch(self):
        self.assertIn("ap.add_argument('--guest-root', action='store_true'", self.run_py)
        sets = [m.start() for m in re.finditer(r"DARLINGSERVER_GUEST_ROOT", self.run_py)]
        self.assertEqual(len(sets), 2, 'run.py names DARLINGSERVER_GUEST_ROOT outside the --guest-root lines')
        block = re.search(r"        os\.environ\.pop\('DARLINGSERVER_GUEST_ROOT', None\) .*\n"
                          r"        os\.environ\.update\(\{'DARLINGSERVER_GUEST_ROOT': '1'\} if args\.guest_root else \{\}\)\n"
                          r"        record\['guest_ids'\] = .*\n", self.run_py)
        self.assertIsNotNone(block, 'run.py lost the guest ids block')

    def test_the_switch_is_set_before_the_server_starts(self):
        # every darlingserver of a run starts in _generations (guarded_server), which main calls after the switch is set
        starts = [m.start() for m in re.finditer(r"(?<!def )guarded_server\(h, ", self.run_py)]
        loop = self.run_py.index('\ndef _generations(S):')
        main = self.run_py.index('\ndef main(config=DEFAULT_CONFIG):')
        self.assertTrue(starts and all(loop < at < main for at in starts), 'a darlingserver starts outside _generations')
        at = self.run_py.index("os.environ.pop('DARLINGSERVER_GUEST_ROOT', None)")
        call = self.run_py.index('        _generations(_gen_state)\n', main)
        self.assertLess(main, at)
        self.assertLess(at, call)


class Namespace(unittest.TestCase):
    def test_nsd_copies_the_admins_file(self):
        if not NSD.is_file():
            self.skipTest('frostline_nsd.py is outside this copy')
        files = re.search(r"^ADMIN_FILES = \((.*?)\)", NSD.read_text(), re.M | re.S)
        self.assertIsNotNone(files)
        self.assertIn('"guest-ids"', files.group(1))


if __name__ == '__main__':
    unittest.main()
