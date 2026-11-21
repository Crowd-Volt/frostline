"""Part A (agent-loop lane): `look --only buttons|fields|text|all` short rows with dense generation-pinned `@eN~sG`
refs, unlabeled hittable controls, honest tree traits (selected/checked/heading/value/placeholder/keyboard),
`tap REF`, `type REF TEXT` / `--into REF`, ADR-0014 fail-closed ref invalidation, and settled diff + interactive rows."""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))

import frostline_look as LK


def _load(name):
    spec = importlib.util.spec_from_file_location('fl_test_' + name, TOOLS / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


F = _load('frostline')
M = _load('frostline_mcp')


SAMPLE_NODES = [
    {'i': 0, 'p': -1, 'cls': 'UILabel', 'label': 'Settings', 'header': True, 'c': [80.0, 70.0], 'f': [16.0, 56.0, 128.0, 28.0], 'vis': True},
    # unlabeled hittable control near Settings (the founder's case: an icon button with no label)
    {'i': 1, 'p': -1, 'cls': 'UIButton', 'button': True, 'c': [368.0, 88.0], 'f': [346.0, 66.0, 44.0, 44.0], 'vis': True},
    # non-interactive unlabeled view must NOT appear
    {'i': 2, 'p': -1, 'cls': 'UIButton', 'button': True, 'noint': True, 'c': [300.0, 88.0], 'f': [280.0, 66.0, 40.0, 40.0], 'vis': True},
    # disabled unlabeled button must NOT appear
    {'i': 3, 'p': -1, 'cls': 'UIButton', 'button': True, 'disabled': True, 'c': [250.0, 88.0], 'f': [230.0, 66.0, 40.0, 40.0], 'vis': True},
    # whole-screen unlabeled container must NOT appear
    {'i': 4, 'p': -1, 'cls': 'UIControl', 'button': True, 'c': [201.0, 437.0], 'f': [0.0, 0.0, 402.0, 874.0], 'vis': True},
    # fields: regular (with value + explicit placeholder) + secure
    {'i': 5, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': 'Username', 'value': 'alice', 'placeholder': 'Enter name',
     'c': [201.0, 186.0], 'f': [20.0, 166.0, 362.0, 40.0], 'vis': True},
    {'i': 6, 'p': -1, 'cls': 'UITextField', 'field': True, 'secure': True, 'value': 'dummy private value', 'c': [201.0, 242.0], 'f': [20.0, 222.0, 362.0, 40.0], 'vis': True},
    # labeled button + its non-interactive UIButtonLabel child at same center
    {'i': 7, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Sign In', 'c': [201.0, 310.0], 'f': [20.0, 286.0, 362.0, 48.0], 'vis': True},
    {'i': 8, 'p': 7, 'cls': 'UIButtonLabel', 'noint': True, 'label': 'Sign In', 'c': [201.0, 310.0], 'f': [170.0, 300.0, 62.0, 20.0], 'vis': True},
    # unlabeled twin at exact same center as Sign In must be dropped
    {'i': 9, 'p': -1, 'cls': 'UIButton', 'button': True, 'c': [201.0, 310.0], 'f': [20.0, 286.0, 362.0, 48.0], 'vis': True},
    # switch (with explicit checked) & tab (with selected)
    {'i': 10, 'p': -1, 'cls': 'UISwitch', 'button': True, 'label': 'Remember me', 'checked': True,
     'c': [340.0, 380.0], 'f': [315.0, 365.0, 50.0, 30.0], 'vis': True},
    {'i': 11, 'p': -1, 'cls': '_UITabButton', 'button': True, 'label': 'Past', 'selected': True,
     'c': [201.0, 822.0], 'f': [154.0, 795.0, 94.0, 54.0], 'vis': True},
    # invisible / offscreen must be excluded
    {'i': 12, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Hidden', 'c': [201.0, 500.0], 'f': [20.0, 480.0, 100.0, 40.0], 'vis': False},
    {'i': 13, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Offscreen', 'c': [201.0, 999.0], 'f': [20.0, 980.0, 100.0, 40.0], 'vis': True},
]


class RowsAndRefs(unittest.TestCase):
    def test_ref_parsing_and_normalization(self):
        self.assertEqual(LK.parse_ref('@e1'), ('@e1', None))
        self.assertEqual(LK.parse_ref('e12'), ('@e12', None))
        self.assertEqual(LK.parse_ref('@e2~s4'), ('@e2', 4))
        self.assertEqual(LK.parse_ref('@e2~s258757990909471'), ('@e2', 258757990909471))
        self.assertEqual(LK.parse_ref('e2~g4'), ('@e2', 4))
        self.assertEqual(LK.norm_ref('e2~g4'), '@e2~s4')
        for bad in ('', '@e0', 'e0', 'b1', 'f2', '123', '@e1~s0', '@', None, 42):
            self.assertFalse(LK.is_ref(bad), repr(bad))

    def test_rows_of_dense_refs_traits_unlabeled_and_filters(self):
        rows = LK.rows_of(SAMPLE_NODES, 402, 874, gen=3)
        self.assertEqual([r['ref'] for r in rows], ['@e%d~s3' % i for i in range(1, 8)])
        by_ref = {r['base']: r for r in rows}
        self.assertEqual(by_ref['@e1']['label'], 'Settings')
        self.assertTrue(by_ref['@e1']['heading'])
        # @e2 is the unlabeled top-right button
        self.assertIsNone(by_ref['@e2']['label'])
        self.assertIn('unlabeled button 44x44, top right', by_ref['@e2']['desc'])
        # fields with honest traits (not invented on secure field)
        self.assertEqual(by_ref['@e3']['label'], 'Username')
        self.assertEqual(by_ref['@e3']['value'], 'alice')
        self.assertEqual(by_ref['@e3']['placeholder'], 'Enter name')
        self.assertEqual(by_ref['@e4']['label'], '<secure field>')
        self.assertNotIn('placeholder', by_ref['@e4'])
        self.assertNotIn('value', by_ref['@e4'])
        self.assertNotIn('checked', by_ref['@e4'])
        # switch & tab traits
        self.assertTrue(by_ref['@e6']['checked'])
        self.assertTrue(by_ref['@e7']['selected'])
        self.assertEqual(by_ref['@e7']['role'], 'tab')

        self.assertEqual([r['base'] for r in rows if r['role'] in LK.ONLY_ROLES['buttons']], ['@e2', '@e5', '@e6', '@e7'])
        self.assertEqual([r['ref'] for r in LK.only_rows(rows, 'fields')], ['@e3~s3', '@e4~s3'])
        self.assertEqual([r['ref'] for r in LK.only_rows(rows, 'text')], ['@e1~s3'])
        self.assertEqual(len(LK.only_rows(rows, 'all')), 7)
        # human row format matches `@e2 [button] "Get Started"` shape
        line = LK.format_row(LK.public_row(by_ref['@e7']))
        self.assertIn('@e7~s3', line)
        self.assertIn('[tab]', line)
        self.assertIn('"Past"', line)
        self.assertIn('[selected]', line)

    def test_keyboard_band_detection_and_settled_diff_ranking(self):
        before = [
            {'i': 0, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': 'Username', 'c': [201.0, 186.0], 'f': [20.0, 166.0, 362.0, 40.0], 'vis': True},
            {'i': 1, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Sign in', 'c': [201.0, 300.0], 'f': [20.0, 280.0, 362.0, 44.0], 'vis': True},
            {'i': 2, 'p': -1, 'cls': 'UILabel', 'label': 'Welcome', 'c': [201.0, 100.0], 'f': [20.0, 80.0, 362.0, 24.0], 'vis': True},
        ]
        # After tap: Welcome disappears, Sign in moves up by 20pt, Confirm appears, and a keyboard pops up
        after = [
            {'i': 0, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': 'Username', 'c': [201.0, 186.0], 'f': [20.0, 166.0, 362.0, 40.0], 'vis': True},
            {'i': 1, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Sign in', 'c': [201.0, 280.0], 'f': [20.0, 260.0, 362.0, 44.0], 'vis': True},
            {'i': 2, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Confirm', 'c': [201.0, 340.0], 'f': [20.0, 320.0, 362.0, 44.0], 'vis': True},
            {'i': 10, 'p': -1, 'cls': 'UIKeyboardImpl', 'c': [201.0, 700.0], 'f': [0.0, 560.0, 402.0, 314.0], 'vis': True},
            {'i': 11, 'p': 10, 'cls': 'UIKBKeyView', 'button': True, 'label': 'q', 'c': [20.0, 620.0], 'f': [2.0, 600.0, 36.0, 42.0], 'vis': True},
        ]
        changes, after_rows, inter, total = LK.settled_diff(before, after, 402, 874, gen=5)
        self.assertEqual([r['label'] for r in changes['appeared']], ['Confirm', 'q'])
        self.assertTrue(changes['appeared'][1]['keyboard'])
        self.assertNotIn('keyboard', changes['appeared'][0])
        self.assertEqual([r['label'] for r in changes['disappeared']], ['Welcome'])
        self.assertEqual(len(changes['moved']), 1)
        self.assertEqual((changes['moved'][0]['label'], changes['moved'][0]['from'], changes['moved'][0]['to']),
                         ('Sign in', [201.0, 300.0], [201.0, 280.0]))
        # Non-keyboard interactive controls come BEFORE keyboard keys in inter
        self.assertEqual([r['label'] for r in inter], ['Username', 'Sign in', 'Confirm', 'q'])
        self.assertTrue(all(r['ref'].endswith('~s5') for r in inter))
        self.assertEqual(total, 4)


class ResolveAndVerbs(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.s = {'id': 'sess-rows', 'state': 'ready', 'run': self.td.name}
        patcher = mock.patch.object(F, 'STATE', Path(self.td.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(F.os, 'urandom', return_value=bytes(6))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_generation_pin_and_expiry_fail_closed_with_current_rows(self):
        with mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            rows, gen = F.screen_rows(self.s)
            self.assertEqual(gen, 1)
            self.assertEqual(F.resolve_ref(self.s, '@e5~s1')['label'], 'Sign In')
            # Wrong generation fails closed even though @e5 is still "Sign In"!
            with self.assertRaises(F.Fail) as ctx:
                F.resolve_ref(self.s, '@e5~s99')
            self.assertEqual(ctx.exception.kind, 'stale-ref')
            self.assertIn('generation 99', ctx.exception.message)
            self.assertEqual(ctx.exception.extra['gen'], 2)
            # Refusal saved gen=2 active, so @e5~s2 works immediately
            self.assertEqual(F.resolve_ref(self.s, '@e5~s2')['label'], 'Sign In')

            # Synchronously expiring the ref frame (as send_plan does) fails closed on BOTH pinned and bare refs!
            F.expire_rows(self.s)
            with self.assertRaises(F.Fail) as ctx2:
                F.resolve_ref(self.s, '@e5~s2')
            self.assertEqual(ctx2.exception.kind, 'stale-ref')
            self.assertIn('expired', ctx2.exception.message)

    def test_settled_action_returns_diff_and_interactive_rows_and_rejects_old_gen(self):
        next_nodes = [
            {'i': 0, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Back', 'c': [40.0, 88.0], 'f': [20.0, 66.0, 44.0, 44.0], 'vis': True},
            {'i': 1, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Checkout', 'c': [201.0, 310.0], 'f': [20.0, 286.0, 362.0, 48.0], 'vis': True},
        ]
        with mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            F.screen_rows(self.s)   # gen 1

        w = {'settled': True, 'changed': True, 'changes': 5, 'app_ms': 300, 'wall_ms': 300, 'animating': None}
        a = F.parser().parse_args(['tap', '@e5~s1'])
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'session_time_scale', return_value=1), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'get_tree', side_effect=[{'nodes': SAMPLE_NODES}, {'nodes': next_nodes}]), \
             mock.patch.object(F, 'frame_bytes', return_value=None), \
             mock.patch.object(F, 'watch_screen', return_value=w):
            st = F.Settle.from_args(a)
            self.assertIsNotNone(st)
            out = st.finish({'ok': True, 'x': 201.0, 'y': 310.0, 'ref': '@e5~s1'})
        self.assertEqual(out['gen'], 2)
        self.assertEqual([r['label'] for r in out['changes']['appeared']], ['Back', 'Checkout'])
        self.assertEqual([r['ref'] for r in out['rows']], ['@e1~s2', '@e2~s2'])

        # Old gen-1 ref and bare ref after settled scope both fail closed; new @e2~s2 succeeds!
        with mock.patch.object(F, 'get_tree', return_value={'nodes': next_nodes}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            self.assertEqual(F.resolve_ref(self.s, '@e2~s2')['label'], 'Checkout')
            with self.assertRaises(F.Fail) as ctx:
                F.resolve_ref(self.s, '@e5~s1')
            self.assertEqual(ctx.exception.kind, 'stale-ref')
            self.assertIn('generation 1', ctx.exception.message)

    def test_plain_action_settle_does_not_compute_or_publish_rows(self):
        args = (
            ['tap', '201', '310'],
            ['swipe', '22', '800', '24', '150'],
            ['type', '@e2~s7'],  # literal text by itself
        )
        w = {'settled': True, 'changed': True, 'changes': 1, 'app_ms': 300, 'wall_ms': 300, 'animating': None}
        parser = F.parser()
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'session_time_scale', return_value=1), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'frame_bytes', return_value=None), \
             mock.patch.object(F, 'watch_screen', return_value=w), \
             mock.patch.object(LK, 'settled_diff') as diff:
            for argv in args:
                with self.subTest(argv=argv):
                    a = parser.parse_args(argv)
                    self.assertFalse(F.action_rows_requested(a))
                    result = F.Settle.from_args(a).finish({'ok': True})
                    self.assertEqual(set(result), {'ok', 'effect', 'settled', 'settle_ms'})
            diff.assert_not_called()
        self.assertFalse(F.rows_path(self.s).exists())

    def test_pinch_and_multitouch_only_settle_when_opted_in(self):
        parser = F.parser()
        gestures = (['pinch', '201', '310', '2'], ['multitouch', '-'])
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'session_time_scale', return_value=1), \
             mock.patch.object(F.Settle, 'arm', autospec=True, side_effect=lambda settle: settle):
            for argv in gestures:
                with self.subTest(argv=argv):
                    self.assertIsNone(F.Settle.from_args(parser.parse_args(argv)))
                    self.assertIsNotNone(F.Settle.from_args(parser.parse_args(argv + ['--only', 'all'])))
            self.assertIsNotNone(F.Settle.from_args(parser.parse_args(['pinch', '2', '--ref', '@e3~s1'])))
            self.assertIsNone(F.Settle.from_args(parser.parse_args(['pinch', '2', '--ref', '@e3~s1', '--no-wait'])))

    def test_action_only_filters_changes_and_saves_dense_refs_for_that_filter(self):
        w = {'settled': True, 'changed': True, 'changes': 1, 'app_ms': 300, 'wall_ms': 300, 'animating': None}
        a = F.parser().parse_args(['tap', '201', '310', '--only', 'text'])
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'session_time_scale', return_value=1), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'get_tree', side_effect=[{'nodes': []}, {'nodes': SAMPLE_NODES}, {'nodes': SAMPLE_NODES}]), \
             mock.patch.object(F, 'frame_bytes', return_value=None), \
             mock.patch.object(F, 'watch_screen', return_value=w):
            result = F.Settle.from_args(a).finish({'ok': True})
            self.assertEqual([row['ref'] for row in result['rows']], ['@e1~s1'])
            self.assertEqual([row['role'] for row in result['changes']['appeared']], ['text'])
            self.assertEqual(F.resolve_ref(self.s, '@e1~s1')['role'], 'text')

    def test_filtered_frame_is_dense_and_bare_ref_is_refused(self):
        with mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            rows, gen = F.screen_rows(self.s, scope='fields')
            self.assertEqual([r['ref'] for r in rows], ['@e1~s1', '@e2~s1'])
            self.assertEqual(F.resolve_ref(self.s, '@e1~s1')['label'], 'Username')
            with self.assertRaises(F.Fail) as ctx:
                F.resolve_ref(self.s, '@e1')
            self.assertEqual(ctx.exception.kind, 'stale-ref')
            self.assertIn('must include its screen generation', ctx.exception.message)

    def test_resolve_ref_refuses_expired_ttl(self):
        (Path(self.td.name) / 'rows.json').write_text(json.dumps({
            't': time.time() - F.ROWS_KEEP_S - 10, 'gen': 1, 'active': True, 'scope': 'full',
            'rows': {'@e5': {'base': '@e5', 'ref': '@e5~s1', 'label': 'Sign In', 'role': 'button', 'c': [201.0, 310.0]}},
        }))
        with mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            with self.assertRaises(F.Fail) as ctx:
                F.resolve_ref(self.s, '@e5~s1')
            self.assertEqual(ctx.exception.kind, 'stale-ref')
            self.assertIn('no ref @e5~s1', ctx.exception.message)

    def test_tap_ref_rejects_extra_y_and_type_ref_routes_to_field(self):
        with mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            F.screen_rows(self.s)
        p = F.parser()
        with self.assertRaises(F.Fail) as ctx:
            F.cmd_tap(p.parse_args(['tap', '@e5~s1', '200']))
        self.assertEqual(ctx.exception.kind, 'usage')

        # @e5~s1 is Sign In (button), refused by type
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            with self.assertRaises(F.Fail) as ctx2:
                F.cmd_type(p.parse_args(['type', '@e5~s1', 'hello']))
            self.assertEqual(ctx2.exception.kind, 'usage')
            self.assertIn('not a text field', ctx2.exception.message)

        # @e3~s1 is Username (field), accepted by type
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'get_tree', return_value={'nodes': SAMPLE_NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'text_cmd', return_value={'status': 'ok', 'still_first_responder': True}), \
             mock.patch.object(F, 'cmd_tap', return_value={'ok': True}) as tap_mock, \
             mock.patch.object(F, '_type_text', return_value={'ok': True, 'text': 'alice'}) as type_mock:
            out = F.cmd_type(p.parse_args(['type', '@e3~s1', 'alice']))
            self.assertTrue(out['ok'])
            self.assertEqual(out['into']['ref'], '@e3~s1')
            self.assertEqual(out['into']['label'], 'Username')
            tap_mock.assert_called_once()
            type_mock.assert_called_once()

    def test_look_only_not_ready_returns_rows_error(self):
        not_ready = dict(self.s, state='launching')
        raw = bytes([0, 0, 0, 255]) * (402 * 874)
        a = F.parser().parse_args(['look', '--only', 'buttons'])
        with mock.patch.object(F, 'live_session', return_value=not_ready), \
             mock.patch.object(F, 'frame_bytes', return_value=raw), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'STATE', Path(self.td.name)):
            out = F.cmd_look(a)
            self.assertTrue(out['ok'])
            self.assertEqual(out['rows'], [])
            self.assertIn('launching', out['rows_error'])


class ClientAndMcp(unittest.TestCase):
    def test_client_look_only_does_not_steal_only_value_as_dest(self):
        C = _load('frostline_client_main')
        look_val_opts = {'--only', '--labels', '--scale'}
        for argv, want in ((['look', '--only', 'buttons'], None), (['look', '--only', 'buttons', '/tmp/shot.png'], '/tmp/shot.png')):
            dest = next((val for _i, opt, val in C._parse_rest(argv[1:], look_val_opts) if opt is None and not val.isdigit()), None)
            self.assertEqual(dest, want)

    def test_mcp_tap_ref_and_look_only_argv_and_core_budget(self):
        self.assertEqual(M._argv_for('tap', {'ref': '@e2~s1'}), ['tap', '@e2~s1'])
        self.assertEqual(M._argv_for('type', {'into': '@e3~s1', 'text': 'hi'}), ['type', '--into=@e3~s1', '--', 'hi'])
        self.assertEqual(M._argv_for('look', {'only': 'buttons'}), ['look', '--only=buttons'])
        self.assertEqual(M.argv_for('tap', {'x': 20, 'y': 30, 'only': 'buttons'}), ['tap', 20, 30, '--only=buttons'])
        self.assertEqual(M.argv_for('type', {'text': '--hello', 'only': 'fields'}),
                         ['type', '--only=fields', '--', '--hello'])
        with self.assertRaises(ValueError):
            M._argv_for('tap', {})
        with mock.patch.object(M, 'reply') as reply, mock.patch.object(M, 'TOOLS_MODE', 'core'):
            M.handle({'method': 'tools/list', 'id': 1})
        listed = reply.call_args.args[1]['tools']
        self.assertLessEqual(len(M.dumps(listed).encode()), 12000)


if __name__ == '__main__':
    unittest.main()
