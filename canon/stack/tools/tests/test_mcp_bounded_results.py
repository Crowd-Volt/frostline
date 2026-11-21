import json
import unittest
from unittest.mock import patch

import test_mcp_lean

mcp = test_mcp_lean.mcp


def text(result):
    return json.loads(result['content'][-1]['text'])


class BoundedResults(unittest.TestCase):
    def test_unchanged_hash_returns_the_verdict_and_a_next_call(self):
        record = {'ok': True, 'content_sha256': 'a' * 64, 'png_b64': 'abcd', 'labels': []}
        with patch.object(mcp, 'cli', return_value=(0, json.dumps(record), '')), patch.object(mcp, 'look_path') as path:
            result = mcp.call_tool('look', {'changed_since': 'a' * 64})
        self.assertEqual(text(result), {'ok': True, 'changed': False, 'next': {'tool': 'help', 'arguments': {'verb': 'do'}}})
        self.assertLessEqual(len(result['content'][-1]['text'].encode()), 80)
        path.assert_not_called()

    def test_log_pages_keep_the_real_cursor_and_every_line(self):
        lines = ['line %d %s' % (index, 'é"' * 400) for index in range(6)]
        lines.append('final ' + '字' * 4000)
        original = {'ok': True, 'source': 'native', 'lines': lines, 'cursor': 24780, 'count': len(lines)}
        reply = dict(original, read_source={'run': 'run-1', 'session': 'sid-1'})

        def answer(argv, timeout=None):   # each later page is first re-authorized with the hidden _read-run probe
            return (0, '{"ok":true}', '') if '_read-run' in argv else (0, json.dumps(reply), '')
        with patch.object(mcp, 'cli', side_effect=answer) as cli:
            result = mcp.call_tool('logs', {'source': 'native', 'device': 'd2'})
            reconstructed, partial = [], ''
            pages = 0
            while True:
                pages += 1
                self.assertLess(pages, 25)
                self.assertLessEqual(len(result['content'][0]['text'].encode()), 4096)
                record = text(result)
                self.assertEqual(record['cursor'], original['cursor'])
                for line in record['lines']:
                    if isinstance(line, dict) and 'fragment' in line:
                        partial += line['fragment']
                        if not line['continued']:
                            reconstructed.append(partial)
                            partial = ''
                    else:
                        reconstructed.append(line)
                if 'more' not in record:
                    self.assertEqual(record['next'], {'tool': 'look', 'arguments': {'device': 'd2'}})
                    break
                self.assertEqual(record['next'], {'tool': 'logs', 'arguments': {'device': 'd2', 'page': record['more']}})
                wrong = mcp.call_tool('logs', {'device': 'other', 'page': record['more']})
                self.assertTrue(wrong['isError'])
                result = mcp.call_tool('logs', {'device': 'd2', 'page': record['more']})
            self.assertEqual(reconstructed, lines)
            reads = [c.args[0] for c in cli.call_args_list if '_read-run' not in c.args[0]]
            self.assertEqual(len(reads), 1)   # the log itself is read once; every further page only re-checks the grant
            self.assertEqual(len(cli.call_args_list) - 1, pages - 1)

    def test_dj_expectation_prose_is_accompanied_by_a_callable_next(self):
        # DJ requested a navigation check but got a prose-only recovery on an unmet expectation.
        result = {'isError': True, 'content': [{'type': 'image', 'data': 'abcd', 'mimeType': 'image/png'},
                                            {'type': 'text', 'text': json.dumps({
                                                'ok': False, 'error': 'expectation',
                                                'next': 'open the screenshot named in this error'})}]}
        record = text(mcp.finish_tool_result('tap_label', {'device': 'd2'}, result))
        self.assertEqual(record['next'], {'tool': 'look', 'arguments': {'device': 'd2'}})
        self.assertIn('screenshot', record['next_note'])
        self.assertEqual(result['content'][0]['type'], 'image')

    def test_early_refusal_and_plain_stderr_get_next_calls(self):
        unknown = mcp.call_tool('not-a-tool', {})
        self.assertEqual(text(unknown)['next'], {'tool': 'help', 'arguments': {}})
        with patch.object(mcp, 'cli', return_value=(1, '', 'observer unavailable')):
            refused = mcp.call_tool('tap_label', {'label': 'DJ', 'device': 'd2'})
        self.assertEqual(refused['content'][0]['text'], 'observer unavailable')
        self.assertEqual(text(refused)['next'], {'tool': 'look', 'arguments': {'device': 'd2'}})

    def test_schema_for_all_budget_fixtures(self):
        kinds = {'boolean': bool, 'number': (float, int), 'object': dict, 'string': str, 'array': list, 'null': type(None)}
        for name, fixture in test_mcp_lean.RECORDS.items():
            with self.subTest(tool=name):
                result = text(mcp.call_tool('help', {'verb': name, 'schema': True}))
                schema = result['schema']
                record = json.loads(test_mcp_lean.shaped(name, fixture))
                self.assertTrue(set(schema['required']) <= set(record))
                for key, spec in schema['properties'].items():
                    if key in record:
                        expected = spec['type'] if isinstance(spec['type'], list) else [spec['type']]
                        self.assertTrue(any(isinstance(record[key], kinds[kind]) for kind in expected), (name, key))
