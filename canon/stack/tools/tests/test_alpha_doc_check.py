"""lab 4 L4-0189 (dogfood 4.34 #6): every `frostline ...` command in the alpha docs the kit ships parses with the CLI's own
argparse (stack/kit/alpha_doc_check.py), the kit carries ALPHA-KNOWN-ISSUES.md, and canon/docs and the kit's copies agree.
Run: python3 -m unittest canon/stack/tools/tests/test_alpha_doc_check.py"""
from _scratch import scratch_dir
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2] / 'kit'
spec = importlib.util.spec_from_file_location('alpha_doc_check_t', KIT / 'alpha_doc_check.py')
DC = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(DC)


class AlphaDocCheck(unittest.TestCase):
    def test_shipped_docs_match_the_cli(self):
        rows = DC.run() + DC.run(DC.AGENT_DOCS, DC.AGENT_NAMES)
        self.assertGreater(len(rows), 50)
        self.assertEqual([r for r in rows if not r['ok']], [])

    def test_rn_words_and_options_are_checked_against_the_go_verbs(self) -> None:
        good = [['up', 'MyApp', '--port', '8081', '--forward', '3000,4000', '--wait-for', 'Home', '--attach'], ['down'], ['status'],
                ['reload', '--expect=Home'], ['_rn-push', 'MyApp', '--stage-only', '--shared']]
        self.assertEqual([DC._rn(words) for words in good], [None] * len(good))
        for words in (['start'], ['push', 'MyApp'], ['up', '--nope'], ['up', 'MyApp', '--port'], ['down', '--attach'], []):
            self.assertIsNotNone(DC._rn(words), words)

    def test_kit_ships_the_alpha_docs_in_sync(self):
        self.assertEqual(DC.docs_in_sync(), [])
        for name in DC.DOCS:
            self.assertTrue((KIT / 'docs' / name).is_file(), name)

    def test_the_434_mistakes_are_caught(self):
        d = Path(scratch_dir(self.addCleanup))
        (d / 'ALPHA-QUICKSTART.md').write_text(
            '```sh\nfrostline data --erase MyApp              # erase\nfrostline audio --stats\n'
            'frostline state clear MyApp\nfrostline up MyApp --minutes 60\nfrostline type --secret < pw.txt\n```\n'
            'Inline: `frostline test` and `frostline report --nope`.\n')
        rows = DC.run(d, ('ALPHA-QUICKSTART.md',))
        bad = {r['command'] for r in rows if not r['ok']}
        self.assertEqual(bad, {'frostline data --erase MyApp', 'frostline audio --stats', 'frostline report --nope'})
        self.assertEqual(len(rows), 7)

    def test_removed_look_path_is_refused_in_fenced_and_inline_examples(self) -> None:
        docs = Path(scratch_dir(self.addCleanup))
        (docs / 'SKILL.md').write_text(
            '```sh\nfrostline look PATH\n```\n'
            'See `frostline look screen.png`, `frostline look --image`, or `frostline screenshot PATH`.\n'
        )
        rows = DC.run(docs, ('SKILL.md',))
        self.assertEqual([(r['command'], r['ok']) for r in rows], [
            ('frostline look PATH', False),
            ('frostline look screen.png', False),
            ('frostline look --image', True),
            ('frostline screenshot PATH', False),
        ])

    def test_an_old_releases_note_may_name_a_removed_command_but_current_text_may_not(self) -> None:
        d = Path(scratch_dir(self.addCleanup))
        (d / 'ALPHA-QUICKSTART.md').write_text(
            '## Now\n\nUse `frostline client` here.\n\n## New in 4.37.8\n\n- The laptop client is in the kit: `frostline client` prints the line.\n'
            '\n## Known limits (0.1 preview)\n\nNo `frostline client` either.\n')
        rows = DC.run(d, ('ALPHA-QUICKSTART.md',))
        self.assertEqual([(r['line'], r['ok']) for r in rows], [(3, False), (7, True), (11, False)])

    def test_commands_and_tokens(self):
        c = DC.commands('```\nfrostline up X --json   # c\n```\nsee `frostline down` now\n')
        self.assertEqual(c, [(2, 'frostline up X --json', False), (4, 'frostline down', True)])
        self.assertEqual(DC.tokens('frostline --device d1 up X --json < f | tee'), ['up', 'X'])


if __name__ == '__main__':
    unittest.main()
