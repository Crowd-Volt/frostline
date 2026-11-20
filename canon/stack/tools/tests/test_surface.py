"""tooling lane r3: what an agent reads before its first call is complete and true.

- every verb in `frostline help --json` has a one-line description and an example, the example parses with the CLI's own
  parser, and none of the text uses a word only this project knows;
- the same for every MCP tool: a description, one example that fits the tool's schema and makes a command line the CLI
  accepts, no internal words; the server's instructions name only tools that exist;
- the agent docs the kit ships (SKILL.md, AGENTS.md, ALPHA-*.md): every documented command parses, no internal words, no
  fixed sleep, and the release a verb is marked with is the one the CLI says (`since` in help --json).

A verb or tool added without an example, or a doc line for a verb this release does not have, fails here (pr_check runs it).
"""
from _scratch import scratch_dir
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
KIT = TOOLS_DIR.parent / 'kit'
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-surface-'))
sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('alpha_doc_check_surface', KIT / 'alpha_doc_check.py')
DC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(DC)
_argv = sys.argv
sys.argv = ['frostline']
import frostline_cliux as CU   # noqa: E402
import frostline_mcp as M      # noqa: E402
import frostline_skill as SK   # noqa: E402
sys.argv = _argv

INTERNAL_OK = set()   # (verb, flag) whose help may use an internal word; none today


def cli():
    if not DC._CLI:
        DC._CLI.append(DC.CLI())
    return DC._CLI[0]


def example_commands(line):
    """the `frostline ...` commands of one example line (text after two spaces is a remark; `a; b` is two commands)"""
    out = []
    for part in re.split(r';\s+|\s\.\.\.\s', re.split(r'\s{2,}', line.strip())[0]):   # `a ... b` = a, later b
        if part.startswith('frostline'):
            out.append(part)
    return out


def refused(cmd):
    try:
        return cli().check(DC.tokens(cmd))
    except DC.Refused as e:
        return str(e)


def strings(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)
    elif isinstance(x, str):
        yield x


class Verbs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.help = CU.help_json(cli().parser)
        cls.verbs = {v['name']: v for v in cls.help['verbs']}

    def test_every_verb_has_a_description_and_an_example(self):
        self.assertGreater(len(self.verbs), 45)
        for name, v in self.verbs.items():
            self.assertTrue((v.get('summary') or '').strip(), '%s: no description (frostline_cliux.SUMMARIES)' % name)
            self.assertTrue(v.get('examples'), '%s: no example (its parser\'s ex(...), or frostline_cliux.EXAMPLES)' % name)

    def test_every_example_parses(self):
        n = 0
        for name, v in self.verbs.items():
            for line in v['examples']:
                for cmd in example_commands(line):
                    self.assertIsNone(refused(cmd), '%s example does not parse: %s' % (name, cmd))
                    n += 1
        self.assertGreater(n, 80)

    def test_no_internal_words(self):
        for name, v in self.verbs.items():
            texts = [v.get('summary', ''), v.get('usage', '')] + list(v.get('examples', []))
            texts += [a.get('help', '') for a in v['args'] if not any((name, f) in INTERNAL_OK for f in a.get('flags', ()))]
            for s in texts:
                self.assertEqual(DC.internal_words(s), [], '%s: %s' % (name, s[:160]))
        for s in strings([self.help['global_flags'], self.help['units'], self.help['output']]):
            self.assertEqual(DC.internal_words(s), [], s[:160])

    def test_since_names_real_verbs_and_flags(self):
        for name in CU.SINCE:
            self.assertIn(name, self.verbs, 'SINCE names a verb this CLI does not have: %s' % name)
            self.assertEqual(self.verbs[name].get('since'), CU.SINCE[name])
        for (name, flag), rel in CU.SINCE_FLAGS.items():
            flags = {f for a in self.verbs[name]['args'] for f in a.get('flags', ())}
            self.assertIn(flag, flags, 'SINCE_FLAGS names an option this CLI does not have: %s %s' % (name, flag))


