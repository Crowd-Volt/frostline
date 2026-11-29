import itertools
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from tests.test_type_content_check import F


class Retype(unittest.TestCase):
    def exercise(self, secret, recovered):
        text = 'xyz'
        values = [{'f': 'xy'}, {'f': ''}, {'f': text}] if recovered else [
            {'f': 'xy'}, {'f': ''}, {'f': 'xy'}, {'f': ''}, {'f': 'xy'}]
        statuses = [('f', ('short', 2), 'len'), ('f', 'ok', 'len')] if recovered else [
            ('f', ('short', 2), 'len')] * 3
        clock = itertools.count(step=2)  # one tick a read: the loop reads once before its 1.5 s
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(F, 'TYPE_SETTLE', False), \
                mock.patch.object(F, 'TYPE_HASH', False), mock.patch.object(F, 'SECRET_RETYPES', 2), \
                mock.patch.object(F.time, 'sleep'), mock.patch.object(F.time, 'time', side_effect=lambda: next(clock)), \
                mock.patch.object(F, 'field_values', side_effect=values), \
                mock.patch.object(F, '_arrived_how', side_effect=statuses), \
                mock.patch.object(F, 'frames', return_value=Path(d)), \
                mock.patch.object(F, 'send_plan', return_value=(7, {'status': 'done'})) as sent:
            result = F.secret_check({}, text, F.hid_keys(text), {'f': ''}, secret=secret)
        retypes = [call for call in sent.call_args_list if 'sensitive' in call.kwargs]
        self.assertEqual(len(retypes), 1 if recovered else 2)
        self.assertTrue(all(call.kwargs['sensitive'] == secret for call in retypes))
        self.assertEqual(sent.call_count, 2 if recovered else 4)  # clear + retype
        return result

    def test_plain_and_secret_retype_can_recover(self):
        for secret in (False, True):
            with self.subTest(secret=secret):
                self.assertEqual(self.exercise(secret, True)['check'], 'ok after 1 retype')

    def test_plain_and_secret_retype_stop_at_retry_limit(self):
        for secret in (False, True):
            with self.subTest(secret=secret):
                result = self.exercise(secret, False)
                self.assertFalse(result['ok'])
                self.assertIn('after 2 retypes', result['check'])
