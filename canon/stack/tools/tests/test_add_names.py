"""The names an add may carry (the refusals ahead of source access are the front's: callerio add_source_test.go)."""
import os
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_names as Users


class AddNames(unittest.TestCase):
    def test_supported_boundaries_and_spaces(self):
        self.assertIsNone(Users.device_name_error('d' * 16))
