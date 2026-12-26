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


def cli(*argv, output: str | None = None):
    env = dict(os.environ, FROSTLINE_HOME=str(HERE.parent), FROSTLINE_STATE=scratch_dir(prefix='fl-guides-'))
    env.update({'FROSTLINE_OUTPUT': output} if output else {})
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

    def test_help_topic_prints_the_guide_then_where_the_verb_page_is(self):
        rc, out, _ = cli('help', 'record')
        self.assertEqual(rc, 0)
        self.assertIn('frostline record --stop /tmp/anim1', out)
        self.assertTrue(out.rstrip().endswith('Usage\n  frostline record --help   (its flags and examples)'), out[-200:])
        rc, out, _ = cli('help', 'motion')   # a guide, no longer a verb: record --layers took it (DESIGN-8d)
        self.assertEqual(rc, 0)
        self.assertIn('frostline record /tmp/m --layers --background', out)
        self.assertNotIn('motion start', out)

    def test_the_front_sends_every_guide_topic_here(self) -> None:
        """help_index.json's guides are the topics the Go front leaves to this CLI (`help NAME` is the guide, not the page)."""
        import frostline_skill as SK

        index = json.loads((HERE.parents[1] / 'go/schema/help_index.json').read_text())
        self.assertEqual(sorted(index['guides']), sorted(SK.GUIDE_TOPICS))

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


class SetupAndTroubleshootingGuides(unittest.TestCase):
    def test_check_and_trouble_have_detailed_examples(self):
        rc, out, _ = cli('help', 'check')
        self.assertEqual(rc, 0)
        for word in ('doctor', 'ffmpeg'):
            self.assertIn(word, out)
        rc, out, _ = cli('help', 'trouble', '--json')
        self.assertEqual(rc, 0)
        guide = json.loads(out.strip().splitlines()[-1])['guide']
        for word in ('frostline report', '`frostline gc` lists', 'next'):
            self.assertIn(word, guide)
        self.assertNotIn('gc --yes', guide)

class MediaTopic(unittest.TestCase):
    def test_media_and_its_aliases_point_to_push_file(self) -> None:
        """team box 11-26: `help media` and `help photos` were refused as `no verb`"""
        for topic in ('media', 'photos', 'videos', 'contacts', 'fixtures'):
            rc, out, err = cli('help', topic)
            self.assertEqual(rc, 0, (topic, out, err))
            self.assertIn('frostline state push', out, topic)
            rc, out, _ = cli('help', topic, '--json')
            doc = json.loads(out.strip().splitlines()[-1])
            self.assertEqual((rc, doc['ok']), (0, True), topic)
            self.assertIn('state push', doc['guide'], topic)
        self.assertIn('frostline help media', (KIT / 'docs/agent/SKILL.md').read_text())

    def test_a_guessed_media_verb_names_device_media_and_the_guide(self) -> None:
        """a guessed `photos` once named state push, the only way in; it now names the library route, and the guide both"""
        import frostline_cliux as CU
        for word in ('photos', 'videos', 'contacts', 'media', 'addmedia'):
            self.assertIn('frostline device media add', CU.VERB_HINTS[word], word)
            self.assertIn('frostline help media', CU.VERB_HINTS[word], word)
        self.assertIn('state push', CU.VERB_HINTS['files'])

    def test_uninstall_names_the_app_verb_and_the_installer(self) -> None:
        """first-hour 12-11: a new user's `frostline uninstall` was sent to `app remove` only; removing Frostline is the installer's"""
        import frostline_cliux as CU
        self.assertIn('frostline app remove NAME', CU.VERB_HINTS['uninstall'])
        self.assertIn('install.sh --uninstall', CU.VERB_HINTS['uninstall'])


    def test_help_refuses_an_option_it_does_not_take(self) -> None:
        """canary r24: `help --no-such-option-fl` answered the catalog (ok, rc 0), so the preflight's wrong-call check went red"""
        for argv in (('help', '--no-such-option-fl'), ('help', 'up', '--no-such-option-fl'), ('help', '--json', '--zz'), ('help', 'loop', '--zz')):
            rc, out, _ = cli(*argv, output='json')
            doc = json.loads(out.strip().splitlines()[-1])
            self.assertEqual((rc, doc['ok'], doc['error'], doc['cmd']), (2, False, 'usage', 'help'), argv)
            self.assertIn('unrecognized arguments: --', doc['message'], argv)
        rc, out, err = cli('help', '--no-such-option-fl', output='human')
        self.assertEqual(rc, 2)
        self.assertIn('Unrecognized arguments: --no-such-option-fl', err)
        for argv in (('help', '--json'), ('help', '--all'), ('help', 'up', '--deadline', '5'), ('help', '--timeout', '9')):
            rc, out, _ = cli(*argv, output='json')
            self.assertEqual(rc, 0, argv)
            self.assertNotIn('"ok": false', out, argv)


if __name__ == '__main__':
    unittest.main()
