"""The agent skill (`frostline mcp skill`, tested in the Go front) stays in shape
(frontmatter, at most 70 lines, and real CLI commands in shell examples)."""
import os
import re
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

KIT = HERE.parents[1]   # canon/ (stack/tools/../..), laid out like an unpacked kit
SKILL = KIT / 'docs/agent/SKILL.md'


class SkillFile(unittest.TestCase):
    def test_frontmatter_and_length(self):
        text = SKILL.read_text()
        m = re.match(r'---\nname: frostline\ndescription: (.+)\n---\n', text)
        self.assertTrue(m, 'SKILL.md needs name/description frontmatter')
        self.assertGreater(len(m.group(1)), 80)
        self.assertLessEqual(len(text.splitlines()), 85)   # the shell-to-script table and the example check are a line a fact
        # what an agent reads each turn: no bigger than before they came; +328 for "Hand it over": without it an agent ends with "done"
        # and the person has no link to open the app with; +240 for the names of features that no agent found (look --audit, matrix, compare,
        # net record, camera, motion, bluetooth, up --app-logs)
        self.assertLessEqual(len(text.encode()), 9627)
        self.assertLessEqual(len((KIT / 'docs/agent/AGENTS.md').read_text().splitlines()), 40)

    def test_commands_exist(self):
        """Every `frostline WORD` in a code block is a CLI command."""
        sys.argv = ['frostline']
        os.environ.setdefault('FROSTLINE_HOME', str(KIT))
        os.environ.setdefault('FROSTLINE_STATE', scratch_dir(self.addCleanup, prefix='fl-skill-'))
        import frostline_core as F
        sub = next(a for a in F.parser()._subparsers._group_actions)
        known = set(sub.choices) | {'setup', 'update', 'mcp', 'exec', 'login', 'context', 'team', 'token'}   # dispatched before argparse, or by the Go front
        text = SKILL.read_text()
        blocks = '\n'.join(re.findall(r'```sh\n(.*?)```', text, re.S))
        words = set(re.findall(r'(?:^|[;&|(]\s*)frostline (?:--device \S+ )?([a-z][a-z-]*)', blocks, re.M))
        self.assertTrue(words)
        self.assertEqual(sorted(words - known), [])


if __name__ == '__main__':
    unittest.main()
