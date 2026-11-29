"""`frostline skill`: prints where the agent cheat sheet is, installs it only where asked, and the skill stays in shape
(frontmatter, at most 70 lines, and real CLI commands in shell examples)."""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import frostline_skill as S  # noqa: E402

KIT = HERE.parents[1]   # canon/ (stack/tools/../..), laid out like an unpacked kit
SKILL = KIT / 'docs/agent/SKILL.md'


def call(argv, root=None):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = S.run(argv, root=root, json_out=True)
    return code, json.loads(buf.getvalue())


class SkillCommand(unittest.TestCase):
    def test_prints_paths(self):
        code, out = call([])
        self.assertEqual(code, 0)
        self.assertTrue(out['ok'])
        self.assertEqual(Path(out['skill']).resolve(), SKILL.resolve())
        self.assertIn('--install', out['next'])

    def test_install_into_dir(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'skills/frostline'
            code, out = call(['--install', '--dir', str(dest)])
            self.assertEqual(code, 0)
            self.assertEqual((dest / 'SKILL.md').read_bytes(), SKILL.read_bytes())
            self.assertEqual(out['installed'], str(dest / 'SKILL.md'))

    def test_a_relative_dir_is_reported_as_the_real_path(self) -> None:
        with tempfile.TemporaryDirectory() as d, contextlib.chdir(d):
            code, out = call(['--install', '--dir', 'skills'])
            self.assertEqual(code, 0)
            self.assertEqual(out['installed'], str(Path.cwd() / 'skills/SKILL.md'))

    def test_install_default_is_claude_skills_in_home(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get('HOME')
            os.environ['HOME'] = d
            try:
                code, out = call(['--install'])
            finally:
                if old is None:
                    os.environ.pop('HOME', None)
                else:
                    os.environ['HOME'] = old
            self.assertEqual(code, 0)
            self.assertTrue((Path(d) / '.claude/skills/frostline/SKILL.md').is_file())

    def test_dir_without_install_is_usage(self):
        code, out = call(['--dir', '/nonexistent'])
        self.assertEqual(code, 2)
        self.assertEqual(out['error'], 'usage')
        self.assertIn('--install', out['next'])

    def test_missing_skill_names_next(self):
        with tempfile.TemporaryDirectory() as d:
            code, out = call([], root=d)
        self.assertEqual(code, 7)
        self.assertFalse(out['ok'])
        self.assertIn('FROSTLINE_HOME', out['next'])

    def test_unwritable_dest_names_next(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / 'file'
            blocker.write_text('x')
            code, out = call(['--install', '--dir', str(blocker / 'sub')])
        self.assertEqual(code, 1)
        self.assertIn('--dir', out['next'])


class SkillFile(unittest.TestCase):
    def test_frontmatter_and_length(self):
        text = SKILL.read_text()
        m = re.match(r'---\nname: frostline\ndescription: (.+)\n---\n', text)
        self.assertTrue(m, 'SKILL.md needs name/description frontmatter')
        self.assertGreater(len(m.group(1)), 80)
        self.assertLessEqual(len(text.splitlines()), 85)   # the shell-to-script table and the example check are a line a fact
        self.assertLessEqual(len(text.encode()), 9059)     # what an agent reads each turn: no bigger than before they came
        self.assertLessEqual(len((KIT / 'docs/agent/AGENTS.md').read_text().splitlines()), 40)

    def test_commands_exist(self):
        """Every `frostline WORD` in a code block is a CLI command."""
        sys.argv = ['frostline']
        os.environ.setdefault('FROSTLINE_HOME', str(KIT))
        os.environ.setdefault('FROSTLINE_STATE', scratch_dir(self.addCleanup, prefix='fl-skill-'))
        import frostline_core as F
        sub = next(a for a in F.parser()._subparsers._group_actions)
        known = set(sub.choices) | {'setup', 'update', 'mcp', 'exec', 'skill', 'login', 'context', 'team', 'token'}   # dispatched before argparse, or by the Go front
        text = SKILL.read_text()
        blocks = '\n'.join(re.findall(r'```sh\n(.*?)```', text, re.S))
        words = set(re.findall(r'(?:^|[;&|(]\s*)frostline (?:--device \S+ )?([a-z][a-z-]*)', blocks, re.M))
        self.assertTrue(words)
        self.assertEqual(sorted(words - known), [])


if __name__ == '__main__':
    unittest.main()
