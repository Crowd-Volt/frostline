"""prefix pass (eval run 1, inbox/tooling/FROM-eval-prefix-cost.md): the tool list is read on every turn, so it carries one `expect` spelling
and none of the four options every tool shares. The old spellings stay accepted for one release.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_prefix.py"""
from _scratch import scratch_dir
import json
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-prefix-'))
sys.argv = ['frostline_mcp']
import frostline_mcp as M   # noqa: E402

LIST_BYTES_MAX = 9000   # was 11,622 (4.37.8.2): 18 core tools, compact JSON


class ListedSchema(unittest.TestCase):
    def test_core_list_is_small(self):
        size = sum(len(json.dumps(t, separators=(',', ':'))) for t in M.listed_tools())
        self.assertLessEqual(size, LIST_BYTES_MAX, size)

    def test_one_expect_spelling_and_no_shared_options(self):
        for tool in M.listed_tools():
            props = tool['inputSchema']['properties']
            self.assertFalse(set(props) & M.HIDDEN_SPELLINGS, tool['name'])
            self.assertFalse(set(props) & M.ALL_TOOLS_OPTIONS, tool['name'])
        names = {t['name']: t['inputSchema']['properties'] for t in M.listed_tools()}
        for tool in ('tap_label', 'tap', 'type', 'swipe', 'key', 'back'):
            self.assertIn('expect', names[tool], tool)

    def test_instructions_say_the_options_once(self):
        for word in ('device', 'verbose', 'independent', 'force', 'expect'):
            self.assertIn(word, M.CORE_INSTRUCTIONS)

    def test_full_list_hides_the_flat_spellings_too(self):
        saved = M.TOOLS_MODE
        M.TOOLS_MODE = 'all'
        try:
            for tool in M.listed_tools():
                self.assertFalse(set(tool['inputSchema']['properties']) & M.HIDDEN_SPELLINGS, tool['name'])
        finally:
            M.TOOLS_MODE = saved


class OldSpellingsStillWork(unittest.TestCase):
    def test_object_and_flat_make_the_same_command(self):
        cases = {'tap_label': {'label': 'Go'}, 'tap': {'x': 1, 'y': 2}, 'type': {'text': 'hi'}, 'swipe': {'x1': 1, 'y1': 2, 'x2': 3, 'y2': 4},
                 'key': {'name': 'return'}, 'back': {}}
        for tool, base in cases.items():
            new = M.argv_for(tool, dict(base, expect={'visible': ['A'], 'gone': ['B'], 'contains': True, 'timeout': 4, 'step': 's'}))
            old = M.argv_for(tool, dict(base, expect_visible=['A'], expect_gone=['B'], expect_contains=True, expect_timeout=4, step='s'))
            self.assertEqual(sorted(map(str, new)), sorted(map(str, old)), tool)
            self.assertIn('--expect-visible=A', new)

    def test_unknown_expect_field_says_the_fields(self):
        with self.assertRaises(ValueError) as e:
            M.argv_for('tap', {'x': 1, 'y': 2, 'expect': {'visibel': ['A']}})
        self.assertIn('visible, gone, contains, navigated, change, timeout, step', str(e.exception))

    def test_hidden_options_are_still_accepted(self):
        argv = M.argv_for('key', {'name': 'return', 'count': 2, 'no_wait': True, 'strict': True})
        self.assertIn('--no-wait', argv)
        self.assertIn('--strict', argv)


if __name__ == '__main__':
    unittest.main()


