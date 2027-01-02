"""`frame step --scale`: each stepped frame as a sharp picture of the same held moment, and `look --scale native` of a held screen.

DisplayHost answers a request file (FRAMES/frostline-native-shot.req, "<seq> <scale>") inside a render, just before that render's own
frame, and shows there what the render before it showed (genuine_ca_output.m renderNativeShot). So the runner makes and checks a step
as it always did, and has the same held moment rendered once more for the picture.

Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_frame_step_sharp"""
import contextlib
import json
import os
import re
import struct
import unittest
import zlib
from pathlib import Path

import test_frame_step as B

B.NS['contextlib'] = contextlib
SOURCE = (Path(__file__).resolve().parents[4] / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()
W, H = B.W, B.H


def pixels(path):
    """(width, height, RGB rows) of a PNG the runner wrote (8-bit RGB, no filter)"""
    data = Path(path).read_bytes()
    w, h = struct.unpack_from('>II', data, 16)
    at = data.index(b'IDAT')
    size = struct.unpack_from('>I', data, at - 4)[0]
    raw = zlib.decompress(data[at + 4:at + 4 + size])
    return w, h, [raw[y * (w * 3 + 1) + 1:(y + 1) * (w * 3 + 1)] for y in range(h)]


def down(w, h, rows, n):
    """every n-th pixel of every n-th row"""
    return w // n, h // n, [b''.join(rows[y][x * 3:x * 3 + 3] for x in range(0, w, n)) for y in range(0, h, n)]


class SharpDisplayHost(B.FakeDisplayHost):
    """renderNativeShot's half: a request this render has heard of is taken away and answered with the frame of the render BEFORE, N
    times larger, in BGRA. deaf: renders (by number) that have not heard of the request yet; spoil(answer) changes what the answer says;
    moves: renders after which the app has drawn something else though the clock stands (work of the held moment that came late), and it
    stays drawn"""
    APP_SCALE = 3

    def __init__(self, *args, deaf=(), spoil=None, short=0, moves=(), **kw):
        self.deaf, self.spoil, self.short, self.moves, self.asked, self.at = set(deaf), spoil, short, set(moves), [], 0
        self.work = 0
        self.before = self.now = b'\0' * (W * H * 4)
        super().__init__(*args, **kw)

    def _write_present(self, media=0.0):
        super()._write_present(media)
        if not self.present:
            return
        self.at += 1
        self.work += self.at - 1 in self.moves
        if self.work:
            (self.frames / 'display.rgba').write_bytes(bytes([self.work]) + (self.frames / 'display.rgba').read_bytes()[1:])
        self.before, self.now = self.now, (self.frames / 'display.rgba').read_bytes()
        req = self.frames / 'frostline-native-shot.req'
        if self.at - 1 in self.deaf or not req.exists():
            return
        seq, n = (int(x) for x in req.read_text().split())
        req.unlink()
        self.asked.append(n)
        n = n or self.APP_SCALE
        px = self.before
        big = bytearray()
        for y in range(H):
            row = b''.join(bytes((px[i + 2], px[i + 1], px[i], 255)) * n for i in range(y * W * 4, (y + 1) * W * 4, 4))
            big += row * n
        (self.frames / ('frostline-native-shot-%d.bgra' % seq)).write_bytes(big[:len(big) - self.short])
        said = {'seq': seq, 'ok': True, 'w': W * n, 'h': H * n, 'scale': n, 'format': 'bgra', 'error': ''}
        if self.spoil:
            self.spoil(said)
        (self.frames / ('frostline-native-shot-%d.json' % seq)).write_text(json.dumps(said))


class Sharp(B.InteractiveTests):
    def freeze(self, opts=None, dh=None, alive=None, **kw):
        fs, dh = super().freeze(opts, dh or SharpDisplayHost(self.frames, self.path, **kw), alive)
        self.addCleanup(self.ended, fs, dh)
        return fs, dh

    def ended(self, fs, dh):
        """both threads have left the folders before the folders go"""
        fs.cancel('test end')
        fs.join(20)
        dh.stop = True
        dh.join(20)

    def png(self, k):
        return pixels(self.ctl_dir / 'frame-step-f1' / ('f%05d.png' % k))

    def nothing_left(self):
        self.assertEqual([p.name for p in self.frames.iterdir() if 'native-shot' in p.name or 'sharp' in p.name], [])

    def test_every_frame_is_the_held_one_at_the_asked_scale_and_its_facts_stay(self):
        fs, dh = self.freeze()
        small = self.cmd({'op': 'step', 'n': 3}, 'a')
        sharp = self.cmd({'op': 'step', 'n': 3, 'scale': 3}, 'b')
        facts = ('ok', 'expected', 'presented', 'exact', 'dropped', 'inexact', 'frame_exact', 'changed')
        self.assertEqual([sharp[k] for k in facts], [small[k] for k in facts])
        at = [f['b_ns'] for f in sharp['frames']]
        self.assertEqual(dh.renders[3:], [b for b in at for _ in (0, 1)], 'the step, and its moment once more')
        for f in sharp['frames']:
            self.assertEqual((f['saved'], f['scale'], f['changed'], f['exact'], f['presented']), (True, 3, True, True, True))
            w, h, rows = self.png(f['index'])
            self.assertEqual((w, h), (W * 3, H * 3))
            rel = struct.pack('<Q', f['b_ns'] - dh.base)   # the fake's frame of that very moment (RGBA, two pixels)
            self.assertEqual(down(w, h, rows, 3)[2], [(rel[0:3] + rel[4:7]) * (W // 2)] * H)
        self.assertNotIn('scale', small['frames'][0])
        self.nothing_left()

    def test_native_is_the_scale_the_app_draws_at_and_1_is_the_frame_itself(self):
        _, dh = self.freeze()
        self.assertEqual(self.cmd({'op': 'step', 'scale': 0}, 'a')['frames'][0]['scale'], 3)
        self.assertEqual(self.png(0)[:2], (W * 3, H * 3))
        self.cmd({'op': 'step', 'scale': 2}, 'b')
        self.assertEqual(self.png(1)[:2], (W * 2, H * 2))
        self.cmd({'op': 'step', 'scale': 1}, 'c')
        self.assertEqual(self.png(2)[:2], (W, H))
        self.assertEqual(dh.asked, [0, 2])   # nothing is asked for the frame itself
        for bad in (4, -1, True, '3', None):
            self.assertIn('scale is', self.cmd({'op': 'step', 'scale': bad}, 'd%s' % bad)['error'])
        self.assertEqual(self.status()['scales'], [1, 2, 3])

    def test_a_request_displayhost_had_not_heard_of_is_asked_again_at_the_same_moment(self):
        fs, dh = self.freeze(deaf={3})
        r = self.cmd({'op': 'step', 'n': 3, 'scale': 3}, 'a')
        self.assertEqual([(f['saved'], f['exact']) for f in r['frames']], [(True, True)] * 3, r)
        self.assertEqual(len(dh.renders), 7)
        self.assertEqual(len(set(dh.renders[2:5])), 1, 'the same held moment')
        self.nothing_left()

    def test_a_frame_that_got_no_sharp_picture_says_so_and_never_gives_the_small_one(self):
        for name, kw, why in (('deaf', {'deaf': range(99)}, 'did not answer'), ('short', {'short': 4}, 'not whole'),
                              ('refused', {'spoil': lambda a: a.update(ok=False, error='render failed')}, 'render failed'),
                              ('size', {'spoil': lambda a: a.update(w=W * 3 + 1)}, 'size'),
                              ('scale', {'spoil': lambda a: a.update(scale=900)}, 'size')):
            with self.subTest(name):
                if name != 'deaf':
                    self.doCleanups()
                    self.setUp()
                self.freeze(**kw)
                r = self.cmd({'op': 'step', 'scale': 3}, 'a')
                f = r['frames'][0]
                self.assertIn(why, f['unsaved'])
                self.assertNotIn('saved', f)
                self.assertEqual((f['presented'], f['exact'], r['frame_exact']), (True, True, True))
                self.assertFalse((self.ctl_dir / 'frame-step-f1/f00000.png').exists())
                self.nothing_left()

    def test_work_that_came_late_belongs_to_the_held_moment_it_was_drawn_in(self):
        """a screen that went on in the second render (an app's thread that runs on host time) is rendered until it stands: picture and
        facts are of the frame that stands, and the next step is compared with it"""
        _, dh = self.freeze(moves={3, 4})
        r = self.cmd({'op': 'step', 'n': 3, 'scale': 3}, 'a')
        self.assertEqual([(f.get('saved'), f['changed'], f['exact']) for f in r['frames']], [(True, k > 0, True) for k in range(3)], r)   # (the first stands at the freeze)
        self.assertEqual([dh.renders.count(f['b_ns']) for f in r['frames']], [2, 4, 2], 'no device time passed')
        self.assertEqual([self.png(k)[2][0][0] for k in range(3)], [0, 2, 2], 'the picture has all of the late work')
        self.assertEqual(len({f['sha'] for f in r['frames']}), 3)
        self.assertTrue(r['frame_exact'], r)
        self.nothing_left()

    def test_a_screen_that_never_stands_is_not_passed_off_as_the_frame(self):
        self.freeze(moves=range(1, 99))
        f = self.cmd({'op': 'step', 'scale': 3}, 'a')['frames'][0]
        self.assertNotIn('saved', f)
        self.assertIn('did not stand still', f['unsaved'])
        self.assertTrue(f['exact'], f)   # the step itself was exact
        self.nothing_left()

    def test_the_held_screen_is_rendered_again_for_somebody_elses_request(self):
        """look --scale native: the control server writes the request and reads the answer, the runner only has it rendered"""
        fs, dh = self.freeze(deaf={1})
        self.cmd({'op': 'step'}, 'a')
        b = B.page_now(self.path)
        (self.frames / 'frostline-native-shot.req').write_text('77 3\n')
        r = self.cmd({'op': 'render'}, 'b')
        self.assertEqual((r['ok'], r['index']), (True, 0), r)
        self.assertTrue((self.frames / 'frostline-native-shot-77.json').exists())   # left for the one who asked
        self.assertEqual(dh.renders, [b] * 3)   # no device time passed; the first of the two had not heard of it
        s = self.cmd({'op': 'step', 'n': 2}, 'c')
        self.assertEqual((s['index'], s['frame_exact'], s['changed']), (2, True, True), s)
        fs.SHARP_ASKED_S = 0.01
        self.assertIn('nobody asked', self.cmd({'op': 'render'}, 'd')['error'])
        self.assertEqual(self.status()['state'], 'frozen')

    def test_displayhost_answers_before_the_frame_of_the_same_render(self):
        """what the runner relies on, in genuine_ca_output.m: the request is looked at before the damage query and the render of the
        frame (so the picture is of the render before), a file's wake makes the next look a real one, and every step renders"""
        body = SOURCE[SOURCE.index('- (NSDictionary *)renderReservedRoot:'):]
        sync, shot = body.index('cvstep_synchronize('), body.index('[self renderNativeShot:root]')
        self.assertTrue(sync < shot < body.index('cvdmg_collect(c,') < body.index('_renderDisplayLayer('))
        self.assertRegex(SOURCE, r'void cv_gca_pacing_wake\(void\) \{.*\n    __atomic_store_n\(&cvNativeCheckNS,0,')
        self.assertIn('if(cvstep_rendering())want=YES;', SOURCE)
        self.assertIn(B.FrameStep.NATIVE_REQ, re.search(r'#define CV_NATIVE_REQ "(.*)"', SOURCE).group(1))


for name in [n for n in dir(B.InteractiveTests) if n.startswith('test_')]:   # only the cases above: the others run in their own file
    setattr(Sharp, name, None)


if __name__ == '__main__':
    unittest.main()
