"""lab 4 DOGFOOD-1 #3 (S1): on a shared box `--device auto` and plain device names stay inside the member's own devices.
A member's agent chose device "auto" (the tool text offered it) and landed on the shared d1 in 2 of 2 runs, and the busy
message itself recommended `--device auto`."""
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('frostline_users_df1', TOOLS / 'frostline_users.py')
U = importlib.util.module_from_spec(spec)
spec.loader.exec_module(U)


class OwnDevices(unittest.TestCase):
    def setUp(self):
        self.p = [mock.patch.object(U, 'is_admin', lambda u: u in (None, 'root', 'carol')),
                  mock.patch.object(U, 'members', lambda: ['dogfood', 'amelia', 'carol', 'a-sixteen-chars-x']),
                  mock.patch.object(U.pwd, 'getpwnam', lambda n: SimpleNamespace(pw_uid={'dogfood': 1004, 'amelia': 1001}.get(n, 1100)))]
        for x in self.p:
            x.start()
        self.td = tempfile.TemporaryDirectory()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.td.cleanup()

    def dev(self, name):
        d = Path(self.td.name) / name
        d.mkdir(exist_ok=True)
        return d

    def test_own_names(self):
        own = U.own_devices('dogfood')
        self.assertEqual(own[:3], ['dogfood', 'dogfood-2', 'dogfood-3'])
        self.assertEqual(len(own), 16)
        for n in U.own_devices('a-sixteen-chars-x'):
            self.assertRegex(n, '^%s$' % U.DEVICE_RE)   # cut to 16 characters
        self.assertEqual(len(set(U.own_devices('a-sixteen-chars-x'))), 16)

    def test_member_refused_shared_and_others_names(self):
        for name in ('d1', 'd16', 'shared', 'amelia-2'):
            r = U.device_check('up', name, self.dev(name), 'dogfood', False, False)
            self.assertIsNotNone(r, name)
            self.assertNotIn('--device auto`', r[0])
            self.assertIn('dogfood', r[1])
        for name in ('dogfood', 'dogfood-2', 'dogfood-16', 'flb-u1004'):
            self.assertIsNone(U.device_check('up', name, self.dev(name), 'dogfood', False, False), name)

    def test_a_device_already_owned_stays_usable(self):
        d = self.dev('d1')
        (d / 'owner.json').write_text('{"owner": "dogfood"}')
        self.assertIsNone(U.device_check('up', 'd1', d, 'dogfood', False, False))

    def test_admin_unchanged(self):
        self.assertIsNone(U.device_check('up', 'd1', self.dev('d1'), 'carol', False, False))


class CliWiring(unittest.TestCase):
    """the CLI's auto loop and busy hints (frostline.py is a script with module-level side effects: checked as source)"""
    SRC = (TOOLS / 'frostline.py').read_text()

    def test_auto_uses_own_names_on_a_shared_box(self):
        body = self.SRC[self.SRC.index('def _auto_names'):self.SRC.index('def _another_device_text')]
        self.assertIn('USERS.own_devices(CALLER)', body)
        self.assertIn("if _DEV_ARG == 'auto':", self.SRC)
        self.assertIn('names = _auto_names()', self.SRC)

    def test_busy_messages_do_not_hard_code_auto(self):
        self.assertEqual(re.findall(r"start another on a free device with `--device auto`", self.SRC), [])
        self.assertEqual(re.findall(r"Pick a free device with '\s*'`--device auto`", self.SRC), [])
        body = self.SRC[self.SRC.index('def _another_device_text'):self.SRC.index('def _lock_device')]
        self.assertIn("another device of yours with `--device %s`", body)

    def test_mcp_device_text(self):
        m = (TOOLS / 'frostline_mcp.py').read_text()
        self.assertNotIn('"auto" for up = the first \'\n                                                \'free device', m)
        self.assertIn('other names are refused', m)


    def test_viewer_offers_own_names(self):
        v = (TOOLS / 'frostline_view.py').read_text()
        body = v[v.index('def free_names'):v.index('def input_refused')]
        self.assertIn('USERS.own_devices(who)', body)
        self.assertIn('for name in free_names(self.slots):', v)


if __name__ == '__main__':
    unittest.main()
