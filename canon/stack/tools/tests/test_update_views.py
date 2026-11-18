"""canon4.37.6: `frostline update` names the `frostline view` servers that still run the old kit."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_update as U   # noqa: E402


def fake_proc(root, rows):
    for pid, argv in rows:
        d = Path(root) / str(pid)
        d.mkdir()
        (d / 'cmdline').write_bytes(b'\0'.join(a.encode() for a in argv) + b'\0')
    (Path(root) / 'self').mkdir()


class Views(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake_proc(self.tmp.name, [
            (101, ['/usr/bin/python3', '-B', '/opt/frostline/stack/tools/frostline_view.py', '--listen', '127.0.0.1:7447']),
            (102, ['/usr/bin/python3', '-B', '/opt/frostline/stack/tools/frostline_view.py', 'visitor', 'list']),
            (103, ['/usr/bin/python3', '-B', '/opt/frostline/stack/tools/frostline.py', 'up', 'Settings']),
            (104, ['grep', 'frostline_view.py'])])

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_view_servers_are_listed(self):
        rows = U.running_views(self.tmp.name)
        self.assertEqual([r['pid'] for r in rows], [101])
        self.assertEqual(rows[0]['user'], __import__('pwd').getpwuid(os.getuid()).pw_name)

    def test_a_kit_change_names_them(self):
        res = U.flag_views({'ok': True, 'cmd': 'update', 'to': 'canon 4.37.6'}, self.tmp.name)
        self.assertEqual(len(res['views_running']), 1)
        self.assertIn('1 `frostline view` server started before this change and still runs the old kit (pid 101 of', res['views_note'])
        self.assertIn('start `frostline view` again', res['views_note'])
        self.assertIn('views_note', U.flag_views({'ok': True, 'cmd': 'rollback'}, self.tmp.name))

    def test_nothing_is_said_when_nothing_changed(self):
        for res in ({'ok': True, 'cmd': 'update', 'unchanged': True}, {'ok': False, 'cmd': 'update'},
                    {'ok': True, 'cmd': 'list'}, {'ok': True, 'cmd': 'update', 'empty': True}):
            self.assertNotIn('views_running', U.flag_views(dict(res), self.tmp.name))

    def test_no_views_no_note(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertNotIn('views_note', U.flag_views({'ok': True, 'cmd': 'update'}, empty))


if __name__ == '__main__':
    unittest.main()
