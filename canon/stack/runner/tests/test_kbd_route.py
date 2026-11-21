"""lab 2 t148: kbd (com.apple.TextInput.kbd) on every base-layer route, test runs with an app included (launch.py kbd_on_route).
Host-only; nothing is launched."""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test_kbd', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


class KbdOnRoute(unittest.TestCase):
    TABLE = [
        ('app launch', None, set(), True, True),
        ('app-hosted test', 'hosted', set(), True, True),
        ('UI test', 'ui', set(), True, True),
        ('logic test (no app)', 'logic', set(), True, False),
        ('no base layer', None, set(), False, False),
        ('nokbd', None, {'nokbd'}, True, False),
        ('noservices', 'hosted', {'noservices'}, True, False),
        ('services on too', None, {'services'}, True, True),
    ]

    def test_table(self):
        for name, mode, tokens, base, want in self.TABLE:
            with self.subTest(name):
                self.assertIs(launch.kbd_on_route(mode, tokens, base), want)


if __name__ == '__main__':
    unittest.main()
