"""The security guide names the contained worker, and `frostline run` parses. The worker, launcher and escape cases are Go's
(canon/go/codemode/run core_goru_contained_linux_test.go, cli/coderun goru_doctor_port_test.go); the policy file's verdicts
are TestPolicy there."""
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))


class FailClosed(unittest.TestCase):
    def test_security_guide_and_run_parser(self) -> None:
        security = (TOOLS.parents[2] / 'SECURITY.md').read_text()
        self.assertIn('frostline run', security)
        self.assertIn('`on goru`', security)
        self.assertNotIn('sandbox install', security)
        self.assertNotIn('bubblewrap', security)
        from test_flow_maestro import F
        args = F.parser().parse_args(['run', '-', '--lang', 'js'])
        self.assertEqual((args.cmd, args.lang), ('run', 'js'))


if __name__ == '__main__':
    unittest.main()
