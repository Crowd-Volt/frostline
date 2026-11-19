import json
import unittest
from unittest.mock import patch

import test_mcp_lean

mcp = test_mcp_lean.mcp


class Lifecycle(unittest.TestCase):
    def display(self, tool, record, **args):
        return json.loads(mcp.shape_result(tool, args, json.dumps(record), 0))

    def test_shared_box_apps_defaults_to_the_authenticated_callers_own(self):
        rows = [{'name': 'alice/One', 'owner': 'alice'}, {'name': 'bob/Two', 'owner': 'bob'}, {'name': 'Shared', 'owner': None}]
        record = {'ok': True, 'apps': rows}
        with patch.object(mcp, 'app_owner', return_value='alice', create=True):
            self.assertEqual(self.display('apps', record)['apps'], rows[:1])
            self.assertEqual(self.display('apps', record, all=True)['apps'], rows)
        with patch.object(mcp, 'app_owner', return_value=None, create=True):
            self.assertEqual(self.display('apps', record)['apps'], rows)

    def test_specific_help_drops_only_the_repeated_global_information(self):
        global_fields = {'global_flags': {}, 'units': {}, 'exit_codes': {}}
        record = dict(global_fields, ok=True, verbs=[{'name': 'up', 'args': [{'name': 'app'}]}])
        text = mcp.help_for_mcp({'verb': 'up'}, json.dumps(record))
        self.assertLessEqual(len(text.encode('utf-8')), 800)
        lean = json.loads(text)
        self.assertFalse(global_fields.keys() & lean.keys())
        self.assertEqual(lean['verbs'][0]['mcp']['tool'], 'up')
        full = json.loads(mcp.help_for_mcp({'verb': 'up', 'verbose': True}, json.dumps(record)))
        self.assertTrue(global_fields.keys() <= full.keys())

    def test_orphaned_status_explains_cleanup_in_tool_form(self):
        record = {'ok': True, 'state': 'orphaned', 'session': 'stale'}
        shaped = self.display('status', record)
        self.assertIn('supervisor', shaped['stale'])
        self.assertEqual(shaped['next'], {'tool': 'down', 'arguments': {}})
        self.assertNotIn('stale', self.display('status', dict(record, state='ended')))
