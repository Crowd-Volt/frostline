"""round 27 (DJ project ask 7): the pictures an MCP result carries inline: one cap, a shrink that keeps them readable, a clip as a small
animated PNG, and a path fallback with the reason when nothing fits.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_images.py"""
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
from _scratch import scratch_dir   # noqa: E402
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-mcpimg-'))
import frostline_mcpimg as P   # noqa: E402
import frostline_record as REC   # noqa: E402
import frostline_lookdiff as LD   # noqa: E402
import frostline_mcp as M   # noqa: E402


def picture(w, h, seed=0):
    """a UI-like RGBA frame: a flat page with bars of noisy colour (a photo or a gradient does not compress), so a 402x874 one is hundreds of KB"""
    import random
    rnd = random.Random(seed)
    rgba = bytearray(b'\xf2\xf2\xf7\xff' * (w * h))
    for y in range(0, h - 1):
        if (y // 6) % 2:
            continue
        line = rnd.randbytes((w - 20) * 4)
        for i in range(3, len(line), 4):
            pass
        rgba[(y * w + 10) * 4:(y * w + w - 10) * 4] = line
    rgba[3::4] = b'\xff' * (w * h)
    return REC.png(bytes(rgba), w, h, 1), bytes(rgba)


class Fit(unittest.TestCase):
    def test_a_small_picture_goes_in_as_it_is(self):
        png, _ = picture(60, 120)
        out, note = P.fit_png(png, cap=len(png) + 1)
        self.assertEqual((out, note), (png, {'inline': True, 'bytes': len(png)}))

    def test_a_big_one_is_shrunk_by_a_whole_factor_until_it_fits_and_says_so(self):
        png, rgba = picture(402, 874)
        cap = len(png) // 3
        out, note = P.fit_png(png, cap=cap)
        self.assertLessEqual(len(out), cap)
        self.assertEqual(note['scaled_from'], [402, 874])
        w, h, _ = LD.decode_png(out)
        self.assertEqual([w, h], note['scaled_to'])
        self.assertLess(w, 402)
        self.assertEqual(note['original_bytes'], len(png))

    def test_one_that_cannot_fit_is_not_inlined_and_the_note_says_why(self):
        png, _ = picture(402, 874)
        out, note = P.fit_png(png, cap=300)
        self.assertIsNone(out)
        self.assertFalse(note['inline'])
        self.assertIn('still over', note['why'])

    def test_a_file_that_is_not_a_png_is_not_inlined(self):
        self.assertFalse(P.fit_png(b'GIF89a....')[1]['inline'])
        self.assertFalse(P.fit_png(b'')[1]['inline'])

    def test_the_note_block_appears_only_when_something_happened(self):
        self.assertEqual(P.with_note([{'type': 'text'}], [{'inline': True, 'bytes': 5}]), [{'type': 'text'}])
        out = P.with_note([], [{'inline': False, 'why': 'x', 'bytes': 9}])
        self.assertEqual(json.loads(out[0]['text'])['images'][0]['why'], 'x')

    def test_the_cap_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_MCP_IMAGE_CAP': '250000'}):
            self.assertEqual(P.image_cap(), 250000)
        with mock.patch.dict(os.environ, {'FROSTLINE_MCP_IMAGE_CAP': 'x'}):
            self.assertEqual(P.image_cap(), 1 << 20)


class Clip(unittest.TestCase):
    def frames(self, n, w=402, h=874):
        return [(w, h, picture(w, h, i)[1]) for i in range(n)]

    def chunks(self, data):
        pos, out = 8, []
        while pos < len(data):
            n = int.from_bytes(data[pos:pos + 4], 'big')
            out.append((data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]))
            pos += 12 + n
        return out

    def test_an_apng_has_the_animation_chunks_and_every_frame(self):
        clip, note = P.apng(self.frames(5), [100] * 5, cap=2 << 20)
        tags = [t for t, _ in self.chunks(clip)]
        self.assertEqual(tags[:3], [b'IHDR', b'acTL', b'fcTL'])
        self.assertEqual(tags.count(b'fcTL'), 5)
        self.assertEqual(tags.count(b'fdAT'), 4)
        self.assertEqual(int.from_bytes(dict(self.chunks(clip))[b'acTL'][:4], 'big'), 5)
        self.assertEqual(note['size'][0], 201)   # 402 wide at the factor that gets it under 240: 2
        self.assertTrue(clip.startswith(b'\x89PNG'))
        still = LD.decode_png(clip)   # without animation a client shows the first frame: a PNG a plain decoder reads
        self.assertEqual(still[0], note['size'][0])

    def test_the_sequence_numbers_run_through_fctl_and_fdat(self):
        clip, _ = P.apng(self.frames(3), [50, 50, 50], cap=2 << 20)
        seq = []
        for tag, body in self.chunks(clip):
            if tag in (b'fcTL', b'fdAT'):
                seq.append(int.from_bytes(body[:4], 'big'))
        self.assertEqual(seq, list(range(len(seq))))

    def test_a_clip_over_its_cap_loses_frames_then_width_and_a_hopeless_one_says_so(self):
        full, _ = P.apng(self.frames(12), [80] * 12, cap=8 << 20)
        small, note = P.apng(self.frames(12), [80] * 12, cap=len(full) // 3)
        self.assertLessEqual(len(small), len(full) // 3)
        self.assertTrue(note['frames'] < 12 or note['size'][0] < 201)
        none, note = P.apng(self.frames(12), [80] * 12, cap=400)
        self.assertIsNone(none)
        self.assertIn('still over', note['why'])

    def test_frames_are_picked_evenly_over_the_take_with_their_own_delays(self):
        rows = [{'i': i, 't_ms': i * 20} for i in range(100)]   # the shape a real frames.json has
        picks = P.pick_frames(rows, limit=10)
        self.assertEqual(len(picks), 10)
        self.assertEqual(picks[0][0], 0)
        self.assertEqual(picks[-1][0], 99)
        self.assertTrue(all(40 <= d <= 1000 for _, d in picks))

    def test_a_recording_directory_becomes_a_clip_through_the_servers_own_reader(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as d:
            (Path(d) / 'frames').mkdir()
            rows = []
            for i in range(6):
                (Path(d) / 'frames' / ('%06d.png' % i)).write_bytes(picture(100, 220, i)[0])
                rows.append({'i': i, 't_ms': i * 100, 'count': i + 2})
            (Path(d) / 'frames.json').write_text(json.dumps({'frames': rows}))

            def read(path, limit):
                p = Path(path)
                return p.read_bytes() if p.is_file() and p.stat().st_size <= limit else None
            clip, note = P.clip_from_take(read, d)
        self.assertTrue(note['inline'] and note['animated'])
        self.assertEqual(note['frames'], 6)

    def test_a_take_with_one_frame_or_raw_frames_has_no_clip_and_says_why(self):
        def read(path, limit):
            return json.dumps({'frames': [{'i': 0, 't_ms': 0}, {'i': 1, 't_ms': 40}]}).encode() if path.endswith('frames.json') else None
        clip, note = P.clip_from_take(read, '/x')
        self.assertIsNone(clip)
        self.assertIn('frames.raw', note['why'])


class Wired(unittest.TestCase):
    def test_a_big_screenshot_is_shrunk_in_the_tool_result(self):
        png, _ = picture(402, 874)
        with mock.patch.dict(os.environ, {'FROSTLINE_MCP_IMAGE_CAP': str(max(1 << 14, len(png) // 2))}), \
                mock.patch.object(M, 'cli', return_value=(0, png, '{"ok":true}')):
            r = M.call_tool('screenshot', {})
        kinds = [b['type'] for b in r['content']]
        self.assertEqual(kinds[0], 'image')
        data = base64.b64decode(r['content'][0]['data'])
        self.assertLessEqual(len(data), max(1 << 14, len(png) // 2))
        self.assertGreater(len(png), 1 << 16)
        self.assertIn('scaled_to', json.dumps(r['content']))

    def test_a_strip_that_cannot_fit_is_left_out_with_its_reason_and_the_text_stays(self):
        png, _ = picture(402, 874)
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as d:
            f = Path(d) / 'strip.png'
            f.write_bytes(png)
            with mock.patch.object(P, 'image_cap', return_value=300), \
                    mock.patch.object(M, 'cli', return_value=(0, json.dumps({'ok': True, 'out': str(f)}), '')):
                r = M.call_tool('strip', {'recording': d})
        self.assertEqual([b['type'] for b in r['content']].count('image'), 0)
        text = ' '.join(b.get('text', '') for b in r['content'])
        self.assertIn('"inline":false', text)
        self.assertIn('"ok"', text)


if __name__ == '__main__':
    unittest.main()
