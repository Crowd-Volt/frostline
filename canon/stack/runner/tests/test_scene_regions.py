"""lab 3 v189 posture P3: run.py scene_regions_entry. --posture half grants one division region on the screen's vertical centre
line, closed/open none; an iOS runtime older than 27.1 is refused; FROSTLINE_SCENE_REGIONS_OFF=1 sets nothing; the status file
frames/frostline-posture.json carries what was granted."""

import argparse
import ast
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / 'runtime/demoapp-launch/run.py'
NAMES = {'POSTURE_SCREEN_PT', 'SCENE_REGIONS_SINCE', 'scene_regions_entry'}


def load():
    tree = ast.parse(RUN_PY.read_text())
    keep = [n for n in tree.body
            if (isinstance(n, ast.FunctionDef) and n.name in NAMES)
            or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in NAMES for t in n.targets))]
    assert len(keep) == len(NAMES), [getattr(n, 'name', None) for n in keep]
    ns = {'json': json, 'os': os, 'Path': Path, 'plistlib': plistlib}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(RUN_PY), 'exec'), ns)
    return ns


M = load()


class SceneRegions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def runtime(self, version):
        root = self.tmp / ('rt-' + version)
        (root / 'System/Library/CoreServices').mkdir(parents=True, exist_ok=True)
        (root / 'System/Library/CoreServices/SystemVersion.plist').write_bytes(plistlib.dumps({'ProductVersion': version}))
        return root

    def entry(self, version, **kw):
        args = argparse.Namespace(posture=kw.pop('posture', None), scene_regions=kw.pop('scene_regions', None))
        env, frames = {}, self.tmp / 'frames'
        return M['scene_regions_entry'](args, self.runtime(version), env, frames), env, frames

    def test_half_is_one_division_on_the_centre_line(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FROSTLINE_SCENE_REGIONS_OFF', None)
            entry, env, frames = self.entry('27.2', posture='half')
        self.assertEqual(env['FROSTLINE_SCENE_REGIONS'], 'division:201,0,0,874')
        self.assertEqual(env['FROSTLINE_SCENE_REGIONS_LIVE'], '1')
        self.assertTrue(entry['enabled'])
        self.assertEqual(json.loads((frames / 'frostline-posture.json').read_text())['spec'], 'division:201,0,0,874')

    def test_open_sets_no_regions_but_watches(self):
        os.environ.pop('FROSTLINE_SCENE_REGIONS_OFF', None)
        entry, env, _ = self.entry('27.1', posture='open')
        self.assertNotIn('FROSTLINE_SCENE_REGIONS', env)
        self.assertEqual(env['FROSTLINE_SCENE_REGIONS_LIVE'], '1')
        self.assertEqual(entry['spec'], '')

    def test_explicit_spec_wins(self):
        os.environ.pop('FROSTLINE_SCENE_REGIONS_OFF', None)
        _, env, _ = self.entry('27.2', posture='half', scene_regions='occlusion:0,0,402,60')
        self.assertEqual(env['FROSTLINE_SCENE_REGIONS'], 'occlusion:0,0,402,60')

    def test_older_runtime_is_refused(self):
        with self.assertRaises(SystemExit):
            self.entry('26.5', posture='half')

    def test_kill_switch(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_SCENE_REGIONS_OFF': '1'}):
            entry, env, frames = self.entry('27.2', posture='half')
        self.assertEqual(env, {})
        self.assertFalse(entry['enabled'])
        self.assertFalse(json.loads((frames / 'frostline-posture.json').read_text())['enabled'])


if __name__ == '__main__':
    unittest.main()
