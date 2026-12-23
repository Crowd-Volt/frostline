"""Where DisplayHost's damage history finds QuartzCore's functions, by build (genuine_ca_output.m, cvdmg_builds).

Without its places the display draws every picture whole and reports each as "all of the screen changed". MEASURED on 27.3: Back was called
settled a second late, and six pushes and Backs cost the display 7.2 processor seconds, not 2.8. The table's C is compiled here by the host's compiler.
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_damage_places"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'runtime/arm-genuine-ca/genuine_ca_output.m'
PINS = ROOT / 'runtime/ui-runtime-inputs/dh_cache_pins/23F77.json'
CC = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
FIELDS = ('begin2', 'addContext', 'bounds', 'seed', 'finish', 'allowHosted', 'lock', 'unlock', 'nextTime', 'shapeBounds', 'unite', 'invalidate',
          'dtor', 'unionCall', 'dtorCall', 'rasterLoad', 'rasterCall', 'rasterSlot')
HARNESS = r'''
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
%s
int main(int count,char **names) {   /* for each build asked for: its fields, then the words that must stand at its places; or "none" */
    for(int i=0;i<=count;i++) {
        const struct cvdmg_places *p=cvdmg_find(i==count?NULL:names[i]);
        if(!p){puts("none");continue;}
        const uint32_t *f=&p->begin2;for(int k=0;k<%d;k++)printf("%%x ",f[k]);
        printf("%%x %%x %%x\n",cvdmg_bl(p->unionCall,p->unite),cvdmg_bl(p->dtorCall,p->dtor),cvdmg_ldr(p->rasterSlot));
    }
    return 0;
}
'''
# cvdmg_install up to its first look at QuartzCore, and the demand mode's two functions, as they stand in the source, on a made-up image
RUN = r'''
#include <errno.h>
#include <math.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifndef EPROTO
#define EPROTO 100
#endif
typedef struct {const char *runtime;} fl_anchor_row;
static fl_anchor_row mapped;static int asked;
#define FL_ANCHOR(name,base) (mapped.runtime?&mapped:NULL)
#define RTLD_DEFAULT NULL
static void *dlsym(void *image,const char *name) {(void)image;(void)name;asked++;return NULL;}
static struct {void *begin2,*addContext,*bounds,*seed,*finish,*allowHosted,*lock,*unlock,*nextTime,*shapeBounds,*mediaTime,*dtor;_Atomic int hooked;void *_Atomic own;
    int mode,pad,flip,prevMode,settleMs,boxTop,animShape,undrawnOff;} cvdmg;
static struct {int armed,skipped,installed;} cvDemand;
static uint64_t nowNS(void) {return 0;}
static int cvDemandPage(uint64_t now) {(void)now;return 0;}
%s
static const struct cvdmg_places *cvdmg_at;
static int cvdmg_hook(const void *base) {(void)base;return 0;}
static int cvdmg_post(void) {return 0;}
static uint32_t site,word;
static int cvdmg_island(const void *base,uint32_t at,uint32_t expected,void *fn) {(void)base;(void)fn;site=at;word=expected;return 0;}
%s
static int slot;
#define F(n) static int f##n(void *a,void *b,void *c,void *d,uint32_t e,uint32_t f) {(void)a;(void)b;(void)c;(void)d;(void)e;(void)f;slot=n;return 7;}
F(0x1d8) F(0x1e0) F(0x1e8) F(0x1f8) F(0x200) F(0x208)
int main(int count,char **names) {
    static uint32_t image[0x280000/4];void *vtable[80]={0},*server=vtable;
    vtable[0x1d8/8]=(void *)f0x1d8;vtable[0x1e0/8]=(void *)f0x1e0;vtable[0x1e8/8]=(void *)f0x1e8;
    vtable[0x1f8/8]=(void *)f0x1f8;vtable[0x200/8]=(void *)f0x200;vtable[0x208/8]=(void *)f0x208;
    (void)count;mapped.runtime=*names[1]?names[1]:NULL;
    int error=cvdmg_install(image,NULL);
    printf("%%d %%d %%d ",cvdmg_at!=NULL,error==EPROTO,asked);
    for(int right=0;right<2;right++) {   /* another word at the raster's place, then the one that belongs there */
        if(cvdmg_at)image[cvdmg_at->rasterLoad/4]=right?cvdmg_ldr(cvdmg_at->rasterSlot):cvdmg_ldr(cvdmg_at->rasterSlot)^(1u<<10);
        site=word=0;cvDemandInstall(image);printf("%%d %%x %%x ",cvDemand.installed,site,word);
    }
    if(cvdmg_at)cvDemandRaster(&server,NULL,NULL,NULL,0,0);
    printf("%%x\n",slot);return 0;
}
'''


def function(text: str, head: str) -> str:
    """A C function of the source as it stands, from its first line to the brace that closes it at the line's start."""
    body = text[text.index(head):]
    return body[:body.index('\n}\n') + 3]


