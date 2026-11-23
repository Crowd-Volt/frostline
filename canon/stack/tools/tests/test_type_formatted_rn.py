"""flow-speed r1/r2: a formatting field that lost keys is key loss (it was "the app changed the text"), a React Native text input is
typed at CONTROLLED_KEY_GAP_MS from the first key, a gap a retype needed is kept for the next fill of that RN class in the same session and
generation, and the per-key echo accepts a formatted echo of the typed letters and digits. r2 (review of #1200): only under the
formatting policy (letters and digits typed, formatting characters only), never over a secure verdict, never across sessions."""
import unittest
from unittest import mock
from tests.test_type_content_check import F

A, B = ('/f/a', '11'), ('/f/b', '22')


class FormattedLoss(unittest.TestCase):
    def test_formatted_phone_with_lost_digits_is_key_loss(self):
        for got in ('(205) 01', '(205', '205-01', '(205) 012-345'):
            with self.subTest(got=got):
                self.assertTrue(F._key_loss('', got, '2050123456'))

    def test_formatted_phone_with_every_digit_is_the_apps_change(self):
        for got in ('(205) 012-3456', '205-012-3456', '205 012 3456', '+1 (205) 012-3456'[3:]):
            with self.subTest(got=got):
                self.assertFalse(F._key_loss('', got, '2050123456'))

    def test_a_wrong_digit_in_a_formatted_field_is_a_key_error(self):
        self.assertTrue(F._key_loss('', '(205) 012-3457', '2050123456'))

    def test_typed_punctuation_is_never_dropped_by_the_comparison(self):
        # review of #1200 P1: "12" for "1.2" and "ab.com" for "a@b.com" are lost keys (as on base)
        self.assertTrue(F._key_loss('', '12', '1.2'))
        self.assertTrue(F._key_loss('', 'ab.com', 'a@b.com'))

    def test_changes_that_keep_letters_are_not_loss(self):
        for text, got in (('a--b', 'a–b'), ('hello', 'Hello'), ('5551234', '555-1234')):
            with self.subTest(text=text, got=got):
                self.assertFalse(F._key_loss('', got, text))

    def test_native_autocorrect_is_accepted(self):
        self.assertFalse(F._key_loss('', 'hello', 'gello'))

    def test_hyphenated_autocorrect_does_not_retype(self):
        before = {('a', 1): ''}
        with mock.patch.object(F, 'TYPE_SETTLE', False), mock.patch.object(F.time, 'sleep'), \
                mock.patch.object(F.time, 'time', side_effect=range(30)), \
                mock.patch.object(F, 'field_values', return_value={('a', 1): 'well-being'}), \
                mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
                mock.patch.object(F, 'forget_files'):
            result = F.secret_check({'frames': '/unused'}, 'wellbeign', F.hid_keys('wellbeign'), before, secret=False)
        self.assertEqual(result['check'], 'ok: the app changed the text (10 characters arrived)')
        send.assert_not_called()

    def test_policy(self):
        self.assertEqual(F._format_verdict('(205) 0', '2050'), 'same')
        self.assertIsNone(F._format_verdict('205_0', '2050'))     # '_' is not formatting
        self.assertIsNone(F._format_verdict('1.2', '1.2'))        # the caller typed punctuation
        with mock.patch.object(F, 'CONTROLLED_PACE_ON', False):
            self.assertIsNone(F._format_verdict('(205) 0', '2050'))

    def test_alnum_projection(self):
        self.assertEqual(F._alnum('(205) 01-A'), '20501a')


