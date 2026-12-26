"""What the phone says of each glass it drew (runtime/arm-display/glass/glass_said.h) and how the scene feed carries it
(runtime/arm-genuine-ca/scene_glass.h). Both are compiled on the host. The driver notes passes as fg_gb_render does, lets the tap describe a small
tree with a glass in it, and prints the messages the ring would get; they are read with test_scene_tap's own FLS1 decoder."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_scene_tap as tap  # noqa: E402

RUNTIME = HERE.parents[3] / 'runtime'
SAID = RUNTIME / 'arm-display/glass/glass_said.h'

DRIVER = r'''
#include <stdio.h>
#include <stdlib.h>
#include "scene_glass.h"
static st_tap T; static stg_state S; static fg_said_table G; static st_buf M;
static void put(int rc) { if (rc != 1) { printf("none %d\n", rc); return; } printf("msg "); for (size_t i = 0; i < M.n; i++) printf("%02x", M.p[i]); printf("\n"); }
static int badge;   /* a backdrop without a glass, at the address a glass had */
/* the tree: a root (1) with a glass (kind 6, layer 0x6000) and a plain layer (0x7000) */
static void walk(double media, int with) {
    st_commit_begin(&T, media); uint32_t root, a, b, ids[2]; unsigned n = 0;
    st_node_begin(&T, 9, 0x5000, 0, 1, &root);
    if (with) { st_node_begin(&T, 9, 0x6000, with, 7, &a); if (T.cur) T.nodes[T.cur - 1].glass = !badge; st_node_end(&T, 0); ids[n++] = a; }
    st_node_begin(&T, 9, 0x7000, 0, 7, &b); st_node_end(&T, 0); ids[n++] = b;
    st_node_begin(&T, 9, 0x5000, 0, 1, &root); st_kids(&T, ids, n); st_node_end(&T, 0); st_ctx_root(&T, 9, root);
    put(st_commit_end(&T, 9, &M));
}
static fg_said pass(uint64_t layer, uint32_t gen, int drawn, float x) {
    fg_said s; memset(&s, 0, sizeof s); s.layer = layer; s.gen = gen; s.drawn = drawn;
    if (drawn) { s.n = 2; s.hh = 44; s.smooth = 3; s.shape[0][0] = x; s.shape[0][2] = 54; s.shape[1][3] = 44; s.shape[1][8] = 1; s.face[1] = 0.5f; s.clamp = 1.07f; s.luma = s.luma_to = 0.5f; }
    return s;
}
int main(int argc, char **argv) {
    const char *what = argv[1]; (void)argc; st_tap_init(&T);
    if (!strcmp(what, "layer")) {   /* a node, the copy of its layer while it is animated, their handle, the committed layer */
        static uint64_t node[8], copy[32], own[32], handle[8];
        node[3] = (uint64_t)(uintptr_t)copy; copy[19] = own[19] = (uint64_t)(uintptr_t)handle; handle[2] = (uint64_t)(uintptr_t)own;
        printf("%d", fg_said_layer(node) == (uint64_t)(uintptr_t)own); node[3] = (uint64_t)(uintptr_t)own; printf(" %d", fg_said_layer(node) == (uint64_t)(uintptr_t)own);
        own[19] = 0; printf(" %d", fg_said_layer(node) == (uint64_t)(uintptr_t)own); node[3] = 0; printf(" %d", fg_said_layer(node) == 0);
        node[3] = 0x31; printf(" %d %d\n", fg_said_layer(node) == 0x31, fg_said_layer(NULL) == 0); return 0;
    }
    if (!strcmp(what, "note")) {   /* passes "layer gen drawn" one by one, then the table */
        for (int i = 2; i + 2 < argc; i += 3) { fg_said s = pass(strtoul(argv[i], 0, 0), (uint32_t)strtoul(argv[i + 1], 0, 0), atoi(argv[i + 2]), 0); fg_said_note(&G, &s); }
        for (int i = 0; i < FG_SAID_MAX; i++) if (G.said[i].layer) printf("%llu:%u:%d ", (unsigned long long)G.said[i].layer, G.said[i].gen, G.said[i].drawn);
        printf("\n"); return 0;
    }
    if (!strcmp(what, "many")) { for (int i = 1; i <= 40; i++) { fg_said s = pass(0x1000u * (unsigned)i, 0xfffffff0u + (unsigned)i, 1, 0); fg_said_note(&G, &s); }
        for (int i = 0; i < FG_SAID_MAX; i++) printf("%llu ", (unsigned long long)G.said[i].layer >> 12);
        printf("\n"); return 0; }
    /* a script of the feed: "walk M K" (the glass as kind K, 0: gone), "say M DRAWN X", "luma M IS TO", "tint BITS", "odd N", "cap", "soft SIGMA", "drop" (a snapshot is due), "send M" */
    fg_said s = pass(0x6000, 1, 1, 10);
    for (int i = 1; i < argc; i++) {
        const char *w = argv[i];
        if (!strcmp(w, "walk")) { double m = atof(argv[++i]); walk(m, atoi(argv[++i])); }
        else if (!strcmp(w, "say")) { int d = atoi(argv[++i]); s = pass(0x6000, s.gen + 1, d, (float)atof(argv[++i])); fg_said_note(&G, &s); }
        else if (!strcmp(w, "other")) { fg_said o = pass(0x7000, s.gen, 1, 1); fg_said_note(&G, &o); }
        else if (!strcmp(w, "luma")) { s.luma = (float)atof(argv[++i]); s.luma_to = (float)atof(argv[++i]); s.gen++; fg_said_note(&G, &s); }
        else if (!strcmp(w, "tint")) { s.has_tint = 1; s.tinted = (uint32_t)atoi(argv[++i]); s.tint[18] = 0.3f; s.tint[20] = 0.25f; s.gen++; fg_said_note(&G, &s); }
        else if (!strcmp(w, "odd")) { s.odd = atoi(argv[++i]); s.gen++; fg_said_note(&G, &s); }
        else if (!strcmp(w, "cap")) { s.has_cap = 1; s.cap[2] = 402; s.gen++; fg_said_note(&G, &s); }
        else if (!strcmp(w, "soft")) { fg_said o; memset(&o, 0, sizeof o); o.layer = 0x6000; o.gen = ++s.gen; o.drawn = 2; o.soft[2] = 402; o.soft[4] = (float)atof(argv[++i]); fg_said_note(&G, &o); }
        else if (!strcmp(w, "badge")) badge = 1;
        else if (!strcmp(w, "drop")) T.snapshot = 1;
        else if (!strcmp(w, "send")) { M.n = 0; put(stg_commit(&S, &T, &G, atof(argv[++i]), 9, &M)); }
        else return 2;
    }
    printf("told %llu\n", (unsigned long long)S.told);
    st_tap_free(&T); free(M.p); return 0;
}
'''


@unittest.skipUnless(tap.CC, 'no host cc')
@unittest.skipUnless(SAID.is_file(), 'runtime sources are outside this copy')
class GlassSaid(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='glass-said-')
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        src = Path(cls.tmp, 'driver.c')
        src.write_text(DRIVER)
        cls.exe = os.path.join(cls.tmp, 'driver')
        subprocess.run([tap.CC, '-std=c11', '-D_GNU_SOURCE', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-Wno-missing-field-initializers',
                        '-fsanitize=address,undefined', '-I', str(RUNTIME / 'arm-genuine-ca'), str(src), '-o', cls.exe, '-lm'], check=True)
        cls.group = staticmethod(tap.group)

        def group(r, bit):
            if bit != 28:
                return cls.group(r, bit)
            shape, n = r.str(), r.u8()
            pairs = [(r.str(), tap.fvalue(r)) for _ in range(n)]
            assert len(dict(pairs)) == n, 'a name twice'
            return {'shape': shape, **dict(pairs)}
        tap.group = group
        cls.addClassCleanup(setattr, tap, 'group', cls.group)

    def run_driver(self, *words):
        return subprocess.run([self.exe, *map(str, words)], capture_output=True, text=True, check=True).stdout.splitlines()

    def feed(self, *words):
        """each step's message: None, or (tag, media, {node: its sdf group}, the other operations)"""
        out = []
        for line in self.run_driver(*words)[:-1]:
            if line.startswith('none'):
                self.assertEqual(line, 'none 0')
                out.append(None)
                continue
            [(tag, _, media, _, ops)] = tap.messages([bytes.fromhex(line[4:])])
            sdf = {o[1]: o[2][28] for o in ops if o[0] == 'PROPS' and 28 in o[2]}
            out.append((tag, media, sdf, [o for o in ops if o[0] != 'PROPS']))
        return out

    def test_whose_glass(self):
        """the committed layer through the animated copy's handle; without a handle the layer itself; no layer, no word"""
        self.assertEqual(self.run_driver('layer'), ['1 1 1 1 1 1'])

    def test_a_pass_that_drew_it_counts_in_its_render(self):
        note = lambda *p: self.run_driver('note', *p)[0].split()   # noqa: E731
        self.assertEqual(note(8, 1, 1, 8, 1, 0), ['8:1:1'])      # drawn, then a repeat that left it: drawn
        self.assertEqual(note(8, 1, 0, 8, 1, 1), ['8:1:1'])
        self.assertEqual(note(8, 1, 1, 8, 2, 0), ['8:2:0'])      # the next render left it plain
        self.assertEqual(note(8, 1, 1, 16, 1, 0, 0, 1, 1), ['8:1:1', '16:1:0'])
        self.assertEqual(note(8, 4294967295, 1, 8, 0, 0), ['8:0:0'])

    def test_the_longest_unsaid_makes_room(self):
        kept = {int(x) for x in self.run_driver('many')[0].split()}
        self.assertEqual(kept, set(range(9, 41)))   # over the render count's turn from 2^32 to 0 too

    def test_told_once_and_again_when_it_moves(self):
        a = self.feed('walk', 5, 6, 'say', 1, 10, 'send', 5.5, 'send', 5.6, 'say', 1, 12, 'send', 5.75)
        self.assertEqual([x and x[0] for x in a], ['SNAPSHOT', 'COMMIT', None, 'COMMIT'])
        tag, media, sdf, rest = a[1]
        self.assertEqual((media, rest, len(sdf)), (5.5, [], 1))
        [g] = sdf.values()
        self.assertEqual(set(g), {'shape', 'n', 's0', 's1', 'm', 'l'})
        self.assertEqual((g['shape'], g['n'], g['s0'], g['s1']), ('drawn', 2, (10, 0, 54, 0, 0, 0, 0, 0, 0), (0, 0, 0, 44, 0, 0, 0, 0, 1)))
        self.assertEqual(len(g['m']), 18)
        self.assertEqual([round(x, 3) for x in g['m']], [44, 0, 3, 0, 0.5, *[0] * 12, 1.07])
        self.assertEqual(g['l'], (0.5, 0.5, 5, 0.5))
        self.assertEqual([x['s0'][0] for x in a[3][2].values()], [12])

    def test_left_plain(self):
        a = self.feed('walk', 5, 6, 'say', 0, 0, 'send', 5.5, 'say', 1, 10, 'send', 5.6, 'say', 0, 0, 'send', 5.7)
        self.assertEqual([list(x[2].values())[0].get('n') for x in a[1:]], [0, 2, 0])
        self.assertEqual(list(a[1][2].values()), [{'shape': 'drawn', 'n': 0}])

    def test_a_soft_edge(self):
        a = self.feed('walk', 5, 6, 'soft', 2, 'send', 5.5, 'send', 5.6, 'soft', 0.5, 'send', 5.7, 'say', 0, 0, 'send', 5.8)
        self.assertEqual([x and list(x[2].values()) for x in a[1:]], [[{'shape': 'drawn', 'n': 0, 'v': (0, 0, 402, 0, 2)}], None,
                                                                      [{'shape': 'drawn', 'n': 0, 'v': (0, 0, 402, 0, 0.5)}], [{'shape': 'drawn', 'n': 0}]])

    def test_the_rest_of_it(self):
        a = self.feed('walk', 5, 6, 'tint', 2, 'odd', 1, 'cap', 'send', 5.5)
        [g] = a[1][2].values()
        self.assertEqual((g['odd'], g['c'], len(g['t']), g['t'][20], g['t'][21]), (1, (0, 0, 402, 0), 22, 0.25, 2))

    def test_brightness_is_told_as_a_line(self):
        """0.45 in 250 ms towards its goal: told when the goal is another one or the line is left, not at every render"""
        a = self.feed('walk', 5, 6, 'luma', 0.2, 0.65, 'send', 5, 'luma', 0.29, 0.65, 'send', 5.05, 'luma', 0.65, 0.65, 'send', 5.4,
                      'luma', 0.65, 0.4, 'send', 5.5, 'luma', 0.56, 0.4, 'send', 5.55, 'luma', 0.56, 0.4, 'send', 5.6)
        self.assertEqual([x and [round(v, 3) for v in list(x[2].values())[0]['l']] for x in a[1:]],
                         [[0.2, 0.65, 5, 0], None, None, [0.65, 0.4, 5, 0.5], None, [0.56, 0.4, 5, 0.6]])

    def test_only_a_glass_the_stream_knows(self):
        self.assertEqual(self.feed('say', 1, 10, 'send', 5), [None])                                      # before the first snapshot
        self.assertEqual(self.feed('walk', 5, 6, 'send', 5.5)[1], None)                                     # nothing drawn yet
        self.assertEqual(self.feed('walk', 5, 6, 'other', 'send', 5.5)[1], None)                          # another kind of layer at that address
        a = self.feed('walk', 5, 6, 'say', 1, 10, 'walk', 6, 0, 'send', 6.5, 'walk', 7, 6, 'send', 7.5)   # gone, then a new node of that layer
        self.assertEqual((a[2], a[4][0], len(a[4][2])), (None, 'COMMIT', 1))
        a = self.feed('walk', 5, 6, 'say', 1, 10, 'walk', 6, 0, 'badge', 'walk', 7, 6, 'send', 7.5)      # gone, and its address goes to a blurred badge
        self.assertIsNone(a[3])

    def test_a_new_stream_hears_it_again(self):
        a = self.feed('walk', 5, 6, 'say', 1, 10, 'send', 5.5, 'drop', 'send', 5.6, 'walk', 6, 6, 'send', 6.5)
        self.assertEqual([x and x[0] for x in a], ['SNAPSHOT', 'COMMIT', None, 'SNAPSHOT', 'COMMIT'])
        self.assertEqual(list(a[1][2].values())[0]['s0'], list(a[4][2].values())[0]['s0'])

    def test_time_never_goes_back(self):
        a = self.feed('walk', 5, 6, 'say', 1, 10, 'send', 4.9, 'send', 0, 'send', 5)
        self.assertEqual([x and x[1] for x in a], [5, None, None, 5])

    def test_the_code_asks_before_it_speaks(self):
        """both sides hold the size of the words, and the phone stays silent on a QuartzCore other than the one the places were read in"""
        ca, out = (RUNTIME / p for p in ('arm-display/glass/glass_ca.c', 'arm-genuine-ca/genuine_ca_output.m'))
        ca, out = ca.read_text(), out.read_text()
        self.assertIn('return fg_said_on && size == sizeof(fg_said) ? &fg_said_all : NULL;', ca)
        self.assertIn('fg_said_on = fg_said_known(', ca)
        self.assertIn('cvst.said(sizeof(fg_said))', out)
        self.assertEqual(out.count('cvst_drawn(cvclk.on?cvclk.media:0,_context.contextId);'), 2)


if __name__ == '__main__':
    unittest.main()
