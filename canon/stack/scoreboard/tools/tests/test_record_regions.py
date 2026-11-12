"""L4-0174: record regions and pan axes follow interface orientation (L4-0157 upright frames), and the SuperTuxKart flow's
interface region measures the same camera motion its display-space region measured before."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))                       # scoreboard/tools
sys.path.insert(0, str(HERE.parents[3] / 'tools'))             # stack/tools
import framecheck                     # noqa: E402
import frostline_record as REC        # noqa: E402

W, H = 402, 874
OLD_REGION, NEW_REGION = [0, 250, 402, 380], [250, 0, 380, 402]


def display_frames(n=8, step=4):
    """display-orientation RGBA frames whose texture moves +step px along display y per frame"""
    import numpy as np
    rng = np.random.default_rng(7)
    tex = (rng.random((H + n * step, W)) * 255).astype(np.uint8)
    tex = np.kron(tex[::4, ::4], np.ones((4, 4), dtype=np.uint8))[:H + n * step, :W]
    out = []
    for i in range(n):
        g = tex[n * step - i * step:n * step - i * step + H]
        rgba = np.stack([g, g, g, np.full_like(g, 255)], axis=-1)
        out.append(rgba.tobytes())
    return out


def write_take(d, frames, size):
    from PIL import Image
    d = Path(d)
    (d / 'frames').mkdir(parents=True)
    rows = []
    for i, data in enumerate(frames):
        Image.frombytes('RGBA', size, data).save(d / 'frames' / ('%06d.png' % i))
        rows.append({'i': i, 't_ms': 100 * i})
    (d / 'frames.json').write_text(json.dumps({'frames': rows}))
    return d


class RecordRegions(unittest.TestCase):
    def test_region_px_follows_frame_orientation(self):
        self.assertEqual(framecheck._region_px((874, 402), NEW_REGION), (250, 0, 630, 402))
        self.assertEqual(framecheck._region_px((402, 874), OLD_REGION), (0, 250, 402, 630))
        self.assertEqual(framecheck._region_px((874, 402), None), (0, 0, 874, 402))
        self.assertEqual(framecheck._region_px((1748, 804), NEW_REGION), (500, 0, 1260, 804))

    def test_stk_flow_region_is_the_display_region_in_interface_points(self):
        flow = json.loads((HERE.parents[2] / 'flows' / 'supertuxkart.json').read_text())
        recs = [s for s in flow['core']['steps'] if 'record_start' in s]
        pans = [s['pan'] for s in flow['core']['steps'] if 'pan' in s]
        self.assertEqual([s['region'] for s in recs], [NEW_REGION, NEW_REGION])
        self.assertEqual([p['axis'] for p in pans], ['x', 'x'])
        # orientation 3: interface (x, y) = (display y, 402 - display x)
        x, y, w, h = OLD_REGION
        self.assertEqual([y, W - (x + w), h, w], NEW_REGION)

    def test_same_pan_before_and_after_upright(self):
        frames = display_frames()
        with tempfile.TemporaryDirectory() as d:
            old = framecheck.pan(write_take(Path(d) / 'old', frames, (W, H)), OLD_REGION, 'y')
            up = [REC.upright(f, W, H, 3) for f in frames]
            new = framecheck.pan(write_take(Path(d) / 'new', up, (H, W)), NEW_REGION, 'x')
        self.assertGreater(old['pan_px'], 0)
        self.assertEqual(old['pairs'], new['pairs'])
        self.assertAlmostEqual(old['pan_px'], new['pan_px'], delta=max(2.0, abs(old['pan_px']) * 0.1))


if __name__ == '__main__':
    unittest.main()