class FirstGap(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(F, 'LEARNED_KEY_GAP_MS', {})
        p.start()
        self.addCleanup(p.stop)

    def test_rn_inputs_are_paced(self):
        self.assertEqual(F.first_key_gap('RCTUITextField', scope=A), F.CONTROLLED_KEY_GAP_MS)
        self.assertEqual(F.first_key_gap('RCTUITextView'), F.CONTROLLED_KEY_GAP_MS)
        self.assertGreaterEqual(F.CONTROLLED_KEY_GAP_MS, 120)

    def test_other_fields_keep_40_ms(self):
        for cls in ('UITextField', 'UISearchBarTextField', None, ''):
            with self.subTest(cls=cls):
                self.assertEqual(F.first_key_gap(cls, scope=A), 40)

    def test_learned_gap_stays_in_its_session_and_class(self):
        # review of #1200 P2: a second session starts at the RN pace, not at the first one's learned gap
        F.learn_key_gap('RCTUITextField', A, 250)
        self.assertEqual(F.first_key_gap('RCTUITextField', scope=A), 250)
        self.assertEqual(F.first_key_gap('RCTUITextField', scope=B), F.CONTROLLED_KEY_GAP_MS)
        self.assertEqual(F.first_key_gap('RCTUITextView', scope=A), F.CONTROLLED_KEY_GAP_MS)

    def test_nothing_else_is_learned(self):
        for cls, scope, secret in (('UITextField', A, False), (None, A, False), ('RCTUITextField', None, False),
                                   ('RCTUITextField', A, True)):
            F.learn_key_gap(cls, scope, 250, secret=secret)
        self.assertEqual(F.LEARNED_KEY_GAP_MS, {})
        self.assertEqual(F.first_key_gap(None, scope=A), 40)   # a secret input (no class) keeps 40 ms

    def test_gaps_are_capped(self):
        F.learn_key_gap('RCTUITextField', A, 5000)
        self.assertEqual(F.first_key_gap('RCTUITextField', scope=A), F.KEY_GAP_CAP_MS)
        with mock.patch.object(F, 'CONTROLLED_KEY_GAP_MS', 9000):
            self.assertEqual(F.first_key_gap('RCTUITextField'), F.KEY_GAP_CAP_MS)

    def test_configured_retype_gap_is_capped_in_plans_and_result(self):
        before = {'f': ''}
        with mock.patch.object(F, 'RETYPE_GAPS_MS', (5000, 6000)), \
                mock.patch.object(F, 'TYPE_SETTLE', False), mock.patch.object(F.time, 'sleep'), \
                mock.patch.object(F.time, 'time', side_effect=range(20)), \
                mock.patch.object(F, 'field_values', side_effect=[{'f': '2'}, before, {'f': '2'}, before, {'f': '20'}]), \
                mock.patch.object(F, 'plan_keys', return_value=b'backspace') as clear, \
                mock.patch.object(F, 'plan_text_keys', return_value=b'retype') as retype, \
                mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})), \
                mock.patch.object(F, 'forget_files'):
            result = F.secret_check({'frames': '/unused'}, '20', F.hid_keys('20'), before, secret=False)
        self.assertEqual(result['retype_gap_ms'], F.KEY_GAP_CAP_MS)
        for plans in (clear, retype):
            self.assertEqual([call.kwargs['gap_ms'] for call in plans.call_args_list], [F.KEY_GAP_CAP_MS] * 2)

    def test_kill_switch_bypasses_pace_and_learning(self):
        with mock.patch.object(F, 'CONTROLLED_KEY_GAP_MS', 40), mock.patch.object(F, 'CONTROLLED_PACE_ON', False):
            F.learn_key_gap('RCTUITextField', A, 250)
            self.assertEqual(F.first_key_gap('RCTUITextField', scope=A), 40)
        self.assertEqual(F.LEARNED_KEY_GAP_MS, {})


