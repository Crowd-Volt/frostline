"""lab 2 t174, t175: pin the device profiles of #1162. The warm profile (the default) starts the keyboard daemon (kbd) in the
background after the first UI; the lean profile (--profile lean = the `lean` variant token) leaves it to its first request. The
document picker's extension starts on its first request in both unless pwpicker asks for it early. Reading the sources (ast) keeps the pin host-only: nothing is launched. Flipping a default,
or adding a second prewarm path, fails here."""
import ast
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from _names import RUNNER_PY

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
RUNNER = HERE.parents[3] / RUNNER_PY
LAUNCH = HERE.parent / 'launch.py'


def _calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name]


class PickerExtensionPrewarm(unittest.TestCase):
    def setUp(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.tree = ast.parse(RUNNER.read_text())

    def test_the_runner_defaults_the_picker_prewarm_to_the_bundle(self):
        calls = [c for c in _calls(self.tree, 'fl_switch')
                 if c.args and isinstance(c.args[0], ast.Constant) and c.args[0].value == 'FROSTLINE_EXTENSION_PREWARM']
        self.assertEqual(len(calls), 1, 'one read of FROSTLINE_EXTENSION_PREWARM')
        default = calls[0].args[1] if len(calls[0].args) > 1 else None
        self.assertIsInstance(default, ast.Constant, 'an explicit default (fl_switch itself defaults to 1)')
        self.assertEqual(default.value, 'com.apple.DocumentManagerUICore.Service', 'the runner list pwpicker leaves standing')

    def test_no_second_read_of_the_switch_bypasses_fl_switch(self):
        # the launcher turns the prewarm off with FROSTLINE_CHILD_ENV_FROSTLINE_EXTENSION_PREWARM=0, which only fl_switch sees
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'get' and node.args \
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value == 'FROSTLINE_EXTENSION_PREWARM':
                self.fail('FROSTLINE_EXTENSION_PREWARM is read with os.environ.get at line %d' % node.lineno)

    def test_fl_switch_gives_the_default_without_a_caller_setting_and_honours_an_opt_out(self):
        fn = next(n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == 'fl_switch')
        ns = {'os': os, 'sys': sys}
        exec(compile(ast.Module([fn], []), str(RUNNER), 'exec'), ns)
        bundle = 'com.apple.DocumentManagerUICore.Service'
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'argv', ['run.py']):
            self.assertEqual(ns['fl_switch']('FROSTLINE_EXTENSION_PREWARM', bundle), bundle)
        with patch.dict(os.environ, {'FROSTLINE_EXTENSION_PREWARM': '0'}, clear=True):
            self.assertEqual(ns['fl_switch']('FROSTLINE_EXTENSION_PREWARM', bundle), '0')
        argv = ['run.py', '--child-env', 'FROSTLINE_CHILD_ENV_FROSTLINE_EXTENSION_PREWARM=0']
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'argv', argv):
            self.assertEqual(ns['fl_switch']('FROSTLINE_EXTENSION_PREWARM', bundle), '0')


class KeyboardDaemonPrewarm(unittest.TestCase):
    def setUp(self):
        self.tree = ast.parse(LAUNCH.read_text())

    def test_kbd_at_ui_is_added_only_behind_the_opt_in_predicate(self):
        found = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == 'pw' \
                    and 'kbd@ui' in ast.dump(node.value):
                found.append(node)
        self.assertEqual(len(found), 1, 'one place adds kbd@ui to the post-UI prewarm list')
        value = found[0].value
        self.assertIsInstance(value, ast.IfExp)
        self.assertEqual([c.func.id for c in _calls(ast.Expression(value.test), 'kbd_prewarm_requested')],
                         ['kbd_prewarm_requested'])
        self.assertEqual(ast.literal_eval(value.orelse), [])

    def test_no_other_source_line_names_kbd_at_ui(self):
        self.assertEqual(LAUNCH.read_text().count("'kbd@ui'"), 1)

    def test_each_profile_default_and_every_override(self):
        warm, lean = set(), {'lean'}
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(launch.kbd_prewarm_requested(warm), 'warm (the default) prewarms')
            self.assertFalse(launch.kbd_prewarm_requested(lean), 'lean leaves kbd on demand')
            self.assertTrue(launch.kbd_prewarm_requested(lean | {'pwkbd'}), 'pwkbd keeps it warm in lean')
            for tokens in (warm, lean | {'pwkbd'}):
                for off in ('nopwkbd', 'noprewarmui'):
                    self.assertFalse(launch.kbd_prewarm_requested(tokens | {off}), off)
        with patch.dict(os.environ, {'FROSTLINE_PREWARM_KBD': '0'}, clear=True):
            self.assertFalse(launch.kbd_prewarm_requested(warm))
        with patch.dict(os.environ, {'FROSTLINE_PREWARM_KBD': '1'}, clear=True):
            self.assertTrue(launch.kbd_prewarm_requested(lean))
            self.assertTrue(launch.kbd_prewarm_requested(warm))

    def test_kbd_stays_a_demand_job_on_the_text_input_route(self):
        # demand start needs the job registered, not prewarmed: the route predicate is unchanged by the default flip
        self.assertTrue(launch.kbd_on_route(None, set(), '/base'))
        self.assertTrue(launch.kbd_on_route(None, {'lean'}, '/base'), 'lean still registers the demand job')
        self.assertFalse(launch.kbd_on_route(None, {'nokbd'}, '/base'))


class ProfileSelection(unittest.TestCase):
    def test_profile_is_warm_unless_lean(self):
        self.assertEqual(launch.device_profile(set()), 'warm')
        self.assertEqual(launch.device_profile({'axlazy'}), 'warm')
        self.assertEqual(launch.device_profile({'lean', 'axlazy'}), 'lean')
        for token in ('lean', 'pwkbd', 'pwpicker'):
            self.assertIn(token, launch.ACCEPTED_TOKENS)

    def test_picker_prewarm_is_off_unless_asked_for(self):
        name = 'FROSTLINE_EXTENSION_PREWARM'
        self.assertEqual(launch.picker_prewarm_child_env(set(), {}), 'FROSTLINE_CHILD_ENV_%s=0' % name)
        self.assertEqual(launch.picker_prewarm_child_env({'lean'}, {}), 'FROSTLINE_CHILD_ENV_%s=0' % name)
        self.assertIsNone(launch.picker_prewarm_child_env({'pwpicker'}, {}))
        self.assertIsNone(launch.picker_prewarm_child_env({'lean', 'pwpicker'}, {}))
        self.assertIsNone(launch.picker_prewarm_child_env({'lean'}, {name: 'com.apple.DocumentManagerUICore.Service'}))
        self.assertIsNone(launch.picker_prewarm_child_env({'lean'}, {'FROSTLINE_CHILD_ENV_' + name: '1'}))

    def test_main_applies_the_picker_entry_before_the_child_env_is_forwarded(self):
        src = LAUNCH.read_text()
        self.assertEqual(src.count('picker_prewarm_child_env(tokens, os.environ)'), 1)
        self.assertLess(src.index('picker_prewarm_child_env(tokens, os.environ)'), src.index("k.startswith('FROSTLINE_CHILD_ENV_') and len(k) > 20"))


if __name__ == '__main__':
    unittest.main()
