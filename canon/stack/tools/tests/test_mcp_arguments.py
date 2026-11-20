"""tooling lane round 25 (eval contract suite T4): a tool call with an argument its schema does not list, or with the wrong kind of
value, is refused as `usage` and names the argument; a call the schema allows is not.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_arguments.py"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
from _scratch import scratch_dir   # noqa: E402
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-mcparg-'))   # frostline_mcp reads its state paths at import: whoever imports it first sets them
import frostline_mcp as M   # noqa: E402


def refusal(name, args):
    with mock.patch.object(M, 'cli', side_effect=AssertionError('a refused call must not reach the CLI')):
        r = M._call_tool(name, args)
    return r['isError'], json.loads(r['content'][0]['text'])


class Arguments(unittest.TestCase):
    def test_an_unknown_argument_is_a_usage_error_naming_it(self):
        is_error, body = refusal('tap', {'x': 100, 'y': 200, 'no_such_argument_fl': 1})
        self.assertTrue(is_error)
        self.assertEqual((body['ok'], body['error']), (False, 'usage'))
        self.assertIn('no_such_argument_fl', body['message'])
        self.assertEqual(body['next']['tool'], 'help')

    def test_a_misspelled_option_names_the_one_meant(self):
        _, body = refusal('tap_label', {'label': 'Sign in', 'contians': True})
        self.assertIn("did you mean 'contains'", body['message'])

    def test_a_wrong_kind_is_a_usage_error(self):
        for name, args in (('devices', {'all': {'wrong': 'type'}}), ('status', {'details': {'wrong': 'type'}}),
                           ('tap', {'x': 'left', 'y': 2}), ('tap_label', {'label': 5})):
            is_error, body = refusal(name, args)
            self.assertTrue(is_error, (name, args))
            self.assertEqual(body['error'], 'usage', (name, args))
            self.assertIn(name, body['message'])

    def test_arguments_the_schema_allows_pass_the_check(self):
        self.assertIsNone(M.argument_problem('tap', {'x': 100, 'y': '200'}))        # the server reads "200" as 200
        self.assertIsNone(M.argument_problem('tap', {'x': 1.0, 'y': 2, 'device': 'd1', 'verbose': True, 'independent': True}))
        self.assertIsNone(M.argument_problem('status', {'details': True}))
        self.assertIsNone(M.argument_problem('wait_for', {'label': 'General', 'timeout': '5s'}))   # number or string

    def test_the_member_tools_are_checked_too(self):
        import importlib.util   # a private copy: the module reads its state paths when it is imported, and another test imports it with its own
        spec = importlib.util.spec_from_file_location('frostline_mcp_member_r25', HERE / 'frostline_mcp_member.py')
        MM = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(MM)
        for tool, args in (('push_file', {'app': 'Hello', 'source': '/x', 'verbose': {'wrong': 'type'}}), ('add', {'source': '/x', 'nope': 1}),
                           ('up', {'app': 'Hello', 'minutes': {'a': 1}})):
            out = MM.member_call(tool, args, None, lambda argv: self.fail('a refused call must not run'))
            self.assertEqual((out['ok'], out['error']), (False, 'usage'), tool)

    def call(self, params):
        sent = []
        with mock.patch.object(M, 'reply', side_effect=lambda mid, result=None, error=None: sent.append((mid, result, error))), \
                mock.patch.object(M, 'cli', return_value=(0, json.dumps({'ok': True}), '')):
            M.handle({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/call', 'params': params})
        return sent[-1]

    def test_protocol_fields_beside_the_arguments_pass_through(self):
        # what the clients send (2026-07-28 spec, basic page; Claude Code 2.1.327 MEASURED with a stub server: params._meta carries
        # "progressToken" and "claudecode/toolUseId"), and what the spec adds on a retry: inputResponses and requestState
        meta = {'progressToken': 2, 'claudecode/toolUseId': 'toolu_x', 'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                'io.modelcontextprotocol/clientCapabilities': {}, 'traceparent': '00-0af7651916cd43dd8448eb211c80319c-00f067aa0ba902b7-01'}
        for extra in ({'_meta': meta}, {'_meta': meta, 'inputResponses': {}, 'requestState': 'opaque'}):
            mid, result, error = self.call(dict({'name': 'status', 'arguments': {'details': True}}, **extra))
            self.assertIsNone(error, extra)
            self.assertFalse(result.get('isError'), result)
        mid, result, error = self.call({'name': 'status', '_meta': meta})   # no arguments at all
        self.assertIsNone(error)
        self.assertFalse(result.get('isError'), result)

    def test_a_protocol_field_inside_the_arguments_is_refused_with_where_it_goes(self):
        for key in ('_meta', 'requestState'):
            mid, result, error = self.call({'name': 'status', 'arguments': {key: {}}})
            body = json.loads(result['content'][0]['text'])
            self.assertTrue(result['isError'])
            self.assertEqual(body['error'], 'usage')
            self.assertIn('beside "arguments"', body['message'])

    def test_arguments_that_are_not_an_object_are_the_specs_invalid_params(self):
        for bad in ([1], 'x', 3):
            mid, result, error = self.call({'name': 'status', 'arguments': bad})
            self.assertEqual((mid, result, error['code']), (7, None, -32602))
            self.assertIn("'arguments' must be an object", error['message'])

    def test_the_queue_refuses_arguments_that_are_not_an_object(self):
        sent = []
        calls = M.Calls(lambda name, args: {'content': []}, lambda mid, result=None, error=None: sent.append((mid, result, error)), None)
        try:
            calls.admit([{'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call', 'params': {'name': 'status', 'arguments': [1]}}])
        finally:
            calls.close()
        self.assertEqual([(m, r, e['code']) for m, r, e in sent], [(9, None, -32602)])

    def test_every_tools_example_passes_the_check(self):
        for name, example in M.EXAMPLES.items():
            self.assertIsNone(M.argument_problem(name, example), name)

    def test_every_listed_argument_alone_passes_the_check(self):
        # the hidden core-list fields too: the check is against the full schema, not the shorter list the core mode shows
        for name, _, schema in M.TOOLS:
            for key, spec in schema['properties'].items():
                kind = spec.get('type')
                kind = kind[0] if isinstance(kind, list) else kind
                sample = {'string': 'x', 'integer': 1, 'number': 1.5, 'boolean': True, 'array': [], 'object': {}}.get(kind, 'x')
                if 'enum' in spec:
                    sample = spec['enum'][0]
                self.assertIsNone(M.argument_problem(name, {key: sample}), (name, key))


if __name__ == '__main__':
    unittest.main()
