import json
import unittest
from unittest.mock import patch

import test_mcp_lean

mcp = test_mcp_lean.mcp
PNG = 'iVBORw0KGgo='


class Look(unittest.TestCase):
    def call(self, rows, **args):
        frame = dict(test_mcp_lean.RECORDS['look'], labels=rows, labels_total=len(rows),
                     path='/box/current.png', png_b64=PNG)
        with patch.object(mcp, 'cli', return_value=(0, json.dumps(frame), '')), patch.object(mcp, 'caller', return_value=None):
            return mcp.call_tool('look', args)['content']

    def test_text_default_has_labels_and_a_picture_path(self):
        labels = [{'label': label} for label in ('General', 'Display & Brightness', 'Accessibility')]
        content = self.call(labels)
        self.assertEqual([block['type'] for block in content], ['text'])
        record = json.loads(content[0]['text'])
        self.assertEqual(record['labels'], labels)
        self.assertIs(record['changed_vs_last'], True)
        self.assertEqual(record['path'], '/box/current.png')
        self.assertNotIn('png_b64', record)
        self.assertLessEqual(len(content[0]['text'].encode()), 308)

    def test_picture_on_request_or_when_labels_are_sparse(self):
        labels = [{'label': text} for text in ('General', 'Display & Brightness', 'Accessibility')]
        for rows, args in ((labels, {'image': True}), (labels, {'native': True}), (labels[:2], {}), ([], {'labels': 0})):
            with self.subTest(rows=rows, args=args):
                content = self.call(rows, **args)
                self.assertEqual(content[0], {'type': 'image', 'data': PNG, 'mimeType': 'image/png'})
                self.assertIn('path', json.loads(content[1]['text']))

    def test_failure_is_returned_as_a_tool_error(self):
        result = '{"ok":false,"error":"gone","message":"no framebuffer"}'
        with patch.object(mcp, 'cli', return_value=(5, result, '')):
            actual = mcp.call_tool('look', {})
        self.assertTrue(actual['isError'])
        record = json.loads(actual['content'][0]['text'])
        self.assertEqual(record.pop('next'), {'tool': 'status', 'arguments': {}})
        self.assertEqual(record, json.loads(result))
