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
