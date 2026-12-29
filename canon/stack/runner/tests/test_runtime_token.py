"""ios27 R1c (DESIGN-ios27-runtime §2): the launch's runtime.<setup key> token. check_variant accepts it, and
prepare_installed binds the opt-in runtime's own derive (machine.json runtimes[key]) with that runtime's pins: its
descriptor's base layer and the kit's derive/runtimes/<key> layouts. Uses the fake 99.0 descriptor; nothing is launched."""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_runtime_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
sys.path.insert(0, str(HERE.parents[1] / 'runtimes/tests'))
import fake_runtime as F   # noqa: E402

TOKEN = 'runtime.' + F.FAKE_SETUP_KEY


def kit_catalog(root, status='opt-in'):
    """A stub frostline_runtimes whose loader is the real runtime_descriptor.py over a kit holding 26.5 and the fake."""
    F.kit_tree(root, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: F.fake(status=status)})
    s = importlib.util.spec_from_file_location('rd_kit_%s' % status.replace('-', '_'), Path(root) / 'stack/runtimes/runtime_descriptor.py')
    rd = importlib.util.module_from_spec(s)
    s.loader.exec_module(rd)
    return types.SimpleNamespace(loader=lambda: rd, own_lists=lambda d, kit: {})   # the kit has a folder for the runtime


RECIPE = {'runtime_base': {'runtime_version': '26.5', 'runtime_build': '23F77', 'inventory_sha256': 'a' * 64},
          'additions': {'receipt_sha256': 'b' * 64}, 'additions_glass': {'receipt_sha256': 'c' * 64}}


class RuntimeToken(unittest.TestCase):
    def test_check_variant_accepts_the_token_by_its_form(self):
        self.assertEqual(launch.check_variant('lean+' + TOKEN), {'accepted': 'lean+' + TOKEN, 'dropped': []})
        for bad in ('runtime.ios-99.0-99Z99', 'runtime.99.0', 'runtime.ios-99.0-99Z99-arm64/x', 'runtime.'):
            self.assertEqual(launch.check_variant(bad)['dropped'], [bad], bad)

    def bound(self, m, status='opt-in', layouts=('additions',)):
        with tempfile.TemporaryDirectory() as tmp:
            for name in layouts:
                p = Path(tmp) / 'derive/runtimes' / F.FAKE_SETUP_KEY / name / 'layout.json'
                p.parent.mkdir(parents=True)
                p.write_text(json.dumps({'receipt_sha256': F.digest(name)}))
            stub = kit_catalog(Path(tmp) / 'kit', status)
            with mock.patch.object(launch, 'FL_HOME', Path(tmp)), mock.patch.dict(sys.modules, {'frostline_runtimes': stub}):
                return launch.runtime_bound(json.loads(json.dumps(RECIPE)), m, F.FAKE_SETUP_KEY)

    def test_binds_the_runtimes_own_record_and_pins(self):
        entry = {'kit_recipe_sha256': 'k', 'runtime_base': {'path': '/x'}, 'derived': {'additions': {'path': '/y'}}}
        recipe, m = self.bound({'kit_recipe_sha256': 'k', 'runtimes': {F.FAKE_SETUP_KEY: entry}})
        self.assertIs(m, entry)
        fake = F.fake(status='opt-in')
        self.assertEqual(recipe['runtime_base'], {'runtime_version': F.FAKE_VERSION, 'runtime_build': F.FAKE_BUILD,
                                                  'inventory_sha256': fake['pins']['base_layer']['inventory_sha256']})
        self.assertEqual(recipe['additions'], {'receipt_sha256': F.digest('additions')})
        self.assertNotIn('additions_glass', recipe)   # the kit has no glass spec for this runtime
        self.assertEqual(RECIPE['additions'], {'receipt_sha256': 'b' * 64})   # the default's recipe is not changed

    def test_refuses_a_runtime_not_set_up_or_data_only(self):
        with self.assertRaisesRegex(SystemExit, r'not set up on this box.*frostline setup --runtime ios-99\.0-99Z99-arm64'):
            self.bound({'kit_recipe_sha256': 'k'})
        with self.assertRaisesRegex(SystemExit, r'^frostline: the ios-99\.0-99Z99-arm64 runtime is data only'):
            self.bound({'runtimes': {F.FAKE_SETUP_KEY: {}}}, status='partial')


class Bound(Exception):
    pass


class MainBindsOnlyTheRuntimeAsked(unittest.TestCase):
    """launch.main() binds the one runtime. token, and only the one `up` asked for (FROSTLINE_RUNTIME_ASKED,
    set by the supervisor); a second token, a malformed one or a token up did not ask for is a clean frostline: refusal."""

    def main(self, variant, asked=None, installed=True):
        """the runtime main() hands prepare_installed, else the SystemExit it refused with"""
        with tempfile.TemporaryDirectory() as tmp:
            recipe = Path(tmp) / 'recipe.json'
            recipe.write_text(json.dumps({'kind': 'frostline-canon3-recipe'}))
            argv = ['launch.py', '--build-record', 'x', '--build-sha256', 'x', '--recipe', str(recipe),
                    '--recipe-sha256', launch.sha(recipe), '--variant', variant]
            env = {k: v for k, v in os.environ.items() if k not in ('FROSTLINE_DEV_OVERLAY_EXPECTED', 'FROSTLINE_RUNTIME_ASKED')}
            if asked is not None:
                env['FROSTLINE_RUNTIME_ASKED'] = asked

            def prepare(recipe, *, private_core=None, runtime=None):
                raise Bound(runtime)

            with mock.patch.object(launch, 'INSTALLED', installed), mock.patch.object(launch, 'FL_TMP', Path(tmp)), \
                    mock.patch.object(launch, 'prepare_installed', prepare), mock.patch.object(sys, 'argv', argv), \
                    mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
                try:
                    launch.main()
                except Bound as b:
                    return b.args[0]
                except SystemExit as e:
                    return e
        self.fail('main() went past the runtime bind')

    def refused(self, *a, **kw):
        got = self.main(*a, **kw)
        self.assertIsInstance(got, SystemExit, got)
        self.assertRegex(str(got), r'^frostline: this launch cannot bind the runtime asked for')
        return str(got)

    def test_binds_the_token_up_asked_for(self):
        self.assertEqual(self.main('lean+' + TOKEN, asked=F.FAKE_SETUP_KEY), F.FAKE_SETUP_KEY)
        self.assertIsNone(self.main('lean', asked=''))
        self.assertIsNone(self.main('lean'))   # a launch not started by up (a test runner's) asks nothing

    def test_refuses_a_runtime_up_did_not_ask_for(self):
        self.assertIn(TOKEN, self.refused('lean+' + TOKEN, asked=''))
        self.assertIn('None', self.refused('lean+' + TOKEN))   # only a supervisor-started launch binds one
        self.assertIn('the default', self.refused('lean', asked=F.FAKE_SETUP_KEY))   # the token was lost on the way
        self.refused('lean+runtime.ios-98.0-98Z98-arm64', asked=F.FAKE_SETUP_KEY)

    def test_refuses_two_malformed_or_lab_route_tokens(self):
        self.refused('lean+' + TOKEN + '+' + TOKEN, asked=F.FAKE_SETUP_KEY)
        self.refused(TOKEN + '+runtime.ios-26.5-23F77-arm64')
        for bad in ('runtime.ios-99.0-../x-arm64', 'runtime.', 'runtime.99.0'):
            with self.subTest(bad=bad):
                self.refused('lean+' + bad)
        self.refused('lean+' + TOKEN, installed=False)   # the lab route has one runtime


if __name__ == '__main__':
    unittest.main()