class EveryHiddenSpellingStillWorks(unittest.TestCase):
    """root's review of #954: hiding a spelling while keeping `additionalProperties: false` made a validating client refuse it. The listing no longer says
    false, and every spelling the listing hides is passed through the real call path here (with a stand-in CLI) and reaches the CLI as before"""

    MINIMAL = {'tap_label': {'label': 'Go'}, 'tap': {'x': 1, 'y': 2}, 'type': {'text': 'hi'}, 'swipe': {'x1': 1, 'y1': 2, 'x2': 3, 'y2': 4},
               'key': {'name': 'return'}, 'back': {}, 'wait_for': {'label': 'Go'}, 'wait_stable': {}, 'status': {}, 'look': {}, 'logs': {}, 'cli': {'argv': ['status']},
               'up': {'app': 'X'}, 'down': {}, 'add': {'source': '/x'}, 'help': {}, 'do': {'steps': [{'tool': 'tap', 'arguments': {'x': 1, 'y': 2}}]},
               'control': {'action': 'status'}}
    SAMPLES = {'string': 'x', 'boolean': True, 'integer': 3, 'number': 2, 'array': ['a'], 'object': {}}

    def sample(self, spec, key=''):
        if key == 'secrets_file':   # the one path the tool checks on disk: a real private file
            import tempfile
            fd, path = tempfile.mkstemp(prefix='fl-secrets-')
            os.write(fd, b'{}')
            os.close(fd)
            os.chmod(path, 0o600)
            self.addCleanup(os.unlink, path)
            return path
        if key in M.PATH_ARGS or key in ('metro_url', 'metro'):
            return 'http://127.0.0.1:8081' if key.startswith('metro') else '/tmp/x'
        kind = spec.get('type')
        kind = kind[0] if isinstance(kind, list) else kind
        if spec.get('enum'):
            return spec['enum'][0]
        return self.SAMPLES.get(kind, 'x')

    def run_call(self, name, args):
        seen = []

        def fake_cli(argv, binary=False, timeout=1800):
            seen.append([str(x) for x in argv])
            return 0, json.dumps({'ok': True}), ''

        with mock.patch.object(M, 'cli', fake_cli), mock.patch.object(M, 'run_steps', lambda pre, steps: {'ok': True}), \
                mock.patch.object(M, 'then_look', lambda *a, **k: {'content': [{'type': 'text', 'text': json.dumps({'ok': True})}]}):
            result = M._call_tool(name, dict(args))
        return result, seen

    def test_the_listing_is_open_to_what_it_hides(self):
        for tool in M.listed_tools():
            self.assertNotEqual(tool['inputSchema'].get('additionalProperties'), False, tool['name'])
        saved = M.TOOLS_MODE
        M.TOOLS_MODE = 'all'
        try:
            for tool in M.listed_tools():
                self.assertNotEqual(tool['inputSchema'].get('additionalProperties'), False, tool['name'])
        finally:
            M.TOOLS_MODE = saved

    def test_every_hidden_key_is_accepted_and_changes_nothing_it_should_not(self):
        full = {n: s for n, _d, s in M.TOOLS}
        checked = 0
        for tool in M.listed_tools():
            name = tool['name']
            hidden = [k for k in full[name]['properties'] if k not in tool['inputSchema']['properties']]
            base = dict(self.MINIMAL.get(name, {}))
            if name not in self.MINIMAL and full[name].get('required'):
                continue
            _ok, plain = self.run_call(name, base)
            for key in hidden:
                if (name, key) in (('up', 'secret_env'), ('up', 'secret_arg')):   # only meaningful beside secrets_file: the tool says so (its own tests cover the pair)
                    continue
                args = dict(base, **{key: self.sample(full[name]['properties'][key], key)})
                result, seen = self.run_call(name, args)
                text = result['content'][0]['text'] if isinstance(result, dict) else ''
                self.assertNotIn('"error":"usage"', text, '%s.%s refused: %s' % (name, key, text[:200]))
                self.assertFalse(result.get('isError') and 'usage' in text, (name, key))
                checked += 1
                if key in M.HIDDEN_SPELLINGS or key in ('no_wait', 'strict', 'hold', 'down', 'up', 'timeline', 'appear_within', 'fail_if', 'ignore_alerts', 'still_for', 'count'):
                    self.assertNotEqual(seen, plain, '%s.%s did not reach the CLI' % (name, key))
        self.assertGreater(checked, 60)

    def test_the_flat_expect_spellings_equal_the_object(self):
        for name in ('tap_label', 'tap', 'type', 'swipe', 'key', 'back'):
            flat = {'expect_visible': ['A'], 'expect_gone': ['B'], 'expect_contains': True, 'expect_navigated': True, 'expect_change': True, 'expect_timeout': 4, 'step': 's'}
            obj = {'expect': {'visible': ['A'], 'gone': ['B'], 'contains': True, 'navigated': True, 'change': True, 'timeout': 4, 'step': 's'}}
            _a, one = self.run_call(name, dict(self.MINIMAL[name], **flat))
            _b, two = self.run_call(name, dict(self.MINIMAL[name], **obj))
            self.assertEqual(sorted(map(tuple, one)), sorted(map(tuple, two)), name)
