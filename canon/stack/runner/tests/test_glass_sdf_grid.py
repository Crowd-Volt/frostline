"""np1 2a: runtime/arm-display/glass/sdf_grid.h, the distance grid a contents-mode CASDFElementLayer's shape is carried in
(glass_hint.m writes it, glass_ca.c reads it, glass_cpu.c samples it). Compiled and driven on the host (cc). The regression: the
popover background's SDF element reached DisplayHost as a bare rect with unknown corners and was drawn as a capsule over the
padded box, whose end arcs cut each corner (S17-YOLO's model picker, every plain launch). No Apple frameworks or Darling."""
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parents[3] / 'runtime/arm-display'   # in the repository; a buildkit-only copy has no runtime sources

PAD, BW, BH, R = 35.0, 350.0, 497.75, 34.0   # the popover body in its padded element, corner radius (circular here)
EW, EH = BW + 2 * PAD, BH + 2 * PAD


def body_sdf(x, y):
    """signed distance (points) to the rounded body, in element points from the top-left"""
    cx, cy = PAD + BW / 2, PAD + BH / 2
    qx, qy = abs(x - cx) - (BW / 2 - R), abs(y - cy) - (BH / 2 - R)
    return math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - R


def fnv64(b):
    h = 1469598103934665603
    for c in b:
        h = ((h ^ c) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def grid_file(gw=None, gh=None, magic=b'FGSD', version=1, ew=EW, eh=EH):
    gw = gw or int(math.ceil(EW / 2)) + 1
    gh = gh or int(math.ceil(EH / 2)) + 1
    vals = []
    for j in range(gh):
        for i in range(gw):
            d = body_sdf(i * EW / (gw - 1), j * EH / (gh - 1))
            vals.append(max(-32768, min(32767, round(d * 8))))
    return magic + struct.pack('<BBBBIIff', version, 0, 0, 0, gw, gh, ew, eh) + struct.pack('<%dh' % len(vals), *vals)


PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include "glass/sdf_grid.h"
/* argv: FILE ID (hex) then quads "px py x y w h y_up" -> prints the parse code, then "d nx ny" per point */
int main(int argc, char **argv) {
    FILE *f = fopen(argv[1], "rb"); if (!f) return 2;
    static unsigned char b[FG_GRID_MAX_BYTES + 64]; size_t n = fread(b, 1, sizeof(b), f); fclose(f);
    fg_grid g; memset(&g, 0, sizeof(g));
    int r = fg_grid_parse(b, n, strtoull(argv[2], NULL, 16), &g);
    printf("%d\n", r);
    for (int i = 3; r == 0 && i + 6 < argc; i += 7) {
        float nx, ny, d = fg_grid_sdf(&g, (float)atof(argv[i]), (float)atof(argv[i + 1]), (float)atof(argv[i + 2]), (float)atof(argv[i + 3]),
                                      (float)atof(argv[i + 4]), (float)atof(argv[i + 5]), atoi(argv[i + 6]), &nx, &ny);
        printf("%.4f %.4f %.4f\n", d, nx, ny);
    }
    if (r == 0) fg_grid_free(&g);
    return 0;
}
'''


CACHE_PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include "glass/sdf_grid_cache.h"
/* argv: DIR then tokens: "P" closes a parse (prints "pass LOADS BYTES DEFERRED") and starts the next, "F<hex>" looks an id up
 * (prints "find 0|1"), "<hex>" loads it (prints "load CODE") */
static fg_grid_cache c;
int main(int argc, char **argv) {
    const char *const dirs[] = {"/nonexistent-np1", argv[1]};
    fg_grid_cache_pass(&c);
    for (int i = 2; i < argc; i++) {
        if (!strcmp(argv[i], "P")) { printf("pass %d %zu %d\n", c.pass_loads, c.pass_bytes, c.deferred); fg_grid_cache_pass(&c); }
        else if (argv[i][0] == 'F') printf("find %d\n", fg_grid_cache_find(&c, strtoull(argv[i] + 1, NULL, 16)) != NULL);
        else printf("load %d\n", fg_grid_cache_load(&c, strtoull(argv[i], NULL, 16), dirs, 2));
    }
    for (int i = 0; i < FG_GRIDS; i++) fg_grid_free(&c.g[i]);
    return 0;
}
'''


@unittest.skipUnless((DISPLAY / 'glass/sdf_grid.h').is_file(), 'needs the runtime sources (a buildkit-only copy has none)')
@unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
class SdfGridTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        src, cls.exe = d / 't.c', d / 't'
        csrc, cls.cache_exe = d / 'c.c', d / 'c'
        src.write_text(PROGRAM)
        csrc.write_text(CACHE_PROGRAM)
        for s, exe in ((src, cls.exe), (csrc, cls.cache_exe)):
            build = subprocess.run(['cc', '-std=c11', '-D_DEFAULT_SOURCE', '-Wall', '-Wextra', '-Werror', '-g',
                                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', str(DISPLAY), str(s),
                                    '-o', str(exe), '-lm'], capture_output=True, text=True)
            assert build.returncode == 0, build.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_grid(self, data, want=None, points=()):
        p = Path(self.tmp.name) / 'g.bin'
        p.write_bytes(data)
        argv = [str(self.exe), str(p), '%016x' % (fnv64(data) if want is None else want)]
        for q in points:
            argv += [str(v) for v in q]
        out = subprocess.run(argv, capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.split('\n')
        return int(lines[0]), [tuple(map(float, x.split())) for x in lines[1:] if x]

    def test_the_corner_stays_round_where_the_capsule_cut_it(self):
        # drawn over the padded element's rect at 3 px per point, as glass_ca.c hands fg_shape_sdf its shapes
        x, y, s = -9.0 * 3, 73.0 * 3, 3.0
        def px(ux, uy):
            return (x + ux * s, y + uy * s, x, y, EW * s, EH * s, 0)
        c45 = PAD + R - R / math.sqrt(2)                      # the arc's 45 degree point (top-left corner)
        pts = [px(PAD + BW / 2, PAD + BH / 2),                # centre
               px(c45, c45),                                  # on the corner arc
               px(PAD + 2, PAD + 2),                          # inside the corner's square, outside the arc
               px(PAD + 41, PAD + 3),                         # inside the body where the 210 pt capsule arc left it bare
               px(PAD + BW, PAD + BH / 2),                    # on the right edge
               px(-20, -20)]                                  # outside the grid box
        r, got = self.run_grid(grid_file(), points=pts)
        self.assertEqual(r, 0)
        want = [body_sdf(PAD + BW / 2, PAD + BH / 2), 0.0, body_sdf(PAD + 2, PAD + 2), body_sdf(PAD + 41, PAD + 3), 0.0]
        for (d, _, _), w in zip(got, want):
            self.assertAlmostEqual(d / s, w, delta=0.35)
        self.assertGreater(got[2][0], 0)                      # the corner square outside the arc is outside the glass
        self.assertLess(got[3][0], 0)                         # and the body under the old capsule cut is inside it
        self.assertAlmostEqual(got[4][1], 1.0, places=2)      # the right edge's normal points right
        self.assertAlmostEqual(got[1][1], -math.sqrt(0.5), delta=0.05)   # the arc's normal points out of the corner
        self.assertAlmostEqual(got[1][2], -math.sqrt(0.5), delta=0.05)
        self.assertGreater(got[5][0] / s, body_sdf(0, 0))     # beyond the box: at least the edge value plus the gap

    def test_rows_run_bottom_up_when_the_destination_does(self):
        x, y, s = 0.0, 0.0, 1.0
        top = (PAD + BW / 2, PAD + 1, x, y, EW, EH, 0)
        top_up = (PAD + BW / 2, EH - (PAD + 1), x, y, EW, EH, 1)
        r, got = self.run_grid(grid_file(), points=[top, top_up])
        self.assertEqual(r, 0)
        self.assertAlmostEqual(got[0][0], got[1][0], places=3)
        self.assertAlmostEqual(got[0][2], -1.0, places=2)     # y down: up is -y
        self.assertAlmostEqual(got[1][2], 1.0, places=2)      # y up: up is +y

    def test_a_file_that_is_not_the_named_grid_is_refused(self):
        good = grid_file()
        self.assertEqual(self.run_grid(good, want=fnv64(good) ^ 1)[0], -6)            # another id: replaced or foreign
        self.assertEqual(self.run_grid(good[:-2])[0], -4)                             # truncated
        self.assertEqual(self.run_grid(good[:24])[0], -4)                             # header only
        self.assertEqual(self.run_grid(grid_file(magic=b'FGSX'))[0], -2)
        self.assertEqual(self.run_grid(grid_file(version=2))[0], -2)
        thin = b'FGSD' + struct.pack('<BBBBIIff', 1, 0, 0, 0, 1, 40, EW, EH) + bytes(2 * 40)
        self.assertEqual(self.run_grid(thin)[0], -3)
        big = b'FGSD' + struct.pack('<BBBBIIff', 1, 0, 0, 0, 1025, 2, EW, EH) + bytes(2 * 1025 * 2)
        self.assertEqual(self.run_grid(big)[0], -3)
        self.assertEqual(self.run_grid(grid_file(ew=0.0))[0], -5)
        self.assertEqual(self.run_grid(grid_file(ew=float('nan')))[0], -5)
        self.assertEqual(self.run_grid(b'FGSD')[0], -1)

    def grids(self, name, n, gw=8, gh=8):
        # n distinct valid grid files in a fresh directory; returns (dir, [id hex])
        d = Path(self.tmp.name) / name
        d.mkdir()
        ids = []
        for k in range(n):
            data = b'FGSD' + struct.pack('<BBBBIIff', 1, 0, 0, 0, gw, gh, EW, EH) + struct.pack('<h', k) + bytes(2 * gw * gh - 2)
            h = '%016x' % fnv64(data)
            (d / ('frostline-glass-sdf-%s.bin' % h)).write_bytes(data)
            ids.append(h)
        return d, ids

    def run_cache(self, d, tokens):
        out = subprocess.run([str(self.cache_exe), str(d)] + tokens, capture_output=True, text=True, timeout=60,
                             env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(out.returncode, 0, out.stderr)
        return [x.split() for x in out.stdout.split('\n') if x]

    def test_a_normal_working_set_loads_over_two_parses_then_reads_nothing(self):
        # SEC-2740 F2: 9 ids thrashed the 8-slot cache, every parse reread every file
        d, ids = self.grids('normal', 9)
        got = self.run_cache(d, ids + ['P'] + ids + ['P'] + ids + ['P'] + ids + ['P'])
        loads = [x for x in got if x[0] == 'load']
        passes = [x for x in got if x[0] == 'pass']
        self.assertEqual([int(x[1]) for x in loads[:9]], [0] * 6 + [1] * 3)    # 6 read, 3 left for the next parse
        self.assertEqual(passes[0][1:], ['6', str(6 * (24 + 128)), '1'])
        self.assertEqual(passes[1][1], '3')
        self.assertEqual(passes[1][3], '0')
        self.assertEqual([int(x[1]) for x in loads[9:]], [0] * 27)
        self.assertEqual(passes[2][1:], ['0', '0', '0'])                         # nothing read again
        self.assertEqual(passes[3][1:], ['0', '0', '0'])

    def test_a_parse_reads_at_most_two_mib(self):
        # SEC-2740 F1: a hint naming many max-size grids is read a few files per parse
        d, ids = self.grids('big', 7, gw=512, gh=512)
        got = self.run_cache(d, ids + ['P'])
        size = 24 + 2 * 512 * 512
        self.assertEqual([int(x[1]) for x in got[:7]], [0] * 4 + [1] * 3)
        self.assertEqual(got[7][1:], ['4', str(4 * size), '1'])

    def test_the_least_recently_used_grid_goes_first_and_refusals_are_remembered(self):
        d, ids = self.grids('lru', 33)
        toks = []
        for k in range(0, 32, 6):
            toks += ids[k:min(k + 6, 32)] + ['P']             # the first 32 fill the cache
        toks += ['F' + ids[0], ids[32], 'P', 'F' + ids[0], 'F' + ids[1], 'F' + ids[32]]
        missing = '%016x' % 0x1234
        os.symlink(d / ('frostline-glass-sdf-%s.bin' % ids[5]), d / ('frostline-glass-sdf-%016x.bin' % 0x99))
        toks += [missing, missing, '%016x' % 0x99, 'P']
        got = self.run_cache(d, toks)
        finds = [x[1] for x in got if x[0] == 'find']
        self.assertEqual(finds, ['1', '1', '0', '1'])     # ids[0] used again stays; ids[1] was the oldest and went for ids[32]
        tail = got[-4:]
        self.assertEqual(tail[0], ['load', '-8'])          # no such file
        self.assertEqual(tail[1], ['load', '-8'])          # remembered: not tried again
        self.assertEqual(tail[2], ['load', '-8'])          # a symlink is not followed
        self.assertEqual(tail[3][1], '2')                  # the remembered refusal cost no second attempt


if __name__ == '__main__':
    unittest.main()
