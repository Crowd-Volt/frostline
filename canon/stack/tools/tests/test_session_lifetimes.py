"""lab 4 t102: every session length `up --minutes` accepts (1..1440) must be a lifetime the device's DNS daemon accepts.
4.37.6.1: serve.py took 1..3620 or 86420 only, so 61..1439 minutes failed at start ('DNS-SD socket startup failed')."""
import ast
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SERVE = REPO / 'runtime/arm-dnssd/serve.py'
LAUNCH = REPO / 'canon/stack/runner/launch.py'


def accepted(path, flag):
    """the choices of PATH's add_argument(FLAG, ...), evaluated (range / list literals only)"""
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'add_argument' and node.args \
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == flag:
            for kw in node.keywords:
                if kw.arg == 'choices':
                    return eval(compile(ast.Expression(kw.value), str(path), 'eval'), {'range': range, 'list': list})
    raise AssertionError('%s has no %s choices' % (path, flag))


class SessionLifetimes(unittest.TestCase):
    def test_dns_daemon_takes_every_session_length(self):
        dns = accepted(SERVE, '--seconds')
        missing = [m for m in range(1, 1441) if max(60, m * 60) + 20 not in dns]   # run.py: session seconds + 20
        self.assertEqual(missing, [], 'serve.py refuses these --minutes: %s' % missing[:10])

    def test_launcher_takes_every_session_length(self):
        app = accepted(LAUNCH, '--app-seconds')
        self.assertEqual([m for m in range(1, 1441) if max(60, m * 60) not in app], [])

    def test_lifetime_stays_finite(self):
        self.assertNotIn(86421, accepted(SERVE, '--seconds'))
        self.assertNotIn(0, accepted(SERVE, '--seconds'))


if __name__ == '__main__':
    unittest.main()
