import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from tests.test_flow_maestro import F, M


class FlowRedaction(unittest.TestCase):
    def test_unicode_short_quote_secrets_preserve_structure(self):
        runner = F._FlowRun(lambda cmd: None, M.Env({'A': 'sëcret', 'B': '42', 'C': '"\\'}))
        row = {'42': ['sëcret 42 "\\', 42, None]}
        self.assertEqual(runner.red(row), {'<redacted>': ['<redacted> <redacted> <redacted>', '<redacted>', None]})

    def test_parse_error_and_metadata_paths_redacted(self):
        a = argparse.Namespace(env_file=[], env=['X=sëcret', 'N=42'], file='sëcret42.yaml', app_id=None, dry_run=True)
        with mock.patch.object(F, 'flow_load', side_effect=F.FlowSpecError('bad sëcret42')):
            with self.assertRaises(F.Fail) as caught:
                F.cmd_flow(a)
        self.assertNotIn('sëcret', caught.exception.message)
        self.assertNotIn('42', json.dumps(caught.exception.extra))
        header = {'_stats': {'files': ['sëcret42'], 'commands': {}}, '_alias': 'sëcret42', 'name': 'sëcret42'}
        with mock.patch.object(F, 'flow_load', return_value=(header, [])):
            self.assertNotIn('sëcret', json.dumps(F.cmd_flow(a), ensure_ascii=False))

    def test_complete_report_redacted_before_write(self):
        with tempfile.TemporaryDirectory() as d:
            a = argparse.Namespace(env_file=[], env=['X=sëcret', 'N=42'], file='sëcret42.yaml', app_id=None,
                                   dry_run=False, output=d)
            header = {'_stats': {'files': ['sëcret42'], 'commands': {}}, '_alias': 'sëcret42',
                      'name': 'sëcret42', 'appId': 'sëcret42'}
            with mock.patch.object(F, 'flow_load', return_value=(header, [])), \
                    mock.patch.object(F, 'read_session', return_value={}), \
                    mock.patch.object(F, 'live_session', return_value={}):
                report = F.cmd_flow(a)
            self.assertNotIn('sëcret', (Path(d) / 'report.json').read_text())
            self.assertNotIn('42', json.dumps(report))
