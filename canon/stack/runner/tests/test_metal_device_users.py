"""metal-batch 12-06: launch.py metal_device_users (which apps load the Indium layer) on fake bundles. Host-only."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


launch = _load('launch_under_test_mdu', HERE.parent / 'launch.py')
fake = _load('screen_scale_fakes_mdu', HERE / 'test_screen_scale.py')   # macho() and bundle()

SCENEKIT = '/System/Library/Frameworks/SceneKit.framework/SceneKit'


class MetalDeviceUsers(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_METAL_RULE'}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def users(self, exe):
        with tempfile.TemporaryDirectory() as d:
            return launch.metal_device_users(fake.bundle(d, exe))

    def test_scenekit_link_loads_the_layer(self):
        self.assertEqual(self.users(fake.macho([SCENEKIT])), ['X (Metal.framework or SceneKit)'])

    def test_scenekit_rule_off_with_imports_only(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_METAL_RULE': 'imports'}):
            self.assertEqual(self.users(fake.macho([SCENEKIT])), [])

    def test_spritekit_alone_does_not_load_the_layer(self):
        self.assertEqual(self.users(fake.macho(['/System/Library/Frameworks/SpriteKit.framework/SpriteKit'])), [])

    def test_plain_uikit_app_does_not_load_the_layer(self):
        self.assertEqual(self.users(fake.macho(['/System/Library/Frameworks/UIKit.framework/UIKit'])), [])

    def test_device_import_still_wins(self):
        self.assertEqual(self.users(fake.macho([SCENEKIT], extra=b'\x00_MTLCreateSystemDefaultDevice\x00')), ['X'])


class LayerRendererDefault(unittest.TestCase):
    def test_layer_default_names_scenekit_spritekit_jet_and_quartzcore(self):
        src = (HERE.parents[3] / 'runtime/indium-metal/FLIndiumMetal.mm').read_text()
        self.assertIn('std::string list = v ? v : "VectorKit,CoreRE,SceneKit,SpriteKit,Jet,QuartzCore";', src)


class DeviceProtocols(unittest.TestCase):
    def test_the_device_is_an_mtldevicespi_on_ios_27_alone(self):
        src = (HERE.parents[3] / 'runtime/indium-metal/FLIndiumMetal.mm').read_text()
        load = src.split('@implementation FLIDevice\n', 1)[1].split('+ (void)load {', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('isOperatingSystemAtLeastVersion:(NSOperatingSystemVersion){27, 0, 0}]) return;', load)   # RealityKit of 27 casts to it, 26 never asks
        self.assertLess(load.index('return;'), load.index('class_addProtocol(self, own)'))
        self.assertIn('objc_getProtocol("MTLDeviceSPI")', load)


if __name__ == '__main__':
    unittest.main()
