"""lab 4 t86: `frostline update` refusals say what to do (sudo, a lab tree hiding the installed kit, no kit at all)."""
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_update as U  # noqa: E402


def run(argv, **env):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = U.main(argv)
    return rc, json.loads(out.getvalue())


class Messages(unittest.TestCase):
    def test_sudo_update_says_run_as_admin(self):
        with mock.patch.object(U, 'installed_home', return_value=Path('/opt/frostline')), \
                mock.patch.object(U.os, 'geteuid', return_value=0), \
                mock.patch.dict(os.environ, SUDO_USER='frostline-admin'):
            rc, r = run(['--list'])
        self.assertEqual(rc, 1)
        self.assertIn('as frostline-admin, without sudo', r['message'])
        self.assertEqual(r['next'], 'frostline update --list')

    def test_lab_tree_hiding_the_installed_kit_is_named(self):
        with mock.patch.object(U, 'installed_home', return_value=None), \
                mock.patch.object(U, '_etc_home_kit', return_value=(Path('/opt/frostline'), None)), \
                mock.patch.object(U, 'FC', None), mock.patch.dict(os.environ, FROSTLINE_HOME='/home/me/c436'):
            rc, r = run(['--list'])
        self.assertEqual(rc, 1)
        self.assertIn('FROSTLINE_HOME=/home/me/c436 selects a lab tree', r['message'])
        self.assertIn('/opt/frostline', r['message'])
        self.assertIn('unset FROSTLINE_HOME', r['next'])

    def test_no_install_at_all(self):
        with mock.patch.object(U, 'installed_home', return_value=None), \
                mock.patch.object(U, '_etc_home_kit', return_value=(None, 'no /etc/frostline/home')), \
                mock.patch.object(U, 'FC', None), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FROSTLINE_HOME', None)
            rc, r = run(['--list'])
        self.assertIn('no installed Frostline kit on this box (no /etc/frostline/home)', r['message'])
        self.assertIn('install-canon', r['next'])

    def test_admin_path_unchanged(self):
        with mock.patch.object(U, 'installed_home', return_value=Path('/opt/frostline')), \
                mock.patch.object(U.os, 'geteuid', return_value=1000), \
                mock.patch.object(U, '_etc', return_value='frostline'), \
                mock.patch.object(U, 'installed_update', return_value={'ok': True, 'cmd': 'update'}) as iu, \
                mock.patch.dict(os.environ, USER='frostline-admin'):
            rc, r = run(['--list'])
        self.assertEqual(rc, 0)
        iu.assert_called_once()


if __name__ == '__main__':
    unittest.main()
