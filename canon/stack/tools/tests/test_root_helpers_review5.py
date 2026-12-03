"""lab 4 L4-0246 (review #5 of #454): one test per LOW/INFO item on the root helpers.
N2: stallsnap drops what it read of a process whose credentials changed (an exec of a setuid program by the same pid) during
the read, re-checked through the same /proc directory fd after every read done as root. N4: killrun reads the real uid again
right before each signal and confirms the pidfd is alive after that read. N5: image-install removes stale root-owned partial
files with no live writer; stallsnap pins run.sh with a pidfd; the FUSE user_allow_other caveat is in the docs and the
installer. N6: install.sh refuses a --state whose parents are not all root-owned without group/other write.
These run without root (the helpers' "root" checks compare with the test's own uid where needed).
Run: python3 -m unittest canon/stack/tools/tests/test_root_helpers_review5.py"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
KIT = TOOLS.parent / 'kit'
DOCS = TOOLS.parents[1] / 'docs'
sys.dont_write_bytecode = True
KEY = 'ios-26.5-23F77-arm64'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class N5StalePartials(unittest.TestCase):
    def setUp(self):
        self.fm = load('frostline_mount_r5', TOOLS / 'frostline_mount.py')
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.open(self.tmp.name, os.O_RDONLY | os.O_DIRECTORY)
        self.p = mock.patch.object(self.fm, 'ROOT', os.getuid())
        self.p.start()

    def tearDown(self):
        self.p.stop()
        os.close(self.d)
        self.tmp.cleanup()

    def part(self, name, age):
        f = Path(self.tmp.name) / name
        f.write_bytes(b'hsqs' + b'\0' * 100)
        t = time.time() - age
        os.utime(f, (t, t))
        return f

    def test_stale_dead_writer_removed(self):
        dead = subprocess.Popen(['true'])
        dead.wait()
        f = self.part('.%s.%d.partial' % (KEY, dead.pid), 3600)
        with mock.patch('sys.stdout'):
            self.assertEqual(self.fm.clean_partials(self.d), [f.name])
        self.assertFalse(f.exists())

    def test_fresh_partial_kept(self):
        dead = subprocess.Popen(['true'])
        dead.wait()
        f = self.part('.%s.%d.partial' % (KEY, dead.pid), 30)
        self.assertEqual(self.fm.clean_partials(self.d), [])
        self.assertTrue(f.exists())

    def test_live_writer_kept(self):
        """an old partial whose image-install is still running (stalled on its input) is left to that writer"""
        w = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '/x/frostline_mount.py', 'image-install', KEY])
        try:
            time.sleep(0.2)
            f = self.part('.%s.%d.partial' % (KEY, w.pid), 3600)
            self.assertEqual(self.fm.clean_partials(self.d), [])
            self.assertTrue(f.exists())
        finally:
            w.kill()
            w.wait()

    def test_other_names_links_and_foreign_owner_untouched(self):
        keep = [self.part('%s.sqsh' % KEY, 3600), self.part('.%s.12x.partial' % KEY, 3600), self.part('.evil.1.partial', 3600)]
        decoy = Path(self.tmp.name) / 'decoy'
        decoy.write_text('x')
        link = Path(self.tmp.name) / ('.%s.999999999.partial' % KEY)
        link.symlink_to(decoy)
        with mock.patch.object(self.fm, 'ROOT', os.getuid() + 1):   # a partial not owned by root: not ours, kept
            other = self.part('.%s.999999998.partial' % KEY, 3600)
            self.assertEqual(self.fm.clean_partials(self.d), [])
        with mock.patch('sys.stdout'):
            self.assertEqual(self.fm.clean_partials(self.d), ['.%s.999999998.partial' % KEY])
        for f in keep + [decoy]:
            self.assertTrue(f.exists(), f)
        self.assertTrue(link.is_symlink())
        self.assertFalse(other.exists())

    def test_image_install_cleans_first(self):
        src = (TOOLS / 'frostline_mount.py').read_text()
        body = src[src.index('def image_install('):src.index('def image_open(')]
        self.assertLess(body.index('clean_partials(d)'), body.index('os.open(tmp,'))


class N5FuseCaveat(unittest.TestCase):
    def test_docs_and_installer(self):
        for p in (DOCS / 'ALPHA-KNOWN-ISSUES.md', KIT / 'docs' / 'ALPHA-KNOWN-ISSUES.md'):
            self.assertIn('user_allow_other', p.read_text(), p)
        self.assertIn("user_allow_other' /etc/fuse.conf", (KIT / 'install.sh').read_text())


class N6StateParents(unittest.TestCase):
    """the installer's state_parents_ok, extracted and run with ROOT_UID = this test's uid (so its own temp folders count as
    root-owned)"""
    def check(self, state, root_uid=None):
        src = (KIT / 'install.sh').read_text()
        fn = src[src.index('state_parents_ok() {'):]
        fn = fn[:fn.index('\n}\n') + 3]
        script = 'ROOT_UID=%d\n%s\nstate_parents_ok "$1"\n' % (os.getuid() if root_uid is None else root_uid, fn)
        return subprocess.run(['bash', '-c', script, 'x', state], capture_output=True, text=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(os.path.realpath(self.tmp.name))
        os.chmod(self.base, 0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_path_accepted(self):
        r = self.check('/var/lib/frostline', root_uid=0)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_service_user_writable_parent_refused(self):
        (self.base / 'svc').mkdir(mode=0o755)
        r = self.check(str(self.base / 'svc' / 'state'), root_uid=os.getuid() + 1)   # a parent owned by someone else
        self.assertEqual(r.returncode, 1)
        self.assertIn(str(self.base / 'svc'), r.stdout)
        self.assertIn('must be root-owned', r.stdout)

    def test_group_or_other_writable_parent_refused(self):
        w = self.base / 'shared'
        w.mkdir()
        os.chmod(w, 0o775)
        r = self.check(str(w / 'state'))
        self.assertEqual(r.returncode, 1)
        self.assertIn('%s (owner uid %d, mode 775' % (w, os.getuid()), r.stdout)

    def test_sticky_world_writable_refused(self):
        w = self.base / 'tmpish'
        w.mkdir()
        os.chmod(w, 0o1777)
        r = self.check(str(w / 'a' / 'state'))   # missing parents are skipped; the existing one is checked
        self.assertEqual(r.returncode, 1)
        self.assertIn('mode 1777', r.stdout)

    def test_link_in_the_path_refused(self):
        real = self.base / 'real'
        real.mkdir()
        (self.base / 'ln').symlink_to(real)
        r = self.check(str(self.base / 'ln' / 'state'))
        self.assertEqual(r.returncode, 1)
        self.assertIn('resolves to %s' % (real / 'state'), r.stdout)

    def test_relative_refused(self):
        self.assertEqual(self.check('var/lib/frostline').returncode, 1)

    def test_checked_before_any_change(self):
        # the state is the account's own now; the parent rule guards the kit prefix (root's, run by the account), through
        # prefix_parents_ok, which is state_parents_ok on the prefix's parent
        src = (KIT / 'install.sh').read_text()
        self.assertIn('state_parents_ok "$parent/x"', src)
        check = src.index('if ! bad_prefix=$(prefix_parents_ok "$PREFIX")')
        self.assertLess(check, src.index('# ---- 2. packages'))
        self.assertLess(check, src.index('doit "State folders in $STATE"'))
        self.assertLess(check, src.index('doit "Kit folder $KITS"'))


if __name__ == '__main__':
    unittest.main()
