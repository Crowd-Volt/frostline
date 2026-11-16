"""lab 3 v115: SceneKit's runtime shader shapes compile (TargetConditionals.h, implicit resource slots, half/float twin
overloads, depth2d comparison, texture1d<ushort> reads, a constant record with an anonymous union). Needs FLMSL_PLUGIN."""
import importlib.util, os, re, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN'), 'requires the LLVM 19 flmsl plugin')
class SceneKitShapes(unittest.TestCase):
    def test_compiles_with_metal_slot_rules(self):
        sp = importlib.util.spec_from_file_location('flmslc_sk', ROOT / 'flmslc.py'); m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
        with tempfile.TemporaryDirectory() as td:
            data, t, entries = m.compile_msl((ROOT / 'tests/scenekit-shapes.metal').read_text(), keep=td)
            self.assertTrue(data)
            self.assertEqual(entries, [('fragment', 'shapes_frag')])
            self.assertGreaterEqual(t.get('redefinitions_dropped', 0), 1)
            ir = Path(td, 'air.ll').read_text()
            # implicit slots: the lowest index of each class no explicit attribute names, in declaration order
            for kind, loc, name in (('buffer', 1, 'uniforms'), ('texture', 1, 'colorTexture'), ('sampler', 1, 'colorSampler'), ('texture', 2, 'lightIndices')):
                self.assertRegex(ir, r'!"air\.%s", !"air\.location_index", i32 %d, [^\n]*!"air\.arg_name", !"%s"' % (kind, loc, name))
            self.assertIn('texture1d<uint, sample>', ir)
            self.assertIn('@air.read_texture_1d.v4i32', ir)
            self.assertRegex(ir, r'declare [^\n]*\{ float, i8 \} @air\.sample_compare_depth_2d\.f32')


if __name__ == '__main__':
    unittest.main()
