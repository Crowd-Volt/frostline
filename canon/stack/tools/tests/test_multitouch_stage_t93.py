"""lab 4 t93: `frostline multitouch FILE` from an admin account on a single-user box stages FILE when the service user cannot read
it (a mode-750 home); a file the service user can read is passed as is."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_client_outputs import FCL


class Handed(Exception):
    pass


def run_main(argv):
    seen = {}

    def handover(passthrough, interactive, env):
        seen['argv'] = list(passthrough)
        raise Handed()
    with patch.object(FCL.sys, 'argv', ['frostline'] + argv), patch.object(FCL, 'team_member', return_value=False), \
         patch.object(FCL, 'handover', side_effect=handover), \
         patch.object(FCL, 'stage_copy', side_effect=lambda src, **k: (Path('/var/tmp/stage-x') / Path(src).name, None)), \
         patch.object(FCL, 'stage_member_input_args', side_effect=lambda raw, argv: raw):
        try:
            FCL.main()
        except Handed:
            pass
    return seen.get('argv')


class MultitouchStage(unittest.TestCase):
    def test_private_home_file_is_staged(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / 'home'; home.mkdir(); os.chmod(home, 0o750)
            f = home / 'mt.json'; f.write_text('{"fingers": [[[0, 1, 2], [100, 3, 4]]]}')
            self.assertEqual(run_main(['multitouch', str(f)]), ['multitouch', '/var/tmp/stage-x/mt.json'])

    def test_readable_file_is_passed_as_is(self):
        with tempfile.TemporaryDirectory() as td:
            os.chmod(td, 0o755)
            f = Path(td) / 'mt.json'; f.write_text('{}'); os.chmod(f, 0o644)
            with patch.object(FCL, 'others_can_read_tree', return_value=True):
                self.assertEqual(run_main(['multitouch', str(f)]), ['multitouch', str(f)])

    def test_stdin_is_not_staged(self):
        self.assertEqual(run_main(['multitouch', '-']), ['multitouch', '-'])


if __name__ == '__main__':
    unittest.main()
