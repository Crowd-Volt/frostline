"""lab 4 L4-0248 (#438 review #5 N3): member_may_read refuses an input that holds a link leading outside it. Before, a link to an
outside folder was checked at that folder's top only, so a second link nested in it (to something the service user can read
and the member cannot) was never checked, and `test`/`up --app` follow both when they copy. This test's account stands in for
the member; "another member's" file is mode 000 here.
Run: python3 -m unittest canon/stack/tools/tests/test_users_review5.py"""
import os
import pwd
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_users as U   # noqa: E402

ME = pwd.getpwuid(os.geteuid()).pw_name


class N3LinksLeavingTheInput(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest('root reads everything')
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(os.path.realpath(self.td.name))
        self.p = mock.patch.object(U, 'stage_roots', lambda u: [])
        self.p.start()
        self.app = self.d / 'app'
        (self.app / 'Frameworks' / 'X.framework' / 'Versions' / 'A').mkdir(parents=True)
        (self.app / 'Frameworks' / 'X.framework' / 'Versions' / 'A' / 'X').write_text('x')
        self.out = self.d / 'out'   # the member's own readable folder outside the input
        self.out.mkdir()
        self.secret = self.d / 'bob-secret'
        self.secret.write_text('bob')
        os.chmod(self.secret, 0o000)

    def tearDown(self):
        self.p.stop()
        os.chmod(self.secret, 0o600)
        self.td.cleanup()

    def refused(self):
        with self.assertRaises(U.StageError) as e:
            U.member_may_read(ME, str(self.app))
        return e.exception.strerror

    def test_review_scenario_nested_link_through_an_outside_folder(self):
        """app/L1 -> out (readable), out/L2 -> a file the member cannot read: refused at L1 (before: accepted)"""
        os.symlink(self.out, self.app / 'L1')
        os.symlink(self.secret, self.out / 'L2')
        msg = self.refused()
        self.assertIn('%s is a link inside it that leads outside it (to %s)' % (self.app / 'L1', self.out), msg)
        self.assertIn('replace the link with a copy', msg)

    def test_readable_outside_file_refused(self):
        (self.d / 'pub').write_text('p')
        os.symlink(self.d / 'pub', self.app / 'pub')
        self.assertIn('leads outside it', self.refused())

    def test_dangling_outside_link_refused(self):
        """a dangling link could be pointed anywhere after the check"""
        os.symlink(self.d / 'nowhere', self.app / 'dangling')
        self.assertIn('leads outside it (to %s)' % (self.d / 'nowhere'), self.refused())

    def test_relative_escape_refused(self):
        os.symlink('../../out', self.app / 'Frameworks' / 'up')
        self.assertIn('leads outside it', self.refused())

    def test_links_that_stay_inside_accepted(self):
        """a framework's usual links (Current -> A, X -> Versions/Current/X), absolute ones into the tree, dangling inside"""
        fw = self.app / 'Frameworks' / 'X.framework'
        os.symlink('A', fw / 'Versions' / 'Current')
        os.symlink('Versions/Current/X', fw / 'X')
        os.symlink(self.app / 'Frameworks', self.app / 'abs')
        os.symlink('not-yet', self.app / 'later')
        self.assertTrue(U.member_may_read(ME, str(self.app)))

    def test_input_itself_through_a_link_accepted(self):
        """the name given may be a link to the input (checked as before); only links inside the input must stay inside"""
        os.symlink(self.app, self.d / 'via')
        self.assertTrue(U.member_may_read(ME, str(self.d / 'via')))

    def test_stage_inputs_checked_too(self):
        """Staging does not exempt nested links from containment."""
        os.symlink(self.out, self.app / 'L1')
        with mock.patch.object(U, 'stage_open', lambda user, path, flags: os.open(str(path), flags)):
            with self.assertRaises(U.StageError):
                U.member_may_read(ME, str(self.app))

if __name__ == '__main__':
    unittest.main()
