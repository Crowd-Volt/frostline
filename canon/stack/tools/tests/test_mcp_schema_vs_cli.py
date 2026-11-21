"""tooling lane round 6 (DOGFOOD-3 F2): every option an MCP tool's schema lists must give a command line the CLI's own parser
takes. `tap_label {strict}` and `type {no_wait}` were listed and refused ("unrecognized arguments: --strict").
Each tool is called once with its example and once more per listed option; every command line the server would run is
parsed by frostline.py's parser.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_schema_vs_cli.py"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
import frostline as F         # noqa: E402
import frostline_mcp as M     # noqa: E402

PARSER = F.parser()
# values to try for a property, by its JSON type: the first that the server and the parser both take counts
STRINGS = ('x', '1', '1s', '0,0,10,10', 'General', 'return', 'up', 'VAR=A')
# an option that only means something beside another one
WITH = {'secret_env': ('secrets_file',), 'secret_arg': ('secrets_file',)}
# an option that replaces another one of the example
INSTEAD = {'yaml': ('file',), 'recipe': ('file',), 'ref': ('x', 'y'), 'locate': ('x', 'y')}
# verbs frostline.py answers before its parser runs (`frostline help ...`): their command line is not the parser's to judge
BEFORE_PARSER = ('help',)
# tools that answer from the server itself and run no command
NO_COMMAND = {'skill', 'view_url'}


def candidates(name, sch, tmp):
    if name == 'ref':
        return ['@e1~s42']
    if name == 'changed_since':
        return ['a' * 64]
    if name in ('secrets_file', 'sign_in_env'):
        # r27: the sign-in flow's env file goes through the same 0600 private-file rule as a secrets file
        return [tmp['secrets']]
    if name == 'same_path':
        return [[tmp['dir']]]
    if name in ('file', 'path', 'out', 'app') or name.endswith(('_file', '_path', '_dir')):
        return [tmp['file'], tmp['dir']] + list(STRINGS)
    if 'enum' in sch:
        return list(sch['enum'])
    t = sch.get('type')
    t = t[0] if isinstance(t, list) else t
    if t == 'boolean':
        return [True]
    if t in ('number', 'integer'):
        return [1, 2, 100]
    if t == 'array':
        return [[x] for x in candidates(name, sch.get('items') or {'type': 'string'}, tmp)]
    if t == 'object':
        return [{'A': 'b'}, {}]
    return list(STRINGS) + [tmp['file']]


class SchemaVsParser(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        (d / 'secrets.json').write_text('{"A": "b"}')
        os.chmod(d / 'secrets.json', 0o600)
        (d / 'f.yaml').write_text('appId: x\n---\n- launchApp\n')
        self.tmp = {'secrets': str(d / 'secrets.json'), 'file': str(d / 'f.yaml'), 'dir': str(d)}
        self.patches = [mock.patch.object(M, 'STATE', d / 'agent'), mock.patch.object(M, 'STATE_ROOT', d)]
        (d / 'agent').mkdir()
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def lines_of(self, name, args):
        """the command lines the server runs for one tool call, or None when the server refused the arguments itself"""
        ran = []

        def cli(argv, binary=False, timeout=0):
            ran.append([str(x) for x in argv])
            if argv[-3:] == ['help', 'first-hour', '--json']:
                return 0, '{"ok": true, "steps": []}', ''
            return (0, b'', '{"ok": true}') if binary else (0, '{"ok": true}', '')
        with mock.patch.object(M, 'cli', cli):
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    r = M.call_tool(name, dict(args))
            except Exception as e:   # noqa: BLE001 - the server's own refusal of this sample
                return None, repr(e)
        if not ran and isinstance(r, dict) and r.get('isError'):
            return None, json.dumps(r)[:200]
        return ran, None

    def parses(self, argv):
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                PARSER.parse_args(F.H.strip_global_flags(argv)[0])
            return None
        except SystemExit as e:
            if e.code in (0, None):   # --help
                return None
            return (err.getvalue().strip().splitlines() or ['exit %s' % e.code])[-1][-160:]

    def check(self, name, args):
        ran, refused = self.lines_of(name, args)
        if ran is None:
            return 'the server refused it: %s' % refused
        for argv in ran:
            if argv[:1] == list(BEFORE_PARSER):
                continue
            why = self.parses(argv)
            if why:
                return '%s -> %s' % (' '.join(argv)[:160], why)
        return None

    def test_every_listed_option_of_every_tool_reaches_the_parser(self):
        bad, tried = [], 0
        for name, _desc, schema in M.TOOLS:
            if name in NO_COMMAND:
                continue
            props = schema.get('properties') or {}
            base = dict(M.EXAMPLES.get(name) or {})
            for k in schema.get('required') or ():
                if k not in base:
                    base[k] = candidates(k, props[k], self.tmp)[0]
            why = self.check(name, base)
            tried += 1
            if why:
                bad.append('%s (its own example %s): %s' % (name, json.dumps(base), why))
                continue
            for k, sch in props.items():
                # This continuation uses server memory and invokes no CLI parser.
                if k in base or k == 'device' or (name, k) == ('logs', 'page'):
                    continue
                extra = {w: candidates(w, props[w], self.tmp)[0] for w in WITH.get(k, ()) if w in props}
                last = None
                for v in candidates(k, sch, self.tmp):
                    last = self.check(name, dict({b: x for b, x in base.items() if b not in INSTEAD.get(k, ())}, **extra, **{k: v}))
                    tried += 1
                    if last is None:
                        break
                if last is not None:
                    bad.append('%s {%s}: %s' % (name, k, last))
        self.assertGreater(tried, 150)
        self.assertEqual(bad, [], '\n' + '\n'.join(bad))

    def test_the_two_that_were_refused(self):
        for name, args in (('tap_label', {'label': 'General', 'strict': True}), ('tap_label', {'label': '--strict', 'no_wait': True}),
                           ('type', {'text': 'hello', 'strict': True, 'no_wait': True})):
            argv = [str(x) for x in M.argv_for(name, args)]
            ns = vars(PARSER.parse_args(argv))
            self.assertEqual((ns['strict'], ns['no_wait']), (bool(args.get('strict')), bool(args.get('no_wait'))), argv)
        self.assertEqual(vars(PARSER.parse_args(M.argv_for('tap_label', {'label': '--strict', 'no_wait': True})))['label'], '--strict')

    def test_every_tool_has_a_device_option_or_runs_no_command(self):
        for name, _desc, schema in M.TOOLS:
            if name not in NO_COMMAND and 'device' in (schema.get('properties') or {}):
                ran, refused = self.lines_of(name, dict(M.EXAMPLES.get(name) or {}, device='d7'))
                if ran:
                    self.assertTrue(all(a[:2] == ['--device', 'd7'] or '--device' in a for a in ran), (name, ran))


if __name__ == '__main__':
    unittest.main()