class McpTools(unittest.TestCase):
    def test_every_tool_has_a_description_and_an_example(self):
        self.assertGreater(len(M.TOOLS), 35)
        for name, desc, schema in M.TOOLS:
            self.assertGreater(len(desc.strip()), 20, name)
            self.assertIn(name, M.EXAMPLES, '%s: no example (frostline_mcp.EXAMPLES)' % name)
            self.assertIn('Example: ' + json.dumps(M.EXAMPLES[name]), desc, name)
        self.assertEqual(set(M.EXAMPLES) - {n for n, _, _ in M.TOOLS} - {'rotate'}, set())   # rotate: only when the CLI has it

    def test_examples_fit_the_schema_and_the_cli(self):
        parsed = 0
        for name, desc, schema in M.TOOLS:
            ex = M.EXAMPLES[name]
            props = schema['properties']
            for k in schema.get('required', ()):
                self.assertIn(k, ex, '%s example lacks required %s' % (name, k))
            for k, v in ex.items():
                self.assertIn(k, props, '%s example has unknown argument %s' % (name, k))
                if props[k].get('enum'):
                    self.assertIn(v, props[k]['enum'], (name, k))
            try:
                argv = M.argv_for(name, dict(ex))
            except ValueError as e:   # a tool the server answers with more than one CLI call (screenshot, record, flow, ...)
                self.assertIn('unknown tool', str(e), name)
                continue
            self.assertIsNone(cli().check([str(x) for x in argv]), '%s example makes a line the CLI refuses: %s' % (name, argv))
            parsed += 1
        self.assertGreater(parsed, 28)

    def test_no_internal_words(self):
        for name, desc, schema in M.TOOLS:
            for s in [desc] + list(strings(schema)):
                self.assertEqual(DC.internal_words(s), [], '%s: %s' % (name, s[:160]))
        self.assertEqual(DC.internal_words(M.INSTRUCTIONS), [])

    def test_instructions_name_real_tools(self):
        names = {n for n, _, _ in M.TOOLS}
        for w in re.findall(r'\b[a-z]+(?:_[a-z]+)+\b', M.INSTRUCTIONS):
            self.assertIn(w, names, 'the server instructions name a tool that does not exist: %s' % w)
        for w in ('doctor', 'add', 'up', 'look', 'wait', 'expect', 'record', 'stats', 'report', 'down_all', 'ps', 'run_show', 'help', 'status', 'logs'):
            self.assertIn(w, names)
            self.assertRegex(M.INSTRUCTIONS, r'\b%s\b' % w)


class ShippedDocs(unittest.TestCase):
    DOCS = [(DC.AGENT_DOCS, n) for n in DC.AGENT_NAMES] + [(DC.KIT_DOCS, n) for n in DC.DOCS]

    def test_agent_docs_parse(self):
        rows = DC.run(DC.AGENT_DOCS, DC.AGENT_NAMES)
        self.assertGreater(len(rows), 60)
        self.assertEqual([(r['doc'], r['line'], r['command'], r['why']) for r in rows if not r['ok']], [])

    def test_no_internal_words(self):
        for d, name in self.DOCS:
            self.assertEqual(DC.internal_words((d / name).read_text()), [], name)

    def test_no_fixed_sleeps(self):
        for d, name in self.DOCS:
            for n, line in enumerate((d / name).read_text().splitlines(), 1):
                self.assertIsNone(re.search(r'(^|[;&|`\s])sleep\s+[\d.]', line), '%s:%d shows a fixed sleep: wait on a condition' % (name, n))

    def test_first_hour_is_in_every_entry_doc(self):
        for d, name in ((DC.AGENT_DOCS, 'SKILL.md'), (DC.AGENT_DOCS, 'AGENTS.md'), (DC.KIT_DOCS, 'ALPHA-QUICKSTART.md')):
            text = (d / name).read_text()
            self.assertIn('first hour', text.lower(), name)
            for verb in ('doctor --host', 'add ', 'up ', 'look', 'wait-for ', 'record ', 'down --all --wait'):
                self.assertIn('frostline ' + verb, text, '%s: the first-hour path lacks %s' % (name, verb))

    def test_release_marks_match_the_cli(self):
        """The release table (`help releases`) names every verb the CLI marks with `since`, on the row of that release, and no release
        the CLI does not know"""
        text = SK.guide('releases')   # `frostline help releases`: moved out of SKILL.md (prefix pass)
        rows = dict(re.findall(r'^\| (\d+\.\d+\.\d+) \| (.*) \|$', text, re.M))
        releases = set(CU.SINCE.values()) | set(CU.SINCE_FLAGS.values())
        self.assertEqual(set(rows), releases)
        for name, rel in CU.SINCE.items():
            self.assertRegex(rows[rel], r'`%s[ `]' % re.escape(name), '%s is not on the %s row' % (name, rel))
        for (name, flag), rel in CU.SINCE_FLAGS.items():
            self.assertIn(flag, rows[rel], '%s %s is not on the %s row' % (name, flag, rel))

    def test_the_check_catches_a_later_verb_and_an_internal_word(self):
        d = Path(scratch_dir(self.addCleanup))
        (d / 'SKILL.md').write_text('```sh\nfrostline nosuchverb --for ready\nfrostline up MyApp; frostline down --nosuchflag\n```\n'
                                    'Fixed in lab 2 (C170) on canon4.36; see `canon 4.37.5` and install-canon4.37.5.sh.\n')
        rows = DC.run(d, ('SKILL.md',))
        self.assertEqual([r['command'] for r in rows if not r['ok']], ['frostline nosuchverb --for ready', 'frostline down --nosuchflag'])
        self.assertEqual([w for _, w in DC.internal_words((d / 'SKILL.md').read_text())], ['lab 2', 'C170', 'canon'])


if __name__ == '__main__':
    unittest.main()
