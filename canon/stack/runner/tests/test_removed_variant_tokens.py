"""DESIGN-simplify 5a phase 1 item 6: launch variant tokens that nothing named (no doc, test, board flow, canary driver, kit
recipe or known issue), the lab bisect cores (core-<name>) with variants.json, and the job.<label> form were removed. A removed
token is now an unknown token and is treated exactly as one always was: `--check-variant` drops it, and the launcher's
accepted-token assert refuses it.
Host-only; nothing is launched."""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
STACK = HERE.parents[1]
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)

REMOVED = (
    # referenced nowhere but launch.py
    'noassistant', 'nofilecoord', 'nofileprovider',
    # named only in the release history (verdict.md, CHECKPOINT.md: tag docs-archive-2026-12)
    'nodaemoncache', 'nogeod', 'noiosurfremote', 'nosecurecontrol',
    # named only by lab-era files (round edit scripts and lab reports, since deleted from canon/valtools)
    'admitfull', 'commitprobe', 'daemondiag', 'dmgprobe', 'dmgverify', 'ffretry', 'jobroot', 'noophold0', 'pasteallow',
    'pastedlogs', 'ukmarkonly', 'nouikitmark', 'scenelaunchactive', 'nolsretry', 'nodaemontls', 'noicons', 'nonotifications',
    'nolocation', 'nospeechxpc', 'nocfprefsd', 'nodeviceids', 'nodszc', 'noextkit', 'nopwcm', 'nopwpasted', 'noprewarm',
    'nodemand', 'noverdict', 'noviewsvc', 'noaudio', 'nonotifyd', 'nosearchd', 'noswpool', 'nosdfmemo', 'swserial', 'pwlsd',
    'skiaraster',
    # item 6, the launch path: named by no caller (doc, test, board flow, canary driver, kit recipe, known issue or the CLI)
    # on main 5accc3b80; each ran only its non-default branch (an opt-in, a kill switch of a default, or a no-op)
    'alertdeny', 'audio', 'audiowav', 'axswitch', 'car', 'cfprefsd', 'cpu47', 'daemoncache', 'dmgoff', 'dmgon', 'glassoff',
    'idonly', 'iosurfemu', 'iosurfremote', 'kbhost', 'l3v25', 'l3v27', 'maphost', 'monframes', 'monpng', 'noaxneg', 'nocar',
    'nocc', 'nodevenv', 'noearly', 'noedge', 'nofbact', 'nofill', 'nogotls', 'noguards', 'nogz', 'nojobs', 'nolsappstore',
    'nomcdef', 'noprefixdev', 'noskiaraster', 'nostatusbar', 'notls', 'notrustd', 'ntdiag', 'period100', 'period2000',
    'photos', 'pwsearchd', 'softmetal',
    # no kit has the parts to start with them (nol3v25: and the app ends itself once the prepared iOS cache is there)
    'frameprobe', 'nol3v25', 'nolsd', 'nortbase',
)
UNKNOWN = 'zzneverknown'


class RemovedTokens(unittest.TestCase):
    def test_a_removed_token_is_dropped_like_an_unknown_one(self):
        never = launch.check_variant(UNKNOWN)
        self.assertEqual(never, {'accepted': '', 'dropped': [UNKNOWN]})
        for tok in REMOVED:
            with self.subTest(tok=tok):
                self.assertEqual(launch.check_variant(tok), {'accepted': '', 'dropped': [tok]})

    def test_a_removed_token_beside_kept_ones_drops_only_itself(self):
        got = launch.check_variant('swpool+noaudio+sdfmemo+dszc')
        self.assertEqual(got, {'accepted': 'swpool+sdfmemo+dszc', 'dropped': ['noaudio']})

    def run_main_to_the_token_check(self, variant):
        """Runs launch.main() on a minimal lab recipe until its first step after the accepted-token check (hashing the lab
        launcher): None when main() got past the check, else the AssertionError it raised."""
        class PastTokenCheck(Exception):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            recipe = Path(tmp) / 'recipe.json'
            recipe.write_text(json.dumps({'kind': 'frostline-canon3-recipe'}))
            real_sha = launch.sha

            def sha(path):
                if Path(path) == recipe:
                    return real_sha(path)
                raise PastTokenCheck(path)

            argv = ['launch.py', '--build-record', 'x', '--build-sha256', 'x', '--recipe', str(recipe),
                    '--recipe-sha256', real_sha(recipe), '--variant', variant]
            with mock.patch.object(launch, 'INSTALLED', False), mock.patch.object(launch, 'FL_TMP', Path(tmp)), \
                    mock.patch.object(launch, 'sha', sha), mock.patch.object(sys, 'argv', argv), \
                    mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop('FROSTLINE_DEV_OVERLAY_EXPECTED', None)
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        launch.main()
                except PastTokenCheck:
                    return None
                except AssertionError as error:
                    return error
        self.fail('main() returned before the lab launcher step')

    def test_the_launcher_refuses_a_removed_token_as_it_refuses_an_unknown_one(self):
        self.assertIsNone(self.run_main_to_the_token_check('dszc'))
        self.assertEqual(str(self.run_main_to_the_token_check(UNKNOWN)), UNKNOWN)
        for tok in REMOVED:
            with self.subTest(tok=tok):
                self.assertEqual(str(self.run_main_to_the_token_check('dszc+' + tok)), 'dszc+' + tok)

    def test_the_prefixed_lab_forms_are_unknown(self):
        for tok in ('core-d56', 'job.com.apple.geod', 'scr62'):   # scr<NN>: the scene corner radius, no caller since #2769
            with self.subTest(tok=tok):
                self.assertEqual(launch.check_variant(tok), {'accepted': '', 'dropped': [tok]})
                self.assertEqual(str(self.run_main_to_the_token_check('dszc+' + tok)), 'dszc+' + tok)
        self.assertFalse((STACK / 'variants.json').exists())
        self.assertNotIn('variants', json.loads((STACK / 'core.json').read_text()))


if __name__ == '__main__':
    unittest.main()