@unittest.skipUnless(SOURCE.is_file() and CC, 'needs the runtime sources and a C compiler')
class DamagePlaces(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = SOURCE.read_text()
        cls.table = cls.text[cls.text.index('/* cvdmg-places-begin'):cls.text.index('/* cvdmg-places-end */')]

    def find(self, *names: str) -> list[dict | None]:
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / 'places.c', Path(folder) / 'places'
            source.write_text(HARNESS % (self.table, len(FIELDS)))
            subprocess.run([CC, '-std=gnu11', '-Wall', '-Werror', '-o', program, source], check=True, capture_output=True, text=True)
            lines = subprocess.run([program, *names], check=True, capture_output=True, text=True).stdout.splitlines()
        lines = lines[1:]   # argv[0] is no build
        keys = (*FIELDS, 'union word', 'dtor word', 'load word')
        return [None if line == 'none' else dict(zip(keys, (int(w, 16) for w in line.split()), strict=True)) for line in lines]

    def test_26_5_has_the_places_and_words_of_the_pin_table(self) -> None:
        row = self.find('ios-26.5-23F77')[0]
        sites = {s['id']: s for s in json.loads(PINS.read_text())['sites']}
        for name, place, word in (('damage.union-call', 'unionCall', 'union word'), ('damage.update-dtor-call', 'dtorCall', 'dtor word'),
                                  ('demand.raster-slot', 'rasterLoad', 'load word'), ('demand.raster-call', 'rasterCall', None),
                                  ('damage.shape-get-bounds', 'shapeBounds', None)):
            self.assertEqual(row[place], int(sites[name]['offset'], 16), name)
            if word:
                self.assertEqual(row[word], int(sites[name]['words'][0], 16), name)

    def test_27_2_has_the_words_that_stand_in_apples_cache(self) -> None:
        row = self.find('ios-27.2-24B8117')[0]
        self.assertEqual([row[k] for k in ('union word', 'dtor word', 'load word')], [0x97ff8159, 0x97fa63d1, 0xf9410129])   # READ at the three places

    def test_every_row_is_whole(self) -> None:
        names = re.findall(r'\{"(ios-[^"]+)"', self.table)
        self.assertGreaterEqual(len(names), 2)
        for name, row in zip(names, self.find(*names), strict=False):
            self.assertTrue(all(row[f] for f in FIELDS), name)   # a place left out is 0
            self.assertEqual(row['rasterSlot'] % 8, 0, name)
            self.assertEqual(row['rasterCall'] - row['rasterLoad'], 24, name)   # the load and the call belong together

    def test_a_build_without_a_row_is_refused(self) -> None:
        self.assertEqual(self.find('ios-27.9-99Z999'), [None, None])   # and no name at all

    def run_with(self, build: str) -> list[str]:
        """[row found, refused, names asked of QuartzCore, (raster hook on, its place, the word it replaces) for a wrong and the right word, slot called]"""
        parts = [function(self.text, head) for head in ('static int cvdmg_install(', 'static int cvDemandRaster(', 'static void cvDemandInstall(')]
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / 'run.c', Path(folder) / 'run'
            source.write_text(RUN % (self.table, '\n'.join(parts)))
            subprocess.run([CC, '-std=gnu11', '-w', '-o', program, source], check=True, capture_output=True, text=True)
            return subprocess.run([program, build], check=True, capture_output=True, text=True).stdout.split()

    def test_an_unknown_build_gets_no_other_builds_row(self) -> None:
        for build in ('ios-27.9-99Z999', ''):   # a build without a row; a QuartzCore nobody knows
            self.assertEqual(self.run_with(build), ['0', '1', '0', '0', '0', '0', '0', '0', '0', '0'], build)   # refused, nothing asked, nothing written or called

    def test_the_raster_is_hooked_and_called_where_the_row_says(self) -> None:
        for build, slot in (('ios-26.5-23F77', '1e0'), ('ios-27.2-24B8117', '200')):
            place = '%x' % self.find(build)[0]['rasterCall']
            found, _, _, *rest = self.run_with(build)
            self.assertEqual(found, '1', build)
            self.assertEqual(rest[:3], ['0', '0', '0'], build)   # another word stands at the raster's load: nothing is replaced
            self.assertEqual(rest[3:], ['1', place, 'd63f0120', slot], build)   # blr x9 is replaced, and the call goes through this build's slot

    def test_a_refused_build_is_asked_before_any_place_is_used(self) -> None:
        body = self.text[self.text.index('static int cvdmg_install('):]
        body = body[:body.index('\n}\n')]
        self.assertLess(body.index('if(!(cvdmg_at=cvdmg_find('), body.index('DSYM(begin2'))
        clock = self.text[self.text.index('static int cvclk_install('):]
        self.assertIn('if(!cvdmg_at || !cvclk.nextTime', clock[:clock.index('\n}\n')])
        demand = self.text[self.text.index('static void cvDemandInstall('):]
        self.assertIn('int error=cvdmg_at && ', demand[:demand.index('\n}\n')])


if __name__ == '__main__':
    unittest.main()
