"""The network state (configd_sim) starts after the app's first UI in the warm profile. The keyboard decides at its first appearance
whether its Dictate key is on, from the network state it reads then; a demand job nothing asks for early answered too late (the key
was missing on the first keyboard once sharingd's prewarm went, #1667). Host-only; nothing is launched: the sources are read (ast)."""
import ast
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAUNCH = HERE.parent / 'launch.py'
spec = importlib.util.spec_from_file_location('launch_under_test', LAUNCH)
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


def _prewarm_lines():
    return [l for l in LAUNCH.read_text().splitlines() if "'configd_sim@ui'" in l]


class NetstatePrewarm(unittest.TestCase):
    def test_one_prewarm_entry_after_the_first_ui(self):
        lines = _prewarm_lines()
        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertIn("pw += ['configd_sim@ui']", line)
        self.assertNotIn('@0', line, 'after the first UI, not during the launch')

    def test_guards(self):
        line = _prewarm_lines()[0]
        self.assertIn('netstate_hosted and netstate_prewarm_requested(tokens)', line)

    def test_the_profile_and_the_off_tokens(self):
        # main() has a local named device_profile (a Path), so the entry must call a module-level function, not device_profile()
        self.assertTrue(launch.netstate_prewarm_requested(set()))
        self.assertTrue(launch.netstate_prewarm_requested({'pwsharingd'}))
        self.assertFalse(launch.netstate_prewarm_requested({'lean'}))
        self.assertFalse(launch.netstate_prewarm_requested({'nopwnet'}))
        self.assertFalse(launch.netstate_prewarm_requested({'noprewarmui'}))

    def test_netstate_hosted_follows_the_job_it_starts(self):
        text = LAUNCH.read_text()
        self.assertIn("netstate_hosted = '--runtime-base-layer' in flags and 'nonetstate' not in tokens", text)
        self.assertIn("if netstate_hosted:\n        flags += ['--launchd-demand-job', 'com.apple.configd_sim', '--network-state']", text)

    def test_the_off_token_is_accepted(self):
        self.assertIn('nopwnet', launch.ACCEPTED_TOKENS)


if __name__ == '__main__':
    unittest.main()
