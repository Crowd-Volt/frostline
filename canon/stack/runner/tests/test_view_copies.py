"""A copy of a view (snapshotView) is drawn whole: DisplayHost's clip box is for its own render only (genuine_ca_output.m, cvdmg_own).

QuartzCore draws an app's copies in the function that draws our frame, and the damage islands sit inside it. They gave every update our
box: 402 pixels wide, the rows of the last frame. MEASURED on 26.5: a 600x390 px copy came out 402x114, and an app that opens a card from
copies showed the rest black. The decision's C is compiled here by the host's compiler; the islands' order is held in the source.
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_view_copies"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[4] / 'runtime/arm-genuine-ca/genuine_ca_output.m'
CC = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
HARNESS = r'''
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
static void bounds(const void *shape,int32_t *b) {memcpy(b,shape,16);}   /* a shape is its bounds here */
static struct { void (*shapeBounds)(const void *,int32_t *); _Atomic uint64_t ask; void *_Atomic own; _Atomic unsigned others,othersNew; }
    cvdmg={.shapeBounds=bounds};
%s
int main(void) {   /* a line: the size we asked for (0 0: no render of ours in flight), the update's address, its target's size */
    unsigned w,h;unsigned long upd;int tw,th;
    while(scanf("%%u %%u %%lu %%d %%d",&w,&h,&upd,&tw,&th)==5){int32_t shape[4]={0,0,tw,th};
        atomic_store(&cvdmg.ask,(uint64_t)w<<32|h);int ours=cvdmg_own((void *)upd,shape);
        printf("%%d %%lu %%u\n",ours,(unsigned long)atomic_load(&cvdmg.own),atomic_exchange(&cvdmg.othersNew,0));}
    return 0;
}
'''


@unittest.skipUnless(SOURCE.is_file() and CC, 'needs the runtime sources and a C compiler')
class ViewCopies(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = SOURCE.read_text()

    def decide(self, *lines: str) -> list[str]:
        piece = self.text[self.text.index('/* cvdmg-own-begin'):self.text.index('/* cvdmg-own-end */')]
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / 'own.c', Path(folder) / 'own'
            source.write_text(HARNESS % piece)
            subprocess.run([CC, '-std=gnu11', '-Wall', '-Werror', '-o', program, source], check=True, capture_output=True, text=True)
            return subprocess.run([program], input='\n'.join(lines), check=True, capture_output=True, text=True).stdout.splitlines()

    def test_only_the_render_we_asked_for_is_ours(self) -> None:
        self.assertEqual(self.decide(
            '402 874 4096 402 874',       # our frame
            '402 874 4096 600 390',       # a copy drawn while our frame waits, at the same place on the server's stack
            '0 0 4096 402 874',           # a copy of our frame's size while we draw nothing (a 1x device)
            '1206 2622 8192 1206 2622',   # our native render
        ), ['1 4096 0', '0 0 1', '0 0 1', '1 8192 0'])

    def body(self, head: str) -> str:
        start = self.text.index(head)
        return self.text[start:self.text.index('\n}\n', start)]

    def test_the_islands_ask_first(self) -> None:
        self.assertRegex(self.body('static void cvdmg_union('),
                         r'\{\n    if\(!cvdmg_own\(\(char \*\)slot-0x10,fullShape\)\)\{cvdmg\.unite\(slot,fullShape\);return;\}')
        post = self.body('static void cvdmg_post(')
        self.assertLess(post.index('atomic_compare_exchange_strong(&cvdmg.own,&own,NULL)'), post.index('cvclk.next='))
        self.assertIn('atomic_load(&cvdmg.own)==update', self.body('static int cvDemandRaster('))

    def test_every_render_of_ours_says_so(self) -> None:
        calls = [m.start() for m in re.finditer(r'_renderDisplayLayer\(_port', self.text)]
        self.assertEqual(len(calls), 2)
        for call in calls:
            before, after = self.text[call - 400:call], self.text[call:call + 260]
            self.assertRegex(before, r'atomic_store\(&cvdmg\.ask,\(uint64_t\)(_width|W)<<32\|')
            self.assertIn('atomic_store(&cvdmg.ask,0);', after)


if __name__ == '__main__':
    unittest.main()
