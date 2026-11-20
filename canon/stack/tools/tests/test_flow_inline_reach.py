"""S2 (eval run 1, task 11): an inline Maestro flow is reachable from the core tools and a missing flow file says what it is.
Run: python3 -m unittest canon/stack/tools/tests/test_flow_inline_reach.py"""
from _scratch import scratch_dir
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-flowreach-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_mcp as M   # noqa: E402


class InlineFlow(unittest.TestCase):
    def test_cli_flow_stdin_points_at_do(self):
        with self.assertRaises(ValueError) as cm:
            M.passthrough_argv(['flow', '--dry-run', '-'])
        self.assertIn('do tool', str(cm.exception))
        self.assertIn('standard input', str(cm.exception))

    def test_cli_flow_with_a_file_still_passes(self):
        self.assertEqual(M.passthrough_argv(['flow', 'a.yaml', '--app', 'X']), ['flow', 'a.yaml', '--app', 'X'])

    def test_missing_flow_is_not_permission_denied(self):
        with self.assertRaises(F.FlowSpecError) as cm:
            F._flow_docs('/nonexistent-dir/login.yaml')
        msg = str(cm.exception)
        self.assertNotIn('Permission denied', msg)
        self.assertIn('no such file', msg)
        self.assertIn('do tool', msg)

    def test_member_stage_refusal_is_not_permission_denied(self):
        from unittest import mock
        err = OSError(13, 'Permission denied')
        with mock.patch.object(F, '_member_quiet', return_value=True), \
                mock.patch.object(F.USERS, 'in_member_area', return_value=False), \
                mock.patch.object(F.USERS, 'read_stage_file', side_effect=err):
            with self.assertRaises(F.FlowSpecError) as cm:
                F._flow_docs('/home/me/login.yaml')
        msg = str(cm.exception)
        self.assertNotIn('Permission denied', msg)
        self.assertIn('no such file, or not readable by you', msg)

    def test_cli_and_do_descriptions_say_where_inline_steps_go(self):
        tools = {name: desc for name, desc, _ in M.TOOLS}
        self.assertIn('do', tools['cli'])
        self.assertIn('Maestro', tools['do'])

    def test_skill_page_shows_inline_steps(self):
        text = (HERE.parent.parent / 'docs' / 'agent' / 'SKILL.md').read_text()
        self.assertIn('Maestro: inline, no file', text)
        self.assertIn('"tapOn"', text)


if __name__ == '__main__':
    unittest.main()
