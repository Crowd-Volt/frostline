"""L4-0163: delayed echoes advance once; uncertain input is never replayed."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_keys_hold import F

class Echo(unittest.TestCase):
    def test_delayed_secure_echo(self):
        k = ('h', 42, 1)
        values = [{k: 'Password'}, {k: '•'}, {k: '•'}, {k: '••'}]
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', side_effect=values), patch.object(F.time, 'sleep'):
            r = F.type_echo({}, 'Ab', F.hid_keys('Ab'), {k: 'Password'})
        self.assertTrue(r['ok'])
        self.assertEqual(send.call_count, 2)
        self.assertEqual(r['confirmed_chars'], 2)
        self.assertTrue(all(c.kwargs == {'retry': False, 'sensitive': True} for c in send.call_args_list))

    def test_completion_can_replace_its_suffix_as_typing_continues(self) -> None:
        field = ('a', 1)
        values = [{field: 'a'}, {field: 'ab.example'}, {field: 'abc.example'}]
        keys = F.hid_keys('abc')
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', side_effect=values), \
             patch.object(F, 'plan_text_keys', side_effect=list):
            result = F.type_echo({}, 'abc', keys, {})
        self.assertTrue(result['ok'])
        self.assertEqual([call.args[1] for call in send.call_args_list], [[key] for key in keys])

    def test_completion_can_leave_the_caret_at_the_end(self) -> None:
        field = ('a', 1)
        values = [{field: 'a.example'}, {field: 'a.exampleb'}, {field: 'a.examplebc'}]
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', side_effect=values):
            result = F.type_echo({}, 'abc', F.hid_keys('abc'), {})
        self.assertTrue(result['ok'])
        self.assertEqual(send.call_count, 3)

    def test_an_unchanged_completion_cannot_confirm_the_next_key(self) -> None:
        field = ('a', 1)
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', return_value={field: 'abc.example'}), \
             patch.object(F.time, 'sleep'), patch.object(F.time, 'monotonic', side_effect=range(40)):
            result = F.type_echo({}, 'ab', F.hid_keys('ab'), {})
        self.assertFalse(result['ok'])
        self.assertEqual(result['confirmed_chars'], 1)
        self.assertEqual(send.call_count, 2)

    def test_repeated_key_echo_does_not_count_as_completion(self) -> None:
        field = ('a', 1)
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', return_value={field: 'aa'}), \
             patch.object(F.time, 'sleep'), patch.object(F.time, 'monotonic', side_effect=range(40)):
            result = F.type_echo({}, 'a', F.hid_keys('a'), {})
        self.assertFalse(result['ok'])
        send.assert_called_once()

    def test_full_completion_does_not_send_the_completed_keys(self) -> None:
        field = ('a', 1)
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', return_value={field: 'abc'}):
            result = F.type_echo({}, 'abc', F.hid_keys('abc'), {})
        self.assertTrue(result['ok'])
        self.assertEqual(result['confirmed_chars'], 3)
        send.assert_called_once()

    def test_mid_field_expansion_matches_the_observed_utf16_caret(self) -> None:
        field = ('a', 1)
        before = {field: '😀tail'}
        values = [{field: '😀a.newtail'}, {field: '😀ab.newtail'}]
        carets = [{'status': 'ok', 'length': 11, 'caret': 3},
                  {'status': 'ok', 'length': 12, 'caret': 4}]
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', side_effect=values), \
             patch.object(F, 'get_tree', return_value={'caps': ['caret']}), \
             patch.object(F, 'text_cmd', side_effect=carets):
            result = F.type_echo({'frames': '/test'}, 'ab', F.hid_keys('ab'), before)
        self.assertTrue(result['ok'])
        self.assertEqual(send.call_count, 2)

    def test_restore_a_drifted_caret_before_sending_the_next_key(self) -> None:
        field = ('a', 1)
        events = []

        def send(*args: object, **kwargs: object) -> tuple[int, dict]:
            events.append('key')
            return 1, {'status': 'done'}

        def observe(_session: dict, verb: str, argument: str = '', **kwargs: object) -> dict:
            self.assertEqual(verb, 'caret')
            events.append(argument or 'read')
            if argument == 'end':
                return {'status': 'ok', 'moved': True}
            return {'status': 'ok', 'length': 1, 'caret': 0, 'selected': 0}

        with patch.object(F, 'send_plan', side_effect=send), \
             patch.object(F, 'field_values', side_effect=[{field: 'a'}, {field: 'ab'}]), \
             patch.object(F, 'get_tree', return_value={'caps': ['caret']}), \
             patch.object(F.TS, 'settled', side_effect=lambda read, **kwargs: read()), \
             patch.object(F, 'text_cmd', side_effect=observe):
            result = F.type_echo({'frames': '/test'}, 'ab', F.hid_keys('ab'), {})
        self.assertTrue(result['ok'])
        self.assertEqual(events, ['key', 'read', 'end', 'key'])

    def test_extra_secure_bullets_are_not_expansion(self) -> None:
        field = ('a', 1)
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', return_value={field: '••'}), \
             patch.object(F.time, 'sleep'), patch.object(F.time, 'monotonic', side_effect=range(40)):
            result = F.type_echo({}, 'a', F.hid_keys('a'), {field: 'Password'})
        self.assertFalse(result['ok'])
        send.assert_called_once()

    def test_native_tree_can_reindex_after_edit(self):
        values = [{('a', 10): 'A'}, {('a', 11): 'Ab'}]
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})), \
             patch.object(F, 'field_values', side_effect=values):
            self.assertTrue(F.type_echo({}, 'Ab', F.hid_keys('Ab'), {})['ok'])

    def test_observer_retries_only_explicit_no_insertion(self):
        with patch.object(F, 'text_cmd', side_effect=[{'status': 'no-first-responder'}, {'status': 'ok'}]) as cmd, \
             patch.object(F.time, 'sleep'):
            self.assertEqual(F.type_observer({}, 'text')['status'], 'ok')
            self.assertEqual(cmd.call_count, 2)
        with patch.object(F, 'text_cmd', side_effect=F.Fail('timeout', 'no result')) as cmd:
            with self.assertRaises(F.Fail): F.type_observer({}, 'text')
            self.assertEqual(cmd.call_count, 1)

    def test_exact_echo_precedes_unrelated_secure_change(self):
        password,email=('h',42,0),('h',42,1)
        before={password:'Password',email:'Email'}
        after={password:'••••',email:'f'}
        self.assertEqual(F._arrived(before,after,'f'),(email,'ok'))
        self.assertEqual(F._arrived({password:'Password'},{password:'••••'},'x'),(password,('long',4)))

    def test_echo_scope_preserves_terminals_and_single_device(self):
        with patch.dict(F.os.environ, {'FROSTLINE_TYPE_ECHO':'0'}), \
             patch.object(F,'live_sessions',return_value=[('a',{}),('b',{})]):
            self.assertFalse(F.type_echo_enabled({('a',1):'terminal cell'},False))
            self.assertTrue(F.type_echo_enabled({('a',1):'Password'},True))
            self.assertTrue(F.type_echo_enabled({('h',42,1):'Email'},False))
        with patch.dict(F.os.environ, {'FROSTLINE_TYPE_ECHO':'0'}), \
             patch.object(F,'live_sessions',return_value=[('a',{}),('b',{'internal':True})]):
            self.assertFalse(F.type_echo_enabled({('a',1):'Password'},True))

    def test_opaque_fallback_does_not_replay_prefix(self):
        keys=F.hid_keys('abc')
        with patch.object(F,'send_plan',return_value=(1,{'status':'done'})) as send, \
             patch.object(F,'plan_text_keys',side_effect=lambda k:list(k)), \
             patch.object(F,'field_values',return_value={}), patch.object(F.time,'monotonic',side_effect=[0,16]):
            result=F.type_unobserved({},'abc',keys,{})
        self.assertEqual(send.call_args.args[1],keys[1:])
        self.assertEqual(send.call_count,1)
        self.assertTrue(result['ok'])
        self.assertTrue(result['check'].startswith('unverified:'))
        self.assertEqual(result['confirmed_chars'],0)

    def test_opaque_final_mismatch_still_fails(self):
        for value in ({('a',1):'wrong'},None):
            with self.subTest(value=value), patch.object(F,'send_plan',return_value=(1,{'status':'done'})), \
                 patch.object(F,'field_values',return_value=value), \
                 patch.object(F.time,'monotonic',side_effect=[0,16]):
                self.assertFalse(F.type_unobserved({},'abc',F.hid_keys('abc'),{})['ok'])

    def test_opaque_final_echo_can_confirm_whole_text(self):
        with patch.object(F,'send_plan',return_value=(1,{'status':'done'})), \
             patch.object(F,'field_values',return_value={('a',1):'abc'}), patch.object(F.time,'monotonic',return_value=0):
            r=F.type_unobserved({},'abc',F.hid_keys('abc'),{})
        self.assertTrue(r['ok'])
        self.assertEqual(r['check'],'ok')
        self.assertEqual(r['confirmed_chars'],3)

    def test_abort_not_replayed(self):
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'aborted'})) as send:
            r = F.type_echo({}, 'abc', F.hid_keys('abc'), {})
        self.assertFalse(r['ok'])
        self.assertEqual(send.call_count, 1)

    def test_unreadable_echo_not_replayed(self):
        with patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send, \
             patch.object(F, 'field_values', return_value=None):
            r = F.type_echo({}, 'abc', F.hid_keys('abc'), {})
        self.assertFalse(r['ok'])
        self.assertEqual(send.call_count, 1)

    def test_sensitive_plan_removed_on_timeout(self):
        import tempfile
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as d:
            fr = Path(d)
            with patch.object(F, 'frames', return_value=fr), patch.object(F, 'Flock', return_value=nullcontext()), \
                 patch.object(F, 'counter_get', return_value=0), patch.object(F, 'counter_set'), \
                 patch.object(F, 'counter_path', return_value=fr/'context'), patch.object(F, 'app_pid', return_value=1), \
                 patch.object(F, 'stall_request'):
                with self.assertRaises(F.Fail):
                    F.send_plan({'context': 1}, F.plan_text_keys(F.hid_keys('Ab')), timeout=0, retry=False, sensitive=True)
            self.assertFalse(list(fr.glob('frostline-input-plan-*')))

if __name__ == '__main__': unittest.main()
