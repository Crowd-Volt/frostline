import contextlib
import io
import json
import os
import sys
from pathlib import Path
import unittest
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))

import frostline_client as client
import frostline_code_mode as code  # noqa: E402
import frostline_mcp as mcp
import frostline_run as run
import generate_fl_types as generate


class RunTypes(unittest.TestCase):
    def test_diagnostic_declarations_have_typed_arguments_and_replies(self) -> None:
        declaration = run.typescript_declaration()
        for call in (
            'openUrl(options: { url: string; wait?: number }): FrostlineOpenUrl',
            'probe(options: { url: string; timeout?: number }): FrostlineProbe',
            'logs(options?: { source?: "js" | "native" | "app-stdout"; tail?: number; grep?: string; sinceLast?: boolean }): FrostlineLogs',
            'autopsy(): FrostlineAutopsy',
            'assert_clean(options?: { check_logs?: boolean; timeout?: number })',
        ):
            with self.subTest(call=call):
                self.assertIn(call, declaration)

    def test_checked_in_declaration_matches_broker_and_manifest(self):
        manifest = json.loads(Path(run.__file__).with_name('verbs.json').read_text())
        self.assertNotIn('verb', run.GUEST_OPS)
        for unwanted in ('FrostlineVerbs', 'pos: [arg1', 'tap-label', 'ui-tree', 'd.' + 'verb', '_supervise'):
            self.assertNotIn(unwanted, run.typescript_declaration())
        self.assertEqual(run.typescript_declaration(), generate.render(manifest))

    def test_network_tape_discovery_tracks_kit_capabilities(self) -> None:
        with mock.patch.object(code, 'kit_capabilities', return_value=(), create=True):
            self.assertNotIn('record(options:', run.typescript_declaration())
            self.assertNotIn('d.net.record', code.execute_description())
            self.assertEqual([x['path'] for x in code.search({'namespace': 'net'})['items']], ['d.net.probe'])
        with mock.patch.object(code, 'kit_capabilities', return_value=('network-tape',), create=True):
            self.assertIn('record(options:', run.typescript_declaration())
            self.assertIn('d.net (4)', code.execute_description())
            self.assertEqual(len(code.search({'namespace': 'net'})['items']), 4)

    def test_advanced_methods_remain_in_their_namespaces(self) -> None:
        docs = run.typescript_declaration()
        self.assertIn('// Advanced\n  /** Check whether the frame', docs)
        self.assertIn('// Advanced\n  /** Remove a named app-data snapshot', docs)

    def test_cli_and_mcp_return_the_same_declaration(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(client.run_as_caller(['run', '--types'], False, True), 0)
        self.assertEqual(output.getvalue(), run.typescript_declaration())

        resources = mcp.request({'id': 1, 'method': 'resources/list'})['result']['resources']
        self.assertEqual([resource['uri'] for resource in resources], ['frostline://run/fl.d.ts', 'frostline://artifacts'])
        answer = mcp.request({'id': 2, 'method': 'resources/read', 'params': {'uri': resources[0]['uri']}})
        self.assertEqual(answer['result']['contents'][0]['text'], output.getvalue())
