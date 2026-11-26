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
        for obj, name, value in ((F, 'CFG', SimpleNamespace(state=self.root)), (F, 'MULTI', False),
                                  (F, 'DEVICE', 'owned'), (F.H, 'CALLER', None)):
            self.stack.enter_context(patch.object(obj, name, value))
        self.stack.enter_context(patch.object(F, 'fixture', return_value=None))
        self.stack.enter_context(patch.object(F, 'read_session', return_value=None))
        self.stack.enter_context(patch.object(F, 'supervisor_alive', return_value=False))
        self.stack.enter_context(patch.object(F, 'live_session', return_value=self.session))
        self.stack.enter_context(patch.object(F, 'frame_bytes', return_value=None))
        self.up = self.stack.enter_context(patch.object(up_effects, 'execute', return_value={'ok': True, 'session': 'new'}))
        self.relaunch = self.stack.enter_context(patch.object(F, 'cmd_relaunch', return_value={}))

    def run_flow(self, *flags):
        return F.cmd_flow(F.parser().parse_args(['flow', str(self.flow), '--output', str(self.root / 'out'), *flags]))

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
        for flags in ((), ('--app', 'missing')):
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

    def test_member_admitted_snapshot_is_not_reauthorized_as_caller_input(self):
        import shutil
        import tarfile
        # A member's own build, outside the app store: a path under CFG.state/apps is an installed app and maps to its name.
        app = self.root / 'build' / self.app.name
        shutil.copytree(self.app, app)
        archive = self.root / 'input.tar'
        with tarfile.open(archive, 'w') as tar:
            tar.add(app, arcname=app.name)
        args = F.parser().parse_args(['flow', str(self.flow), '--app', str(app)])
        with patch.object(F, 'MULTI', True), patch.object(F, 'GATED', False), \
             patch.object(F, 'CALLER', 'nobody'), patch.object(F, 'OUTS', None), \
             patch.object(F, 'AGENT_ROOT', self.root), \
             patch.object(F.USERS, 'is_admin', return_value=False), \
             patch.object(F.USERS, 'in_member_area', return_value=True):
            # Only caller admission and archive opening are doubled. Extraction is real,
            # then cmd_flow sees the actual service-private permissions as another UID.
            with patch.object(F.USERS, 'user_uid', return_value=os.getuid()), \
                 patch.object(F.USERS, 'stage_open', side_effect=lambda user, path, flags: os.open(archive, flags)), \
                 patch.object(F.USERS, 'member_may_read') as admission:
                F._member_io(args)
                admission.assert_called_once_with('nobody', str(app))
            private = Path(args.app)
            self.assertNotEqual(private, app)
            self.assertEqual(private.parent.stat().st_mode & 0o777, 0o700)
            self.assertTrue(F.cmd_flow(args)['ok'])
            self.assertEqual(self.up.call_args.args[0].app, str(private))
            # A different private input on the same namespace does not inherit admission.
            args.app = str(app)
            with patch.object(F.USERS, 'member_may_read', side_effect=PermissionError('denied')) as check:
                with self.assertRaises(F.Fail):
                    F.cmd_flow(args)
                check.assert_called_once_with('nobody', str(app))

    def test_missing_header_and_conflicting_alias_refuse(self):
        with self.assertRaises(F.Fail):
            self.run_flow('--app', 'Example', '--app-id', 'other')
        self.flow.write_text('---\n- launchApp\n')
        with self.assertRaises(F.Fail):
            self.run_flow('--app', 'Example')
        self.up.assert_not_called()

    def test_member_path_check_and_configured_default(self):
        args = F.parser().parse_args(['flow', str(self.flow), '--app', str(self.app)])
        self.assertEqual(F._member_inputs(args), [str(self.app)])
        with patch.object(F, 'MULTI', True), patch.object(F.USERS, 'is_admin', return_value=False), \
             patch.object(F.USERS, 'member_may_read', side_effect=PermissionError('denied')) as check:
            # canon4.37.8.4: a registry result is admitted, as for `up NAME`; any other resolved path needs the caller's own read access.
            # (A registry result used to be checked as a path too, and the app store is under the service state, which no member can
            # search: every `flow --app NAME` of a member was refused on a real shared box.)
            named = F.flow_selection(F.parser().parse_args(['flow', str(self.flow), '--app', 'Example']))
            self.assertEqual(named, {'app': str(self.app), 'bundle_id': 'test.example'})
            check.assert_not_called()
            with self.assertRaises(F.Fail):
                self.run_flow('--app', str(self.app))
            check.assert_called_once()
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
