import unittest
import subprocess
import tempfile
from pathlib import Path
from unittest import mock
from test_flow_maestro import F, M


class VisibleLabels(unittest.TestCase):
    def test_labels_are_redacted_before_repr_quote_and_control_escaping(self):
        secret = "DECOY'key\t7781"
        runner = F._FlowRun(lambda cmd: None, M.Env({'S': secret}))
        label = 'say "' + secret + '"'
        with mock.patch.object(F, 'live_session', return_value={}), \
                mock.patch.object(F, 'flow_find', return_value=(None, [{}])), \
                mock.patch.object(F, 'compact', return_value=[{'label': label}]):
            with self.assertRaises(F._FlowStop):
                runner.step({'n': 1, 'cmd': 'tapOn', 'arg': {'text': 'missing'}}, M.Env({'S': secret}), '')
        error = runner.rows[0]['error']
        self.assertIn('<redacted>', error)
        self.assertNotIn('DECOY', error)
        self.assertNotIn('7781', error)
