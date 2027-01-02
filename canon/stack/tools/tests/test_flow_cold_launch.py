"""Cold flow dispatch uses the public launch defaults and stops on boot failure."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['FROSTLINE_HOME'] = str(Path(__file__).resolve().parents[2])
os.environ['FROSTLINE_STATE'] = scratch_dir(prefix='flow-cold-')
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
from frostline_commands import up_effects  # noqa: E402
from frostline_commands.specs import UP as UP_SPEC  # noqa: E402


class ColdLaunch(unittest.TestCase):
    def launch(self, state):
        return F.flow_step(None, {'cmd': 'launchApp', 'arg': {}}, Path('/tmp'), state)

    def test_defaults_for_missing_ended_failed_and_dead_session(self):
        expected = UP_SPEC.bind(F.parser().parse_args(['up', '--timeout', '240']))
        for session in (None, {'state': 'ended'}, {'state': 'failed'}, {'state': 'running'}):
            with self.subTest(session=session), patch.object(F, 'read_session', return_value=session), \
                 patch.object(F, 'supervisor_alive', return_value=False), \
                 patch.object(up_effects, 'execute', return_value={'ok': True, 'session': 'new'}) as up, \
                 patch.object(F, 'live_session', return_value={'id': 'new'}):
                state = {}
                self.launch(state)
                self.assertEqual(UP_SPEC.bind(up.call_args.args[0]), expected)
                self.assertEqual(state['session']['id'], 'new')

    def test_a_phone_on_its_way_down_is_waited_for(self) -> None:
        """a flow right after the phone's server died: an `up` is refused as busy until the supervisor has cleared up, and the phone's
        next flows failed on it one after the other"""
        import frostline_runs as FRU
        for state, death in (('stopping', None), ('relaunching', {'pid': 5})):
            going, gone = {'id': 'old', 'state': state}, {'id': 'old', 'state': 'ended'}
            with self.subTest(state=state), patch.object(F, 'read_session', side_effect=[going, going, gone, gone, gone]), \
                 patch.object(F, 'supervisor_alive', return_value=True), patch.object(FRU, 'server_death', return_value=death), \
                 patch.object(up_effects, 'execute', return_value={'ok': True, 'session': 'new'}) as up, \
                 patch.object(F, 'live_session', return_value={'id': 'new'}):
                self.launch({})
                up.assert_called_once()

    def test_a_code_mode_run_never_cold_launches(self):
        """goru review finding 5: a recipe forwarded by a run must not start a session that outlives the run."""
        with patch.object(F, 'IN_RUN', True), patch.object(F, 'read_session', return_value=None), \
                patch.object(up_effects, 'execute') as up:
            with self.assertRaisesRegex(F.StepFailed, 'does not start a session'):
                self.launch({})
            up.assert_not_called()

    def test_failed_boot_does_not_continue(self):
        for failure in ({'ok': False, 'error': 'boot failed'}, F.Fail('boot', 'boot failed')):
            with self.subTest(failure=failure), patch.object(F, 'read_session', return_value=None), \
                 patch.object(up_effects, 'execute', **({'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure})), \
                 patch.object(F, 'live_session') as live:
                with self.assertRaises((F.StepFailed, F.Fail)):
                    self.launch({})
                live.assert_not_called()

    def test_in_process_launch_preserves_selected_device(self):
        with patch.object(F, 'DEVICE', 'owned'), patch.object(F, 'read_session', return_value=None), \
             patch.object(F, 'live_session', return_value={'id': 'new'}):
            def up(args, host: up_effects.Host):
                self.assertEqual(F.DEVICE, 'owned')
                self.assertFalse(args.sigtrace)
                return {'ok': True}
            with patch.object(up_effects, 'execute', side_effect=up):
                self.launch({})


class PublicSelection(unittest.TestCase):
    def setUp(self):
        import contextlib
        import plistlib
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.app = self.root / 'apps' / 'Example.app'
        self.app.mkdir(parents=True)
        (self.app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'test.example', 'CFBundleExecutable': 'Example'}))
        self.flow = self.root / 'flow.yaml'
        self.flow.write_text('appId: test.example\n---\n- launchApp\n')
        self.session = {'id': 'new', 'state': 'ready', 'run': str(self.root), 'variant': 'device',
                        'app': {'bundle_id': 'test.example', 'source': str(self.app)}}
        from types import SimpleNamespace
        for obj, name, value in ((F, 'CFG', SimpleNamespace(state=self.root)),
                                  (F, 'DEVICE', 'owned')):
            self.stack.enter_context(patch.object(obj, name, value))
        self.stack.enter_context(patch.object(F, 'fixture', return_value=None))
        self.stack.enter_context(patch.object(F, 'read_session', return_value=None))
        self.stack.enter_context(patch.object(F, 'supervisor_alive', return_value=False))
        self.stack.enter_context(patch.object(F, 'live_session', return_value=self.session))
        self.stack.enter_context(patch.object(F, 'frame_bytes', return_value=None))
        self.up = self.stack.enter_context(patch.object(up_effects, 'execute', return_value={'ok': True, 'session': 'new'}))
        self.relaunch = self.stack.enter_context(patch.object(F, 'cmd_relaunch', return_value={}))

    def run_flow(self, *flags):
        return F.cmd_flow(F.parser().parse_args(['test', 'flow', str(self.flow), '--output', str(self.root / 'out'), *flags]))

    def test_public_registered_and_path_selection_all_cold_states(self):
        for target in ('Example', str(self.app)):
            for session in (None, {'state': 'ended'}, {'state': 'failed'}, {'state': 'ready'}):
                with self.subTest(target=target, session=session), patch.object(F, 'read_session', return_value=session):
                    def up(a, host: up_effects.Host):
                        self.assertEqual(F.DEVICE, 'owned')
                        return {'ok': True, 'session': 'new'}
                    self.up.side_effect = up
                    self.assertTrue(self.run_flow('--app', target, '--variant', 'device', '--app-id', 'test.example')['ok'])
                    expected = F.parser().parse_args(['up', '--timeout', '240', '--app', str(self.app), '--variant', 'device'])
                    self.assertEqual(UP_SPEC.bind(self.up.call_args.args[0]), UP_SPEC.bind(expected))

    def test_missing_ambiguous_and_conflicting_identity(self):
        for flags in (('--app', 'missing'),):
            with self.subTest(flags=flags), self.assertRaises(F.Fail):
                self.run_flow(*flags)
        other = self.root / 'apps' / 'Example Two.app'
        other.mkdir()
        (other / 'Info.plist').write_bytes((self.app / 'Info.plist').read_bytes())
        with self.assertRaises(F.Fail):
            self.run_flow('--app', 'test.example')
        for text in ('appId: wrong\n---\n- launchApp\n',
                     'appId: test.example\n---\n- launchApp:\n    appId: wrong\n'):
            self.flow.write_text(text)
            with self.assertRaises(F.Fail):
                self.run_flow('--app', 'Example')
        self.up.assert_not_called()
        self.relaunch.assert_not_called()

    def added(self, name: str, bundle: str = 'test.example') -> Path:
        import plistlib
        app = self.root / 'apps' / (name + '.app')
        app.mkdir(parents=True)
        (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': bundle, 'CFBundleExecutable': 'X'}))
        return app

    def test_the_flows_app_id_names_the_one_app_that_has_it(self) -> None:
        self.added('Other', 'test.other')
        said = self.run_flow()
        self.assertEqual(self.up.call_args.args[0].app, str(self.app))
        self.assertEqual(said['app'], {'name': 'Example', 'by': "the flow's appId"})
        self.assertNotIn('app', self.run_flow('--app', 'Example'))

    def test_none_or_several_are_refused_with_their_names(self) -> None:
        self.flow.write_text('appId: test.gone\n---\n- launchApp\n')
        with self.assertRaisesRegex(F.Fail, r'requires --app .*none of your added apps has the appId test.gone \(you have Example\)'):
            self.run_flow()
        self.flow.write_text('appId: test.example\n---\n- launchApp\n')
        self.added('Example Two')
        with self.assertRaisesRegex(F.Fail, r'2 of your added apps have the appId test.example \(Example, Example Two\)') as refused:
            self.run_flow()
        self.assertEqual(refused.exception.extra['candidates'], ['Example', 'Example Two'])
        self.up.assert_not_called()
        self.assertTrue(self.run_flow('--app', 'Example Two')['ok'])   # --app decides

    def test_only_the_callers_own_apps_count(self) -> None:
        self.added('mia/Mine')
        self.added('bob/His')
        self.flow.write_text('appId: test.example\n---\n- launchApp\n')
        self.app.rename(self.root / 'apps' / 'bob' / 'Example.app')
        with patch.dict(os.environ, {'FROSTLINE_FLOW_ACCOUNT': 'mia'}):
            self.assertEqual(self.run_flow()['app']['name'], 'mia/Mine')
        with patch.dict(os.environ, {'FROSTLINE_FLOW_ACCOUNT': 'eve'}), self.assertRaisesRegex(F.Fail, 'none of your added apps') as refused:
            self.run_flow()
        self.assertNotIn('His', str(refused.exception))

    def test_an_app_without_an_owner_is_the_callers_and_one_that_somebody_shared_is_not(self) -> None:
        """each account's core has its own registry, and its `app add` records no adder; only an older kit's registry names another"""
        import frostline_sessions as SS
        with patch.dict(os.environ, {'FROSTLINE_FLOW_ACCOUNT': 'mia'}):
            for records, mine in (({}, True), ({'Example': {'by': None}}, True), ({'Example': {'by': 'mia'}}, True), ({'Example': {'by': 'bob'}}, False)):
                with self.subTest(records=records), patch.object(SS, 'app_records', return_value=records):
                    if mine:
                        self.assertEqual(self.run_flow()['app']['name'], 'Example')
                        continue
                    self.up.reset_mock()
                    with self.assertRaisesRegex(F.Fail, 'none of your added apps') as refused:
                        self.run_flow()
                    self.assertNotIn('Example', str(refused.exception))
                    self.up.assert_not_called()

    def test_a_flow_that_starts_nothing_and_a_phone_that_is_up_choose_no_app(self) -> None:
        self.flow.write_text('appId: test.example\n---\n- tapOn: {point: "1,1"}\n')
        header, steps = F.flow_load(self.flow)
        self.assertIsNone(F.flow_app_by_id(header, steps))
        self.flow.write_text('appId: test.example\n---\n- launchApp\n')
        with patch.object(F, 'read_session', return_value=self.session), patch.object(F, 'supervisor_alive', return_value=True):
            self.assertNotIn('app', self.run_flow())
        self.up.assert_not_called()

    def test_active_selection_and_variant_refusals(self):
        with patch.object(F, 'read_session', return_value=self.session), patch.object(F, 'supervisor_alive', return_value=True):
            self.assertTrue(self.run_flow('--app', 'Example', '--variant', 'device')['ok'])
            self.relaunch.assert_called_once()
            with self.assertRaises(F.Fail):
                self.run_flow('--app', 'Example', '--variant', 'other')
            self.session['app']['bundle_id'] = 'other'
            with self.assertRaises(F.Fail):
                self.run_flow('--app', 'Example')
        self.up.assert_not_called()

    def test_a_phone_kept_ready_is_nobodys_and_one_that_starts_is_in_use(self) -> None:
        """a plain `down` leaves a spare phone of the last app on the device: a flow for another app starts beside it as on an empty one"""
        spare = {**self.session, 'standby': {'pool': True}, 'app': {'bundle_id': 'test.last', 'source': '/apps/Last.app'}}
        for state in ('launching', 'standby'):
            with self.subTest(spare=state), patch.object(F, 'read_session', return_value={**spare, 'state': state}), \
                    patch.object(F, 'supervisor_alive', return_value=True):
                self.up.reset_mock()
                self.assertTrue(self.run_flow('--app', 'Example')['ok'])
                self.up.assert_called_once()
                self.relaunch.assert_not_called()
                self.assertEqual(self.run_flow()['app']['name'], 'Example')   # by the flow's appId too: the spare phone's app is nobody's run
                self.flow.write_text('appId: test.last\n---\n- launchApp\n')
                with self.assertRaisesRegex(F.Fail, 'requires --app NAME or PATH'):   # nor does the last app run for a flow that names none: said before a step
                    self.run_flow()
                self.flow.write_text('appId: test.example\n---\n- launchApp\n')
        for state, claim in (('launching', {}), ('launching', {'claimed_at': 1.0}), ('ready', {'claimed_at': 1.0})):
            taken = {**spare, 'state': state, 'standby': {'pool': True, **claim} if claim else None}
            with self.subTest(state=state, claim=claim), patch.object(F, 'read_session', return_value=taken), \
                    patch.object(F, 'supervisor_alive', return_value=True), self.assertRaisesRegex(F.Fail, 'cannot switch an active session'):
                self.run_flow('--app', 'Example')

    def test_failed_boot_stops_optional_actions_and_completion_hook(self):
        self.flow.write_text('appId: test.example\nonFlowComplete:\n  - tapOn: done\n---\n- launchApp:\n    optional: true\n- tapOn: later\n')
        for failure in ({'ok': False, 'error': 'boot failed'}, F.Fail('boot', 'failed')):
            self.up.side_effect = failure if isinstance(failure, Exception) else None
            self.up.return_value = failure
            with patch.object(F, 'flow_find') as find, self.assertRaises(F.Fail):
                self.run_flow('--app', 'Example')
            find.assert_not_called()

    def test_nested_conflict_refuses_before_boot(self):
        child = self.root / 'child.yaml'
        child.write_text('appId: other\n---\n- launchApp\n')
        self.flow.write_text('appId: test.example\n---\n- launchApp\n- runFlow: child.yaml\n')
        with self.assertRaises(F.Fail):
            self.run_flow('--app', 'Example')
        self.up.assert_not_called()

    def test_headerless_nested_helpers_inherit_identity(self):
        child = self.root / 'child.yaml'
        leaf = self.root / 'leaf.yaml'
        leaf.write_text('- launchApp: {appId: test.example}\n- stopApp: test.example\n')
        child.write_text('- assertTrue: true\n- runFlow: leaf.yaml\n')
        self.flow.write_text('appId: test.example\n---\n- runFlow: child.yaml\n')
        with patch.object(F, 'read_session', return_value=self.session), \
             patch.object(F, 'supervisor_alive', return_value=True):
            self.assertTrue(self.run_flow()['ok'])
        self.relaunch.assert_called_once()
        self.up.assert_not_called()
        # Explicit identity conflicts still refuse before any action, even through a bare helper.
        leaf.write_text('appId: other\n---\n- assertTrue: true\n')
        with self.assertRaises(F.Fail):
            self.run_flow('--app', 'Example')
        self.up.assert_not_called()

    def cold_session_after_up(self):
        started = []
        def up(args, host: up_effects.Host):
            started.append(args)
            return {'ok': True, 'session': 'new'}
        def live(*args, **kwargs):
            if not started:
                raise F.Fail('no-session', 'fixture has not booted')
            return self.session
        self.up.side_effect = up
        self.stack.enter_context(patch.object(F, 'live_session', side_effect=live))
        return started

    def test_nested_cold_launch_files_inline_and_retry(self):
        started = self.cold_session_after_up()
        (self.root / 'leaf.yaml').write_text('- launchApp\n- assertTrue: true\n')
        (self.root / 'child.yaml').write_text('- assertTrue: true\n- runFlow: leaf.yaml\n')
        for body in ('- runFlow: child.yaml\n',
                     '- runFlow:\n    commands: [{launchApp: {}}, {assertTrue: true}]\n',
                     '- retry:\n    maxRetries: 2\n    commands: [{launchApp: {}}, {assertTrue: true}]\n'):
            for session in (None, {'state': 'ended'}, {'state': 'failed'}):
                with self.subTest(body=body, session=session), patch.object(F, 'read_session', return_value=session):
                    started.clear()
                    self.flow.write_text('appId: test.example\n---\n' + body)
                    result = self.run_flow('--app', 'Example', '--variant', 'device')
                    self.assertTrue(result['ok'])
                    self.assertEqual(len(started), 1)
                    self.assertEqual(started[0].app, str(self.app))
                    self.assertEqual(started[0].variant, 'device')
        self.relaunch.assert_not_called()

    def test_nested_cold_launch_forwards_clear_request(self):
        started = self.cold_session_after_up()
        for flags, expected in (('{}', False), ('{clearState: false}', False),
                                ('{clearState: true}', True), ('{clearKeychain: true}', True)):
            with self.subTest(flags=flags):
                started.clear()
                self.flow.write_text('appId: test.example\n---\n- runFlow:\n    commands:\n      - launchApp: ' + flags + '\n')
                self.assertTrue(self.run_flow('--app', 'Example')['ok'])
                self.assertEqual(started[0].clear_state, expected)
                self.assertFalse(started[0].keep_keychain)

    def test_start_hook_launches_before_main_actions(self):
        started = self.cold_session_after_up()
        self.flow.write_text('appId: test.example\nonFlowStart:\n  - runFlow:\n      commands: [launchApp]\n---\n- assertTrue: true\n')
        self.assertTrue(self.run_flow('--app', 'Example')['ok'])
        self.assertEqual(len(started), 1)

    def test_control_conditions_can_precede_cold_launch(self):
        started = self.cold_session_after_up()
        self.flow.write_text('appId: test.example\n---\n'
            '- runFlow:\n    when: {platform: Android}\n    commands: [launchApp]\n'
            '- runFlow:\n    when: {platform: iOS, true: "${1 === 1}"}\n    commands: [launchApp]\n')
        result = self.run_flow('--app', 'Example')
        self.assertTrue(result['ok'])
        self.assertEqual(len(started), 1)
        self.assertEqual(result['skipped'], 1)

    def test_device_condition_or_action_before_launch_refuses(self):
        started = self.cold_session_after_up()
        for body in ('- runFlow:\n    when: {visible: Home}\n    commands: [launchApp]\n',
                     '- runFlow:\n    commands: [{tapOn: Home}, launchApp]\n'):
            with self.subTest(body=body), patch.object(F, 'get_tree') as tree, patch.object(F, 'flow_find') as find:
                self.flow.write_text('appId: test.example\n---\n' + body)
                with self.assertRaises(F.Fail):
                    self.run_flow('--app', 'Example')
                self.assertFalse(started)
                tree.assert_not_called()
                find.assert_not_called()

    def test_nested_failed_launch_is_not_retried_or_optional(self):
        import json
        self.cold_session_after_up()
        self.up.side_effect = F.Fail('usage', 'missing fixture executable')
        self.flow.write_text('appId: test.example\nonFlowComplete:\n  - assertTrue: true\n---\n'
            '- runFlow:\n    optional: true\n    commands:\n      - retry:\n          maxRetries: 2\n'
            '          commands: [{assertTrue: true}, {launchApp: {optional: true}}, {tapOn: later}]\n'
            '- tapOn: after\n')
        with patch.object(F, 'flow_find') as find, self.assertRaisesRegex(F.Fail, 'missing fixture executable'):
            self.run_flow('--app', 'Example')
        self.up.assert_called_once()
        find.assert_not_called()
        rows = json.loads((self.root / 'out/report.json').read_text())['steps']
        self.assertEqual(sum(row['cmd'] == 'launchApp' for row in rows), 1)
        self.assertEqual(sum(row['cmd'] == 'assertTrue' for row in rows), 1)
        self.assertFalse(any(row['status'] in ('retried', 'warned') for row in rows))
        self.assertFalse(any(row['n'].startswith('complete.') for row in rows))

    def test_missing_header_and_conflicting_alias_refuse(self):
        with self.assertRaises(F.Fail):
            self.run_flow('--app', 'Example', '--app-id', 'other')
        self.flow.write_text('---\n- launchApp\n')
        with self.assertRaises(F.Fail):
            self.run_flow('--app', 'Example')
        self.up.assert_not_called()

    def test_registry_name_and_configured_default(self):
        # a registry result is admitted, as for `up NAME`
        named = F.flow_selection(F.parser().parse_args(['test', 'flow', str(self.flow), '--app', 'Example']))
        self.assertEqual(named, {'app': str(self.app), 'bundle_id': 'test.example'})
        from types import SimpleNamespace
        with patch.object(F, 'fixture', return_value=SimpleNamespace(BUNDLE_ID='test.example')):
            self.assertTrue(self.run_flow()['ok'])
            self.assertIsNone(self.up.call_args.args[0].app)
            with patch.object(F, 'read_session', return_value={'state': 'ready'}), patch.object(F, 'supervisor_alive', return_value=True):
                F.flow_step(None, {'cmd': 'launchApp', 'arg': {}}, self.root,
                            {'launch_selection': {'app': None, 'bundle_id': 'test.example'}})
                self.relaunch.assert_called_once()

if __name__ == '__main__':
    unittest.main()
