import argparse
import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from tests.test_flow_maestro import F, M


class QuoteAndOverlap(unittest.TestCase):
    def test_quote_context_in_when_and_point_diagnostics(self):
        secret = "DECOY'key-7781"
        env = M.Env({'S': secret})
        runner = F._FlowRun(lambda cmd: None, env)
        with mock.patch.object(F, 'get_tree', return_value={'nodes': []}), \
                mock.patch.object(F, 'FLOW_WHEN_S', 0):
            ok, why = F._flow_when({}, {'visible': {'text': 'say "${S}"'}}, env, runner.scope())
        self.assertFalse(ok)
        self.assertIn('<redacted>', why)
        self.assertNotIn('DECOY', why)
        with mock.patch.object(F, 'live_session', return_value={}):
            with self.assertRaises(F._FlowStop):
                runner.step({'n': 1, 'cmd': 'tapOn', 'arg': {'point': '"${S}'}}, env, '')
        self.assertIn('<redacted>', runner.rows[0]['error'])
        self.assertNotIn('DECOY', runner.rows[0]['error'])

    def test_both_repr_quote_styles_and_backslashes(self):
        secret = "DECOY'key\\tail"
        escaped = secret.replace('\\', '\\\\').replace("'", "\\'")
        self.assertEqual(M.redact(escaped, [secret]), '<redacted>')

    def test_overlapping_secret_spans_are_merged(self):
        self.assertEqual(M.redact('token=DECOYabcd1234WXYZtail!', ['DECOYabcd1234', '1234WXYZtail']),
                         'token=<redacted>!')
        self.assertEqual(M.redact('aaaaa', ['aaa']), '<redacted>')


class SecretTyping(unittest.TestCase):
    def test_flow_secret_uses_private_hid_without_queries(self):
        secret = 'Decoy-password-42'
        runner = F._FlowRun(lambda cmd: None, M.Env({'S': secret}))
        with tempfile.TemporaryDirectory() as d:
            fr = Path(d)
            session = {'frames': str(fr)}
            with mock.patch.object(F, 'live_session', return_value=session), \
                    mock.patch.object(F, 'frames', return_value=fr), \
                    mock.patch.object(F, 'send_plan', return_value=(7, {'status': 'done'})) as send, \
                    mock.patch.object(F, 'field_values') as fields, mock.patch.object(F, 'text_cmd') as text:
                runner.step({'n': 1, 'cmd': 'inputText', 'arg': 'prefix-${S}'}, M.Env({'S': secret}), '')
            self.assertTrue(send.call_args.kwargs['sensitive'])
            fields.assert_not_called()
            text.assert_not_called()
            self.assertEqual(runner.rows[0]['status'], 'passed')

    def test_flow_secret_plan_removed_on_timeout(self):
        secret = 'Decoy-password-42'
        runner = F._FlowRun(lambda cmd: None, M.Env({'S': secret}))
        real_send = F.send_plan
        with tempfile.TemporaryDirectory() as d:
            fr = Path(d)
            def no_time(s, steps, **kw):
                kw.update(timeout=0, retry=False)
                return real_send(s, steps, **kw)
            with mock.patch.object(F, 'live_session', return_value={'context': 1}), \
                    mock.patch.object(F, 'frames', return_value=fr), \
                    mock.patch.object(F, 'Flock', return_value=contextlib.nullcontext()), \
                    mock.patch.object(F, 'counter_get', return_value=0), mock.patch.object(F, 'counter_set'), \
                    mock.patch.object(F, 'counter_path', return_value=fr/'context'), \
                    mock.patch.object(F, 'app_pid', return_value=1), mock.patch.object(F, 'stall_request'), \
                    mock.patch.object(F, 'send_plan', side_effect=no_time):
                with self.assertRaises(F._FlowStop):
                    runner.step({'n': 1, 'cmd': 'inputText', 'arg': '${S}'}, M.Env({'S': secret}), '')
            self.assertFalse(list(fr.glob('frostline-input-plan-*')))
            self.assertFalse(list(fr.glob('frostline-text-*')))

    def test_public_flow_typing_keeps_verification(self):
        runner = F._FlowRun(lambda cmd: None, M.Env({'S': 'private'}))
        with mock.patch.object(F, 'live_session', return_value={}), \
                mock.patch.object(F, 'cmd_type', return_value={'ok': True}) as typed:
            runner.step({'n': 1, 'cmd': 'inputText', 'arg': 'public'}, M.Env({'S': 'private'}), '')
        self.assertFalse(typed.call_args.args[0].secret)
        self.assertTrue(typed.call_args.args[0].verify)
