"""lab 4 L4-0175: `type`'s check compares a secure field's text by the observer's keyed hash, not only its bullet count."""
import hashlib
import hmac
import os
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-typecheck-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402

KEY = '00112233445566778899' + 'aabbccddeeff'   # joined at run time
DOT = F.SECURE_DOT


def masked(text, key=KEY, n=None):
    v = F.Masked(DOT * (len(text) if n is None else n))
    v.vh = hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()[:16]
    return v


class ContentCheck(unittest.TestCase):
    def test_value_hash_is_truncated_hmac(self):
        self.assertEqual(F.value_hash(KEY, 'Fl-abc'), hmac.new(KEY.encode(), b'Fl-abc', hashlib.sha256).hexdigest()[:16])

    def test_secure_same_text_ok_by_hash(self):
        self.assertEqual(F._arrived_how({}, {('a', 3): masked('Fl-secret')}, 'Fl-secret', KEY), (('a', 3), 'ok', 'hash'))

    def test_secure_right_length_wrong_text_differs(self):
        # canon4.31's 4-device miss: the right number of bullets, other characters
        i, st, how = F._arrived_how({}, {('a', 3): masked('Fl-sEcret')}, 'Fl-secret', KEY)
        self.assertEqual((i, st, how), (('a', 3), ('differs', 9), 'hash'))

    def test_secure_doubled_key_is_long(self):
        self.assertEqual(F._arrived_how({}, {('a', 3): masked('Fl-secrett')}, 'Fl-secret', KEY)[1], ('long', 10))

    def test_no_hash_falls_back_to_length(self):
        v = DOT * 9   # an observer without L4-0175 (or no key): bullets only
        self.assertEqual(F._arrived_how({}, {('a', 3): v}, 'Fl-secret', KEY), (('a', 3), 'ok', 'length'))
        self.assertEqual(F._arrived_how({}, {('a', 3): masked('Fl-sEcret')}, 'Fl-secret', None)[1:], ('ok', 'length'))

    def test_secure_field_with_earlier_text_counts_only(self):
        before = {('a', 3): DOT * 2}
        after = {('a', 3): masked('xyFl-secret')}
        self.assertEqual(F._arrived_how(before, after, 'Fl-secret', KEY)[1:], ('ok', 'length'))

    def test_plain_field_compares_text(self):
        self.assertEqual(F._arrived_how({}, {('a', 1): 'hello'}, 'hello')[1:], ('ok', 'content'))
        self.assertEqual(F._arrived_how({}, {('a', 1): 'hellp'}, 'hello')[1:], (('differs', 5), 'content'))

    def test_masked_compares_as_bullets(self):
        before = {('a', 3): DOT * 9}
        self.assertEqual([i for i in {('a', 3): masked('Fl-secret')} if {('a', 3): masked('Fl-secret')}[i] != before.get(i)], [])

    def test_arrived_keeps_its_two_value_shape(self):
        self.assertEqual(F._arrived({}, {('a', 3): masked('Fl-secret')}, 'Fl-secret', KEY), (('a', 3), 'ok'))

    def test_hashed_read_wins_over_its_accessibility_twin(self):
        # L4-0176: a web view's DOM node (hashed) and its AX twin (bullets only) both changed
        after = {('a', 5): DOT * 9, ('a', 9): masked('Fl-secret')}
        self.assertEqual(F._arrived_how({}, after, 'Fl-secret', KEY), (('a', 9), 'ok', 'hash'))

    def test_web_field_gets_the_hosted_deadline(self):
        web = F.Masked('abc')
        web.web = True
        self.assertEqual(F._settle_deadline(('a', 3), 10, 'abc'), 1.5)
        if F.TYPE_SETTLE:
            self.assertGreater(F._settle_deadline(('a', 3), 10, web), 1.5)
            self.assertEqual(F._settle_deadline(('a', 3), 10, web), F._settle_deadline(('h', 7, 3), 10))
        self.assertTrue(F._async_field(('h', 7, 3)))
        self.assertFalse(F._async_field(('a', 3), 'abc'))


class FocusWait(unittest.TestCase):
    """L4-0177: the text path asks again while no field has focus, then types once"""
    def _run(self, statuses, wait):
        calls = []

        def fake_text_cmd(s, verb, argument='', timeout=10.0, forget=False):
            calls.append(verb)
            return {'status': statuses[min(len(calls) - 1, len(statuses) - 1)]}
        saved = (F.text_cmd, F.live_session, F.TYPE_FOCUS_WAIT_S)
        F.text_cmd, F.live_session, F.TYPE_FOCUS_WAIT_S = fake_text_cmd, (lambda: {}), wait
        try:
            a = type('A', (), {'text': 'http://x:1', 'secret': False, 'via': 'text', 'verify': False})()
            try:
                return F.cmd_type(a), calls
            except F.Fail as e:
                return {'ok': False, 'error': e.kind}, calls
        finally:
            F.text_cmd, F.live_session, F.TYPE_FOCUS_WAIT_S = saved

    def test_focus_arrives(self):
        out, calls = self._run(['no-first-responder', 'no-first-responder', 'ok'], 3)
        self.assertTrue(out['ok'])
        self.assertEqual(calls, ['type'] * 3)
        self.assertIn('focus_wait_s', out)

    def test_never_focused_gives_up(self):
        out, calls = self._run(['no-first-responder'], 0.6)
        self.assertEqual(out, {'ok': False, 'error': 'no-effect'})
        self.assertLessEqual(len(calls), 5)

    def test_typed_first_time_no_wait(self):
        out, calls = self._run(['ok'], 3)
        self.assertTrue(out['ok'])
        self.assertEqual(len(calls), 1)
        self.assertNotIn('focus_wait_s', out)


if __name__ == '__main__':
    unittest.main()
