"""lab 4 L4-0189 (dogfood 4.34 #6): every `frostline ...` command in the alpha docs the kit ships parses with the CLI's own
argparse (stack/kit/alpha_doc_check.py), the kit ships every doc on make_kit412.py's lists from its one copy in canon/docs, and
every relative link in the repo's own .md files resolves.
Run: python3 -m unittest canon/stack/tools/tests/test_alpha_doc_check.py"""
from _scratch import scratch_dir
import ast
import importlib.util
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2] / 'kit'
REPO = KIT.parents[2]
spec = importlib.util.spec_from_file_location('alpha_doc_check_t', KIT / 'alpha_doc_check.py')
DC = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(DC)


class AlphaDocCheck(unittest.TestCase):
    def test_shipped_docs_match_the_cli(self):
        rows = DC.run() + DC.run(DC.AGENT_DOCS, DC.AGENT_NAMES)
        self.assertGreater(len(rows), 50)
        self.assertEqual([r for r in rows if not r['ok']], [])

    def test_every_variant_that_a_shipped_doc_names_starts_on_an_installed_kit(self) -> None:
        """make_kit412.py stops at a word that the kit neither records (variants.txt) nor lists as one that starts on the default entries"""
        known = {line.split()[0] for line in (KIT / 'variants.txt').read_text().splitlines() if line.strip() and not line.startswith('#')}
        for node in ast.parse((KIT / 'make_kit412.py').read_text()).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == '_DOC_VARIANTS_ON_DEFAULT':
                known |= ast.literal_eval(node.value)
        docs, agent = DC.kit_doc_lists(KIT / 'make_kit412.py')
        pages = [DC.CANON_DOCS / name for name in docs] + [DC.AGENT_DOCS / name for name in agent]
        named = {token for page in pages for words in re.findall(r'--variant[ =]([a-z0-9.]+(?:\+[a-z0-9.]+)*)', page.read_text()) for token in words.split('+')}
        self.assertGreater(len(named), 5)
        self.assertEqual(named - known, set())

    def test_the_laptop_team_and_react_native_pages_match_the_cli(self) -> None:
        rows = DC.run(REPO / 'docs', ('laptop.md', 'react-native.md', 'team.md'))
        self.assertGreater(len(rows), 30)
        self.assertEqual([r for r in rows if not r['ok'] and r['command'] != 'frostline rn'], [])   # `frostline rn` names the group

    def test_rn_words_and_options_are_checked_against_the_go_verbs(self) -> None:
        good = [['up', 'MyApp', '--port', '8081', '--forward', '3000,4000', '--wait-for', 'Home', '--attach'], ['down'], ['status'],
                ['reload', '--expect=Home'], ['devmenu'], ['push', 'MyApp', '--shell', 'MyApp.app', '--no-warm'],
                ['push', '--shell=MyApp.app', '--out', 'dist/MyApp.app'], ['stamp', 'MyApp.app', '--native-input', 'x.h']]
        self.assertEqual([DC._rn(words) for words in good], [None] * len(good))
        for words in (['start'], ['_rn-push', 'MyApp'], ['push', 'MyApp', '--stage-only'], ['up', '--nope'], ['up', 'MyApp', '--port'], ['down', '--attach'], []):
            self.assertIsNotNone(DC._rn(words), words)

    def test_view_is_known_with_the_options_of_the_go_verb(self) -> None:
        checker = DC.CLI()
        for words in ([], ['--keep', '--json'], ['--drawn', '--listen', '127.0.0.1:0'], ['--stop'], ['--help']):
            self.assertIsNone(checker.check(['view', *words]), words)
        for words in (['--kept'], ['--listen']):
            self.assertIsNotNone(checker.check(['view', *words]), words)

    def test_connect_words_and_the_removed_serve_invite(self) -> None:
        good = [['you@BOX'], ['you@BOX', '-p', '2222', '-J', 'jump', '-i', '~/.ssh/id'], []]
        self.assertEqual([DC._connect(words) for words in good], [None] * len(good))
        for words in (['-p', '22', 'box'], ['box', '-o', 'ProxyCommand=x'], ['box', '-p']):
            self.assertIsNotNone(DC._connect(words), words)
        self.assertIsNotNone(DC._serve(['invite']))
        self.assertIsNone(DC._serve([]))

    def test_the_kit_ships_one_named_copy_of_each_doc(self) -> None:
        self.assertEqual(DC.COMMAND_DOCS, ('ALPHA-QUICKSTART.md', 'ALPHA-UPDATE.md', 'ALPHA-KNOWN-ISSUES.md', 'DEV-OVERLAY.md'))
        self.assertEqual(DC.AGENT_NAMES, ('SKILL.md', 'AGENTS.md'))
        self.assertEqual(DC.missing_docs(), [])
        self.assertEqual(sorted((KIT / 'docs').glob('*.md')), [])

    def test_a_missing_doc_or_a_second_copy_fails_loudly(self) -> None:
        d = Path(scratch_dir(self.addCleanup))
        (d / 'docs/agent').mkdir(parents=True)
        (d / 'old').mkdir()
        (d / 'docs/ALPHA-UPDATE.md').write_text('# update\n')
        (d / 'docs/agent/SKILL.md').write_text('# skill\n')
        (d / 'old/ALPHA-UPDATE.md').write_text('# update\n')
        found = DC.missing_docs(d / 'docs', ('ALPHA-UPDATE.md', 'ALPHA-QUICKSTART.md'), d / 'docs/agent', ('SKILL.md', 'AGENTS.md'), d / 'old')
        self.assertEqual([name for name, _ in found], ['ALPHA-QUICKSTART.md', 'AGENTS.md', 'ALPHA-UPDATE.md'])
        self.assertIn('second copy', found[-1][1])
        recipe = d / 'make_kit412.py'
        recipe.write_text("TOOLS = ('frostline.py',)\n")
        with self.assertRaisesRegex(SystemExit, 'no SHIPPED_DOCS'):
            DC.kit_doc_lists(recipe)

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


class RepoDocLinks(unittest.TestCase):
    LINK = re.compile(r'\]\(([^)\s#]+)(?:#[^)]*)?\)')

    def test_every_relative_link_in_a_tracked_doc_resolves(self) -> None:
        """A moved or deleted doc takes its links with it in the same change (docs-trim, 12-10). Upstream vendor docs excepted."""
        if not (REPO / '.git').exists():
            self.skipTest('needs a git checkout (git ls-files)')
        docs = subprocess.run(['git', 'ls-files', '-z', '*.md'], cwd=REPO, capture_output=True, text=True, check=True).stdout
        broken = []
        for rel in filter(None, docs.split('\0')):
            if rel.startswith('canon/go/vendor/'):
                continue
            path = REPO / rel
            for link in self.LINK.findall(path.read_text(errors='replace')):
                if not re.match(r'[a-z][a-z0-9+.-]*:', link) and not link.startswith('/') and not (path.parent / link).exists():
                    broken.append(f'{rel} -> {link}')
        self.assertEqual(broken, [])
