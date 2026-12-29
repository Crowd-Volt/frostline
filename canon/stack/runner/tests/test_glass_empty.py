"""Which glass is left alone because all its effects are off (runtime/arm-display/glass/glass_ca.c fg_empty_glass). Apple's zoom transition
keeps such a glass, the size of the growing page, over the whole movement. Three pieces are cut out of the source and compiled on the host: the rule
between its two marks, the reader of the app's P line, and the part of the render that asks the rule. The render tree's objects are laid out in
memory as the display host reads them. Both inputs below are what a phone wrote during a zoom (iOS 26.5, light): the filter of one picture, and the
app's own P line."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'
GLASS = RUNTIME / 'arm-display/glass'
TREE = RUNTIME / 'arm-genuine-ca/scene_tap_qc.h'
FILTER = ('14d=0 14e=0 14f=0 151=1 152=1 153=1 154=0 155=0 156=0 157=0 15a=0 15b=0 15c=0 15d=0 15e=0 15f=0 160=0 161=0 162=0 163=0 164=0 166=1 167=0 '
          '176=0 177=0,0,0,0,0 178=1 179=1 17a=0 182=0 183=0 187=1.2 18b=0 18c=0 195=0 196=0 199=0 19b=0 19c=0 19d=0 19e=1 19f=0 1a1=0 1a2=0 1a5=0 '
          '1a7=1 1a8=1 1a9=0 1aa=0 1ab=0,8 1ac=0 1ad=0 1ae=0 1af=-').split()
TOLD = ('BlurRadius=0 FaceColorMatrixBlack=0 FaceColorMatrixWhite=1 FaceColorMatrixSaturation=1 FaceColorMatrixFillColor=1,1,1,0 FaceOpacity=0 '
        'InnerRefractionAmount=0 InnerRefractionHeight=0 OuterRefractionAmount=0 OuterRefractionHeight=0 RefractionOpacity=0 BleedAmount=0 BleedHeight=0 '
        'BleedOpacity=0 BleedBlurRadius=0 BleedColorMatrixWhite=1 BleedColorMatrixBlack=0 BleedColorMatrixSaturation=1 BlurOpacity0=0 BlurOpacity1=0 '
        'BlurOpacity2=0 BlurOpacity3=0 BlurOpacity4=0 BlurDistance0=0 BlurDistance1=0 BlurDistance2=0 BlurDistance3=0 BlurDistance4=0 ShadowOpacity=0 '
        'SDRShadowOpacity=0 ShadowRadius=0 ShadowAmount=0 ShadowHeight=0 SDRHoldingToneWhite=1 Clamp=1 src=uikit').split()
HINT = {'have': 1, 'tinted': 0, 'tintm': 0, 'ktint': 0, 'highlight': 1, 'key': 0, 'fill': 0}
QC = tuple('QC_' + n for n in 'START GB_RENDER GB_VTABLE VB_RENDER VB_VTABLE GAUSS_RENDER KVA_GET_FLOAT'.split())
LEAST = 0.0005   # the hint writes four digits, and half of one of the 255 levels is 0.002
PIECES = r'''
static fg_hint fg_hints[24];
static void read_words(char *line, fg_hint *cur) {
    if (0) {
    %s}
}
static int drawn;
static void render(const char *kva, int best) {
    int flat = 1; float scale = 1, cx0 = 0, cy0 = 0, cw = 402, ch = 874, H = 80;
    %s(void)H; drawn = 1;
}
'''
MAIN = r'''
/* main BUILD HINT-NUMBERS -- FILTER-WORDS -- P-LINE: what the rule says of the glass, then whether the render left it alone. Group 0 is the same glass with the other word about "off" */
int main(int argc, char **argv) {
    fg_hint g; memset(&g, 0, sizeof(g)); int i = 2, n = 0; fg_q = &fg_builds[atoi(argv[1])]; static char kva[0x18 + 8 * 80], item[80][0x20], value[80][0x18 + 8 * 8];
    g.n = 1; g.mat.have = atoi(argv[i++]); g.tinted = atoi(argv[i++]); g.tintm = atoi(argv[i++]); g.ktint = atoi(argv[i++]); g.highlight = atoi(argv[i++]);
    g.lights[0].color[3] = strtof(argv[i++], NULL); g.lights[1].color[3] = strtof(argv[i++], NULL);
    for (i++; strcmp(argv[i], "--"); i++, n++) {
        char *p; RD(uint32_t, item[n], 0x10) = strtoul(argv[i], &p, 16); RD(char *, item[n], 0x18) = value[n]; RD(char *, kva, 0x18 + 8 * n) = item[n];
        for (uint32_t k = 0; *p && strcmp(p, "=-"); k++) { RD(double, value[n], 0x18 + 8 * k) = strtod(p + 1, &p); RD(uint32_t, value[n], 0x10) = k + 1; }
    }
    RD(uint32_t, kva, 0x10) = n;
    if (g.mat.have) read_words(argv[i + 1], &g);
    fg_hints[1] = g; fg_hints[0] = g; fg_hints[0].mat.off = !g.mat.off;
    render(n ? kva : NULL, 1);
    printf("%d %d\n", fg_empty_glass(&g, n ? kva : NULL), !drawn);
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
@unittest.skipUnless((GLASS / 'glass_ca.c').is_file(), 'runtime sources are outside this copy')
class EmptyGlassTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.source = (GLASS / 'glass_ca.c').read_text()
        rule = cls.cut('/* fg-empty-begin', '/* fg-empty-end */').split('*/', 1)[1]
        read = re.search(r'^#define RD\(.*$', cls.source, re.M)[0]
        words = cls.cut("} else if (line[0] == 'P' && cur) {", "} else if (line[0] == 'H' && cur) {")
        call = cls.cut('if (flat) {   /* glass-4', 'if (best < 0) {\n        /* lab 2 glass phase L')
        program = Path(cls.dir.name) / 'empty.c'
        heads = ''.join(f'#include {h}\n' for h in ('"glass_cpu.h"', '<math.h>', '<stdio.h>', '<stdlib.h>', '<string.h>'))
        build = cls.cut('struct fg_build {', 'static const struct fg_build *fg_build_of(') + cls.cut('static const struct fg_build *fg_q', '#define SF(o)')   # what the numbers of a build are, and which one runs
        program.write_text('#define %s 0\n' * len(QC) % QC + heads + read + '\n' + build + rule + PIECES % (words, call) + MAIN)
        cls.exe = program.with_suffix('')
        build = subprocess.run(['cc', '-std=gnu11', '-O1', '-Wall', '-Werror', '-I', str(GLASS), str(program), '-o', str(cls.exe), '-lm'], capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)

    @classmethod
    def cut(cls, first, end):
        """The source from one text up to another, each of which stands in it once in this order."""
        start = cls.source.index(first)
        return cls.source[start : cls.source.index(end, start)]

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def empty(self, inputs=None, told=None, build=0, **hint):
        words = [build, *map(str, {**HINT, **hint}.values()), '--', *(FILTER if inputs is None else inputs), '--', 'P ' + ' '.join(TOLD if told is None else told)]
        run = subprocess.run([str(self.exe), *map(str, words)], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        rule, left = run.stdout.split()
        self.assertEqual(rule, left, 'the render does what the rule says of this glass')
        return rule == '1'

    def moved(self, words):
        """Every way to move one number of one word by the least that shows, up and down."""
        for i, word in enumerate(words):
            name, _, text = word.partition('=')
            if name == 'src' or text == '-':
                continue
            numbers = text.split(',')
            for k in [3] if len(numbers) >= 4 else range(len(numbers)):   # of a colour only the last, how much of it there is
                for by in (LEAST, -LEAST):
                    other = [*numbers]
                    other[k] = f'{float(numbers[k]) + by:.6g}'
                    if name != '187':
                        yield f'{name}[{k}] {by:+}', [*words[:i], f'{name}={",".join(other)}', *words[i + 1 :]]

    def test_the_glass_of_a_zoom_is_empty(self):
        self.assertTrue(self.empty())
        self.assertTrue(self.empty(list(reversed(FILTER))), 'the order of the inputs says nothing')

    def test_the_numbers_are_ios_26_5s_and_say_nothing_of_another_build(self):
        """In iOS 27.2 the same numbers are other inputs."""
        self.assertTrue(self.empty(build=0))
        self.assertFalse(self.empty(build=1))

    def test_the_same_glass_in_dark_appearance_is_empty(self):
        """In dark it differs in one input, and in no other way: how the edge glow blends, of which there is none."""
        for blend, same in (('1', True), ('0', True), (str(LEAST), False), ('0.5', False), ('0.9995', False), ('-1', False)):
            with self.subTest(blend):
                self.assertEqual(self.empty([f'153={blend}' if w.startswith('153=') else w for w in FILTER]), same)
        for name, inputs in self.moved(['153=0' if w.startswith('153=') else w for w in FILTER]):
            with self.subTest(f'dark, {name}'):
                self.assertFalse(self.empty(inputs))

    def test_the_least_of_any_effect_in_this_picture_brings_the_glass_back(self):
        cases = list(self.moved(FILTER))
        self.assertGreater(len(cases), 100)
        for name, inputs in cases:
            with self.subTest(name):
                self.assertFalse(self.empty(inputs))

    def test_the_least_of_any_effect_the_app_is_on_its_way_to_brings_the_glass_back(self):
        cases = list(self.moved(TOLD))
        self.assertGreater(len(cases), 60)
        for name, told in cases:
            with self.subTest(name):
                self.assertFalse(self.empty(told=told))

    def test_an_input_that_is_missing_or_twice_or_not_known_brings_the_glass_back(self):
        for i, word in enumerate(FILTER):
            with self.subTest(word):
                self.assertFalse(self.empty(FILTER[:i] + FILTER[i + 1 :]))
                self.assertFalse(self.empty(FILTER[:i] + FILTER[i + 1 :] + [FILTER[i - 1]]))
                self.assertFalse(self.empty([*FILTER, word]))
        self.assertFalse(self.empty(['164=0,0' if w == '164=0' else w for w in FILTER]), 'two numbers where there is one')
        self.assertFalse(self.empty(['164=nan' if w == '164=0' else w for w in FILTER]))
        self.assertFalse(self.empty([*FILTER, '1b0=0']))
        self.assertFalse(self.empty([*FILTER[:-1], '1b0=0']))
        self.assertFalse(self.empty([]))
        self.assertFalse(self.empty(told=[*TOLD, 'TintColor=0,0,0,0']))
        self.assertFalse(self.empty(told=[*TOLD, 'BlurRadius=']))

    def test_a_shadow_colour_counts_only_when_there_is_some_of_it(self):
        self.assertTrue(self.empty([*FILTER, '1a6=0,0,0,0,0']))
        self.assertFalse(self.empty([*FILTER, f'1a6=0,0,0,{LEAST},0']))

    def test_the_limit_for_brighter_than_white_may_be_any_but_below_white(self):
        for limit, same in (('1', True), ('3.55346', True), ('0.9995', False)):
            self.assertEqual(self.empty([f'187={limit}' if w.startswith('187=') else w for w in FILTER]), same)

    def test_a_tint_a_highlight_or_no_word_from_the_app_brings_the_glass_back(self):
        for change in ({'have': 0}, {'tinted': 1}, {'tintm': 1}, {'ktint': 1}, {'highlight': 0}, {'key': LEAST}, {'fill': LEAST}):
            with self.subTest(str(change)):
                self.assertFalse(self.empty(**change))

    @unittest.skipUnless(TREE.is_file(), 'the render tree reader is outside this copy')
    def test_the_table_is_the_render_trees_own_list(self):
        listed = re.search(r'stq_fp_glass\[\] = \{(.*?)\};', TREE.read_text(), re.S)[1]
        tree = {(int(a, 16), name, int(n)) for a, n, name in re.findall(r'\{(0x[0-9a-f]+), (\d+), [01], "input(\w+)"\}', listed)}
        text = self.source.split('fg_off[] = {', 1)[1].split('};', 1)[0]
        for name, atom in re.findall(r'(FG_OFF_\w+) = (0x[0-9a-f]+)', self.source):
            text = text.replace(name, atom)
        self.assertEqual({(int(a, 16), name, int(n)) for a, name, n in re.findall(r'\{(0x[0-9a-f]+), "(\w+)", (\d+), ', text)}, tree)


if __name__ == '__main__':
    unittest.main()
