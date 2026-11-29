"""The names an add may carry (the refusals ahead of source access are the front's: callerio add_source_test.go)."""
import os
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_users as Users


class AddNames(unittest.TestCase):
    def test_supported_boundaries_and_spaces(self):
        self.assertIsNone(Users.device_name_error('d' * 16))
        self.assertIsNone(Users.app_name_error('m' * 64 + '/' + 'a' * 200))
        self.assertIsNone(Users.app_name_error('é' * 116))
        self.assertIsNone(Users.app_name_error('member/Ice Cubes'))
