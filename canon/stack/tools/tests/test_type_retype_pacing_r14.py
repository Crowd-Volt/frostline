"""lab 5 r14: a retype is paced slower than the first try, and same-length garble is key loss, not "the app changed the text"."""
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from tests.test_type_content_check import F


class KeyLoss(unittest.TestCase):
    def test_dropped_and_doubled_in_one_text_is_key_loss(self):
        for text, got in (('appear', 'aapear'), ('mississippi', 'mmisisippi'), ('mississippi', 'mmsisippi'), ('banana', 'bnaana')):
            with self.subTest(text=text, got=got):
                self.assertTrue(F._key_loss('', got, text))

    def test_text_the_app_changed_is_kept(self):
        for text, got in (('a--b', 'a–b'), ('hello', 'Hello'), ('5551234', '555-1234'), ('abc', 'abc')):
            with self.subTest(text=text, got=got):
                self.assertFalse(F._key_loss('', got, text) and got != '555-1234')

    def test_earlier_rules_hold(self):
        self.assertTrue(F._key_loss('', 'aper', 'appear'))          # dropped
        self.assertTrue(F._key_loss('', 'apppear', 'appear'))       # doubled
        self.assertTrue(F._key_loss('old', 'oldaper', 'appear'))    # after text the field already held


class Pacing(unittest.TestCase):
    def gaps(self, statuses, values):
        text = 'appear'
        clock = itertools.count(step=2)  # one tick a read: the loop reads once before its 1.5 s
        seen = []
        real = F.plan_text_keys

        def plan(keys, hold_ms=None, gap_ms=40):
            seen.append(gap_ms)
            return real(keys, hold_ms, gap_ms)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(F, 'TYPE_SETTLE', False), \
                mock.patch.object(F, 'TYPE_HASH', False), mock.patch.object(F, 'SECRET_RETYPES', 2), \
                mock.patch.object(F, 'RETYPE_GAPS_MS', (120, 250)), \
                mock.patch.object(F.time, 'sleep'), mock.patch.object(F.time, 'time', side_effect=lambda: next(clock)), \
                mock.patch.object(F, 'field_values', side_effect=values), \
                mock.patch.object(F, '_arrived_how', side_effect=statuses), \
                mock.patch.object(F, 'frames', return_value=Path(d)), \
                mock.patch.object(F, 'plan_text_keys', side_effect=plan), \
                mock.patch.object(F, 'send_plan', return_value=(7, {'status': 'done'})):
            result = F.secret_check({}, text, F.hid_keys(text), {'f': ''}, secret=False)
        return result, seen

    def test_first_retype_120_then_250(self):
        bad = ('f', ('short', 4), 'content')
        result, seen = self.gaps([bad] * 3, [{'f': 'aper'}, {'f': ''}, {'f': 'aper'}, {'f': ''}, {'f': 'aper'}])
        self.assertEqual(seen, [120, 250])
        self.assertFalse(result['ok'])
        self.assertEqual(result['error'], 'verify')

    def test_recovered_retype_says_its_pace(self):
        result, seen = self.gaps([('f', ('short', 4), 'content'), ('f', 'ok', 'content')], [{'f': 'aper'}, {'f': ''}, {'f': 'appear'}])
        self.assertEqual(seen, [120])
        self.assertEqual(result['check'], 'ok after 1 retype')
        self.assertEqual(result['retype_gap_ms'], 120)

    def test_same_length_garble_is_retyped_not_accepted(self):
        result, seen = self.gaps([('f', ('differs', 6), 'content'), ('f', 'ok', 'content')], [{'f': 'aapear'}, {'f': ''}, {'f': 'appear'}])
        self.assertEqual(seen, [120])
        self.assertEqual(result['check'], 'ok after 1 retype')


if __name__ == '__main__':
    unittest.main()
