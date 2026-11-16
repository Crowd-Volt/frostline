import json
import unicodedata
import unittest
from unittest import mock
from tests.test_flow_maestro import F, M


class RedactionVariants(unittest.TestCase):
    def test_escaped_and_normalized_forms(self):
        secret = 'décoy"\\\nＡ'
        forms = {unicodedata.normalize(form, secret) for form in ('NFC', 'NFD', 'NFKC', 'NFKD')}
        for value in list(forms):
            forms.update((json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1]))
        for value in forms:
            self.assertEqual(M.redact(value, [secret]), '<redacted>')

    def test_dict_keys_and_numeric_values(self):
        self.assertEqual(M.redact_values({'42': [42, 42.0, '42'], 'safe': 7}, ['42']),
                         {'<redacted>': ['<redacted>']*3, 'safe': 7})

    def test_selector_and_typing_step_errors_do_not_leak(self):
        secret = 'décoy"pa\\ss'
        session = {'frames': '/decoy', 'variant': ''}
        with mock.patch.object(F, 'live_session', return_value=session), \
                mock.patch.object(F, 'read_session', return_value={}), \
                mock.patch.object(F, 'get_tree', return_value={'nodes': []}), \
                mock.patch.object(F, 'FLOW_LOOKUP_S', 0), \
                mock.patch.object(F, 'cmd_type', side_effect=lambda a, **kw: dict(ok=False, text=kw.get('secret_text', a.text))):
            for cmd, arg in [('assertVisible', {'text': '${S}'}), ('tapOn', {'text': '${S}'}),
                             ('copyTextFrom', {'text': '${S}'}), ('swipe', {'from': {'text': '${S}'}, 'direction': 'UP'}),
                             ('scrollUntilVisible', {'element': {'text': '${S}'}, 'timeout': 0}), ('inputText', '${S}')]:
                runner = F._FlowRun(lambda cmd: None, M.Env({'S': secret}))
                with self.assertRaises(F._FlowStop):
                    runner.step({'n': 1, 'cmd': cmd, 'arg': arg}, M.Env({'S': secret}), '')
                error = runner.rows[0]['error']
                for form in (secret, json.dumps(secret)[1:-1], repr(secret)[1:-1]):
                    self.assertNotIn(form, error)
                self.assertIn('<redacted>', error)

    def test_redaction_precedes_error_truncation(self):
        secret = 'Z' * 270 + 'decoy-tail-0123456789'
        runner = F._FlowRun(lambda cmd: None, M.Env({'S': secret}))
        with mock.patch.object(F, 'live_session', return_value={}), \
                mock.patch.object(F, 'cmd_type', side_effect=lambda a, **kw: dict(ok=False, via='text', text=kw.get('secret_text', a.text), error='not-typed')):
            with self.assertRaises(F._FlowStop):
                runner.step({'n': 1, 'cmd': 'inputText', 'arg': '${S}'}, M.Env({'S': secret}), '')
        error = runner.rows[0]['error']
        self.assertIn('<redacted>', error)
        self.assertNotIn(secret[:14], error)