class FormattedEcho(unittest.TestCase):
    T = '2050123456'

    def test_formatted_prefix_confirms(self):
        self.assertEqual(F._formatted_echo({'f': ''}, {'f': '(2'}, '2', self.T), 'f')
        self.assertEqual(F._formatted_echo({'f': ''}, {'f': '(205) 0'}, '2050', self.T), 'f')

    def test_lost_or_extra_digit_does_not_confirm(self):
        self.assertIsNone(F._formatted_echo({'f': ''}, {'f': '(20'}, '205', self.T))
        self.assertIsNone(F._formatted_echo({'f': ''}, {'f': '(2055'}, '205', self.T))

    def test_exact_echo_in_another_field_does_not_confirm_a_formatted_key(self):
        a, b = ('a', 1), ('a', 2)
        before = {a: '', b: ''}
        with mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
                mock.patch.object(F, 'field_values', side_effect=lambda *args:
                                  {a: '(2)', b: '20' if send.call_count == 2 else ''}), \
                mock.patch.object(F.time, 'sleep'), mock.patch.object(F.time, 'monotonic', side_effect=range(40)):
            result = F.type_echo({}, '20', F.hid_keys('20'), before)
        self.assertFalse(result['ok'])
        self.assertEqual(result['confirmed_chars'], 1)

    def test_formatting_alone_or_unchanged_never_confirms(self):
        self.assertIsNone(F._formatted_echo({'f': ''}, {'f': '('}, '(', '('))
        self.assertIsNone(F._formatted_echo({'f': '(2'}, {'f': '(2'}, '2', self.T))

    def test_typed_punctuation_is_not_confirmed_by_an_old_digit(self):
        # review of #1200 P1: the "1" seen for key one must not confirm key two of "1."
        self.assertIsNone(F._formatted_echo({'f': ''}, {'f': '1'}, '1.', '1.'))

    def test_secure_verdict_stands(self):
        # review of #1200 P1: a short secure value and an unrelated plain node showing "(12"
        self.assertIsNone(F._formatted_echo({'s': '', 'p': ''}, {'s': F.SECURE_DOT, 'p': '(12'}, '12', '12'))

    def test_only_the_confirmed_field(self):
        self.assertIsNone(F._formatted_echo({'f': '', 'g': ''}, {'f': '(2', 'g': '(20'}, '20', self.T, field='f'))
        self.assertIsNone(F._formatted_echo({'f': '', 'g': ''}, {'g': '(20', 'h': '(2 0'}, '20', self.T, field='f'))   # two candidates
        self.assertEqual(F._formatted_echo({'f': '', 'g': ''}, {'f': '(20', 'g': 'x'}, '20', self.T, field='f'), 'f')

    def test_reformatting_the_starting_digit_does_not_echo_a_key(self):
        with mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
                mock.patch.object(F, 'field_values', side_effect=lambda *a: {'f': '(2)' if send.call_count == 1 else '(20)'}), \
                mock.patch.object(F.time, 'sleep'), mock.patch.object(F.time, 'monotonic', side_effect=range(40)):
            result = F.type_echo({}, '20', F.hid_keys('20'), {'f': '2'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['confirmed_chars'], 0)
        send.assert_called_once()

    def test_formatted_echo_confirms_only_a_fresh_suffix(self):
        self.assertEqual(F._formatted_echo({'f': '(2)'}, {'f': '(220)'}, '20', '20'), 'f')

    def test_type_echo_secure_mismatch_fails(self):
        k, p = ('h', 1, 1), ('h', 2, 1)
        before = {k: '', p: ''}
        values = [{k: F.SECURE_DOT, p: '('}] + [{k: F.SECURE_DOT, p: '(12'}] * 4
        clock = iter([0, 0.1, 0.2, 0.3, 20, 21, 22, 23])
        with mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})), \
                mock.patch.object(F, 'field_values', side_effect=values), mock.patch.object(F.time, 'sleep'), \
                mock.patch.object(F.time, 'monotonic', side_effect=lambda: next(clock)):
            r = F.type_echo({}, '12', F.hid_keys('12'), before)
        self.assertFalse(r['ok'])
        self.assertEqual(r['confirmed_chars'], 1)


class SecretPace(unittest.TestCase):
    """flow-speed r2 (MEASURED board1): DemoApp's ${PHONE} is a flow secret; a secret had no responder class and was typed
    at 40 ms, so the RN pace never applied to the phone field. A secret is typed with no query (review 8): the flow's hint."""
    def run_secret(self, hint):
        import argparse
        sent = {}

        def plan(keys, gap_ms=40):
            sent['gap'] = gap_ms
            return []
        ns = argparse.Namespace(text=None, via=None, secret=True, verify=False, check=False, responder_hint=hint)
        query = mock.Mock(side_effect=AssertionError('no query while typing a secret'))
        with mock.patch.object(F, 'live_session', lambda *a, **k: {'frames': '/nonexistent'}), \
                mock.patch.object(F, 'text_cmd', query), mock.patch.object(F, 'plan_text_keys', plan), \
                mock.patch.object(F, 'send_plan', lambda *a, **k: (1, {'status': 'done'})), \
                mock.patch.object(F, 'forget_files', lambda *a, **k: None), \
                mock.patch.object(F, 'frames', lambda s: '/nonexistent'), mock.patch.object(F, 'LEARNED_KEY_GAP_MS', {}):
            out = F._type_text(ns, secret_text='2025550101')
        query.assert_not_called()
        self.assertEqual(F.LEARNED_KEY_GAP_MS, {})
        return sent['gap'], out

    def test_secret_into_an_rn_field_is_paced(self):
        gap, out = self.run_secret('RCTUITextField')
        self.assertEqual(gap, F.CONTROLLED_KEY_GAP_MS)
        self.assertNotIn('2025550101', repr(out))

    def test_secret_elsewhere_or_unknown_keeps_40_ms(self):
        for hint in ('UITextField', None, ''):
            with self.subTest(hint=hint):
                self.assertEqual(self.run_secret(hint)[0], 40)

    def test_kill_switch(self):
        with mock.patch.object(F, 'CONTROLLED_PACE_ON', False), mock.patch.object(F, 'CONTROLLED_KEY_GAP_MS', 40):
            self.assertEqual(self.run_secret('RCTUITextField')[0], 40)

    def test_flow_remembers_the_text_input_it_tapped(self):
        state = {}
        F._note_field_cls({'element': {'cls': 'RCTUITextField'}}, state)
        F._note_field_cls({'element': {'cls': 'UILabel'}}, state)   # "Select All" in the edit menu
        F._note_field_cls({'erased': 1}, state)
        self.assertEqual(state['_field_cls'], 'RCTUITextField')


if __name__ == '__main__':
    unittest.main()
