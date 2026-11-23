import contextlib
import io
import json
import os
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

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
        self.assertEqual(keys, {op: set(fields.split()) for op, fields in run.ARG_KEYS.items()})
        self.assertEqual(run.typescript_declaration(), generate.render(manifest))

    def test_cli_and_mcp_return_the_same_declaration(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(client.run_as_caller(['run', '--types'], False, True), 0)
        self.assertEqual(output.getvalue(), run.typescript_declaration())
        with patch.object(mcp, 'reply') as reply:
            mcp.handle({'id': 1, 'method': 'resources/list'})
            resources = reply.call_args.args[1]['resources']
            self.assertEqual(len(resources), 1)
            mcp.handle({'id': 2, 'method': 'resources/read', 'params': {'uri': resources[0]['uri']}})
            content = reply.call_args.args[1]['contents'][0]
            self.assertEqual(content['text'], output.getvalue())
