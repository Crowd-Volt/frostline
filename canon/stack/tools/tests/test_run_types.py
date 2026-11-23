import contextlib
import io
import json
import os
import sys
from pathlib import Path
import unittest

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))

import frostline_client as client
import frostline_mcp as mcp
import frostline_run as run
import generate_fl_types as generate


class RunTypes(unittest.TestCase):
    def test_diagnostic_declarations_have_typed_arguments_and_replies(self) -> None:
        declaration = run.typescript_declaration()
        for call in (
            'open_url: { args: { url: string; wait?: number }; reply:',
            'net_probe: { args: { url: string; timeout?: number }; reply:',
            'logs: { args: { source?: FrostlineLogSource; tail?: number; grep?: string; since_last?: boolean }; reply: FrostlineLogs',
            'autopsy: { args: Record<string, never>; reply: FrostlineAutopsy',
            'assert_clean(options?: { check_logs?: boolean })',
        ):
            with self.subTest(call=call):
                self.assertIn(call, declaration)

    def test_checked_in_declaration_matches_broker_and_manifest(self):
        manifest = json.loads(Path(run.__file__).with_name('verbs.json').read_text())
        calls = manifest['code_mode']['calls']
        keys = {op: {key.removesuffix('?') for variant in spec['args'] for key in variant} for op, spec in calls.items()}
        if manifest['code_mode'].get('routes'):
            keys['verb'] = {'name', 'args'}
            self.assertIn('readonly verb: <K extends FrostlineVerbName>', run.typescript_declaration())
        keys['watch'].remove('during')
        keys['watch'].add('action')
        keys['artifacts'] = {'action', 'id', 'cursor', 'limit', 'range'}
        self.assertEqual(keys, {op: set(fields.split()) for op, fields in run.ARG_KEYS.items()})
        self.assertEqual(run.typescript_declaration(), generate.render(manifest))

    def test_cli_and_mcp_return_the_same_declaration(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(client.run_as_caller(['run', '--types'], False, True), 0)
        self.assertEqual(output.getvalue(), run.typescript_declaration())

        resources = mcp.request({'id': 1, 'method': 'resources/list'})['result']['resources']
        self.assertEqual([resource['uri'] for resource in resources], ['frostline://run/fl.d.ts', 'frostline://artifacts'])
        answer = mcp.request({'id': 2, 'method': 'resources/read', 'params': {'uri': resources[0]['uri']}})
        self.assertEqual(answer['result']['contents'][0]['text'], output.getvalue())
