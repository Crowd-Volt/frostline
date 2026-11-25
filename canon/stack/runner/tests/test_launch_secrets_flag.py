"""REVIEW-1579-r1: launch.py passes the launch secrets to the runner, and a launch whose payload is gone does not start."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


class LaunchSecretsFlag(unittest.TestCase):
    def test_no_secrets_no_flag(self) -> None:
        self.assertEqual(launch.launch_secrets_flags({}), [])

    def test_a_present_payload_is_passed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.json'
            p.write_text('{}')
            self.assertEqual(launch.launch_secrets_flags({'FROSTLINE_LAUNCH_SECRETS': str(p)}), ['--launch-secrets', str(p)])

    def test_a_missing_payload_ends_the_launch(self) -> None:
        with tempfile.TemporaryDirectory() as d, self.assertRaisesRegex(SystemExit, 'not started without its secrets'):
            launch.launch_secrets_flags({'FROSTLINE_LAUNCH_SECRETS': str(Path(d) / 'gone.json')})


if __name__ == '__main__':
    unittest.main()
