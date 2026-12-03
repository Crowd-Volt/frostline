"""lab 3 v142 (F1): frostline_nsguard.py refuses everything outside its one shape. Unprivileged unit tests of each refusal;
the root-only end-to-end case runs when the tests run as root (sudo python3 -m unittest ...) and is skipped otherwise.
Run: python3 -m unittest canon/stack/tools/tests/test_nsguard.py"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HELPER = Path(__file__).resolve().parents[1] / 'frostline_nsguard.py'
spec = importlib.util.spec_from_file_location('frostline_nsguard_t', HELPER)
ns = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(ns)


N = iter(range(10 ** 6))


def env_file(d, data='{"PATH": "/usr/bin"}', mode=0o600, name=None):
    p = os.path.join(d, name or 'nsguard-env-%d-%08x.json' % (os.getpid(), next(N)))
    with open(p, 'w') as f:
        f.write(data)
    os.chmod(p, mode)
    return p


class Targets(unittest.TestCase):
    def test_hide_list_is_fixed(self):
        h = ns.hide_list(999, '/var/lib/frostline', '/var/lib/frostline')
        paths = [os.path.join(b, *p) for _, b, p, _ in h]
        self.assertIn('/run/user/999', paths)
        self.assertIn('/run/dbus', paths)
        self.assertIn('/run/frostline', paths)   # the core's socket is never reachable from a guarded tree
        self.assertIn('/var/lib/frostline/dispatch', paths)
        self.assertIn('/var/lib/frostline/control-socket', paths)   # every device's control socket (REVIEW-1422 M1)
        self.assertTrue(all('..' not in x for x in paths))


    def test_mandatory_targets_never_skip_a_bad_directory(self) -> None:
        lc = mock.Mock()
        lc.unshare.return_value = 0
        lc.mount.return_value = 0
        uid = os.getuid()
        for fault in ('missing', 'link', 'file', 'mode', 'owner'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as state:
                for name in ns.MANDATORY_STATE_HIDES:   # as the namespace service makes them before a tree
                    (Path(state) / name).mkdir(0o700)
                core_io = Path(state) / 'core-io'
                if fault == 'mode':
                    core_io.chmod(0o755)
                elif fault != 'owner':
                    core_io.rmdir()
                    if fault == 'link':
                        core_io.symlink_to(Path(state) / 'view')
                    elif fault == 'file':
                        core_io.touch()
                expected_uid = uid + 1 if fault == 'owner' else uid
                with mock.patch.object(ns.os, 'mkdir'), \
                        mock.patch.object(ns, 'hide_list', return_value=[('dir', state, ('core-io',), expected_uid)]), \
                        self.assertRaises(ns.Refused):
                    ns.hide(lc, uid, None, state)

    def test_open_target_refuses_links_and_foreign_owner(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, 'real'))
            os.symlink(os.path.join(d, 'real'), os.path.join(d, 'link'))
            self.assertIsNone(ns.open_target(d, ('link',), os.getuid(), True))
            self.assertIsNone(ns.open_target(d, ('real',), os.getuid() + 1, True))
            fd = ns.open_target(d, ('real',), os.getuid(), True)
            self.assertIsNotNone(fd)
            os.close(fd)
            with self.assertRaises(ns.Refused):
                ns.open_target(d, ('..',), None, True)


if __name__ == '__main__':
    unittest.main()
