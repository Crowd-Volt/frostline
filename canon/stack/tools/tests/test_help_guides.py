"""prefix pass (inbox/tooling/FROM-eval-prefix-cost.md): the agent skill page is read on every turn, so the topics an agent needs once moved
to frostline_skill.GUIDES_MD and are printed by `frostline help TOPIC`. Run: python3 -m unittest canon/stack/tools/tests/test_help_guides.py"""
from _scratch import scratch_dir
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
KIT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import frostline_skill as SK   # noqa: E402

SKILL_BYTES_MAX = 12000   # was 22,907 (4.37.8.2)


def cli(*argv):
    env = dict(os.environ, FROSTLINE_HOME=str(HERE.parent), FROSTLINE_STATE=scratch_dir(prefix='fl-guides-'))
    p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline.py'), *argv], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout, p.stderr


class Guides(unittest.TestCase):
    def test_every_topic_has_text_and_the_page_is_short(self):
        for topic in SK.GUIDE_TOPICS:
            self.assertTrue(SK.guide(topic), topic)
        self.assertIsNone(SK.guide('nosuchtopic'))
        self.assertLessEqual(len((KIT / 'docs/agent/SKILL.md').read_bytes()), SKILL_BYTES_MAX)
        skill = (KIT / 'docs/agent/SKILL.md').read_text()
        self.assertIn('frostline help TOPIC', skill)
        for gone in ('What ships in which release', 'Watch the device live', 'A shared box', 'Update and roll back'):
            self.assertNotIn(gone, skill)

    def test_help_topic_prints_the_guide_then_the_verb(self):
        rc, out, _ = cli('help', 'motion')
        self.assertEqual(rc, 0)
        self.assertIn('frostline motion stop', out.split('usage:')[0])
        self.assertIn('usage:', out)

    def test_topics_that_are_not_verbs(self):
        rc, out, _ = cli('help', 'releases', '--json')
        self.assertEqual(rc, 0)
        doc = json.loads(out.strip().splitlines()[-1])
        self.assertEqual((doc['ok'], doc['topic']), (True, 'releases'))
        self.assertIn('4.37.6', doc['guide'])
        rc, out, _ = cli('help', 'shared')
        self.assertEqual(rc, 0)
        self.assertIn('Team members are trusted', out)

    def test_help_json_carries_the_guide_of_a_verb(self):
        rc, out, _ = cli('help', 'record', '--json')
        self.assertEqual(rc, 0)
        verbs = json.loads(out.strip().splitlines()[-1])['verbs']
        self.assertTrue(verbs and 'guide' in verbs[0] and 'record' in verbs[0]['guide'])


class GuideText(unittest.TestCase):
    def test_the_documentation_checker_reads_the_guides_like_the_skill_page(self):
        """every `frostline VERB --flag` in a guide is a real command, and no internal word appears (what the checker does for SKILL.md)"""
        sys.path.insert(0, str(KIT / 'stack' / 'kit'))
        import alpha_doc_check as DC
        d = Path(scratch_dir(self.addCleanup, prefix='fl-guides-doc-'))
        (d / 'REFERENCE.md').write_text(SK.GUIDES_MD)
        rows = DC.run(d, ('REFERENCE.md',))
        self.assertGreater(len(rows), 10)
        self.assertEqual([(r['line'], r['command'], r['why']) for r in rows if not r['ok']], [])
        self.assertEqual(DC.internal_words(SK.GUIDES_MD), [])


class FirstTimeAgent(unittest.TestCase):
    """round 4 of root (the last prefix cut): with the setup check and the troubleshooting sections behind `help check` / `help trouble`, a first-time agent reading only the
    page can still make its first three calls: up (after add), look, and one action that checks itself"""

    def test_the_page_alone_gives_add_up_look_and_a_checked_action_in_order(self):
        import re
        page = (KIT / 'docs/agent/SKILL.md').read_text()
        block = re.search(r'## 1\. The first hour\n\n```sh\n(.*?)```', page, re.S).group(1)
        lines = [l.split('#')[0].strip() for l in block.splitlines() if l.strip()]
        first = [next(i for i, l in enumerate(lines) if l.startswith(prefix)) for prefix in
                 ('frostline doctor --host', 'frostline add ', 'frostline up ', 'frostline look', 'frostline tap-label ')]
        self.assertEqual(first, sorted(first), 'doctor, add, up, look, then the action: in that order')
        action = next(l for l in lines if l.startswith('frostline tap-label '))
        self.assertIn('--expect-visible', action, 'the first action checks itself')
        self.assertIn('--json', next(l for l in lines if l.startswith('frostline up ')))
        for needed in ('frostline wait-for', 'frostline down --all --wait'):
            self.assertTrue(any(l.startswith(needed) for l in lines), needed)

    def test_what_was_cut_is_one_command_away_and_the_page_says_so(self):
        page = (KIT / 'docs/agent/SKILL.md').read_text()
        self.assertIn('help trouble', page)
        self.assertIn('`check`', page)
        rc, out, _ = cli('help', 'check')
        self.assertEqual(rc, 0)
        for word in ('doctor --host', 'selftest', 'ffmpeg'):
            self.assertIn(word, out)
        rc, out, _ = cli('help', 'trouble', '--json')
        self.assertEqual(rc, 0)
        guide = json.loads(out.strip().splitlines()[-1])['guide']
        for word in ('frostline report', 'gc --dry-run', 'next'):
            self.assertIn(word, guide)

    def test_the_page_is_smaller_than_it_was(self):
        self.assertLess(len((KIT / 'docs/agent/SKILL.md').read_bytes()), 12000)   # 22,907 sealed; 14,755 before this cut


if __name__ == '__main__':
    unittest.main()
