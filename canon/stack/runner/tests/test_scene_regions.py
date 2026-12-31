"""lab 3 v189 posture P3: run.py scene_regions_entry. On one screen --posture half grants one division region on the screen's vertical
centre line, closed/open none; a phone with two screens starts as the line in frames/posture says; an iOS runtime older than 27.1 is refused; FROSTLINE_SCENE_REGIONS_OFF=1 sets nothing; the status file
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
RUN_PY = ROOT / 'runtime/app-runner/run.py'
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
        args = argparse.Namespace(posture=kw.pop('posture', None))
        env, frames = {}, self.tmp / 'frames'
        return M['scene_regions_entry'](args, self.runtime(version), env, frames, **kw), env, frames

    def test_half_is_one_division_on_the_centre_line(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FROSTLINE_SCENE_REGIONS_OFF', None)
            entry, env, frames = self.entry('27.2', posture='half')
        self.assertEqual(env['FROSTLINE_SCENE_REGIONS'], 'division:201,0,0,874')
        self.assertEqual(set(env), {'FROSTLINE_SCENE_REGIONS'})
        self.assertFalse((frames / 'posture').exists())
        self.assertTrue(entry['enabled'])
        self.assertEqual(json.loads((frames / 'frostline-posture.json').read_text())['spec'], 'division:201,0,0,874')

    def test_open_sets_nothing(self):
        os.environ.pop('FROSTLINE_SCENE_REGIONS_OFF', None)
        entry, env, frames = self.entry('27.1', posture='open')
        self.assertEqual((env, entry['spec'], (frames / 'posture').exists()), ({}, '', False))

    def test_two_screens_start_as_the_posture_file_says(self):
        """the line is DisplayHost's (screen_geometry.h fl_posture_parse) and nothing of it goes into the environment of an app"""
        line = 'seq=0 posture=half screen=3 hinge=2,1.5708 regions=division:334.5,0,0,951\n'
        entry, env, frames = self.entry('27.2', posture='half', line=line)
        self.assertEqual((env, (frames / 'posture').read_text()), ({}, line))
        self.assertEqual((entry['spec'], entry['panel_switch']), ('division:334.5,0,0,951', True))
        entry, env, frames = self.entry('27.2', posture='open', line='seq=0 posture=open screen=3 hinge=3,3.14159 regions=\n')
        self.assertEqual((env, entry['spec'], entry['enabled']), ({}, '', True))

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
