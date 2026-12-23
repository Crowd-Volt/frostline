"""DisplayHost looks for a graphics card once when there is none, and every time when there is one (genuine_ca_output.m, cvcard_device).

QuartzCore asks Metal for the card for every picture an app takes of a view. MEASURED on 26.5: 3 of the 12 ms of the picture a navigation
bar takes of itself at each push and pop, about 9 ms more for the first after a start. The decision's C is compiled here by the host's
compiler; the pinned call is held against the table.
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_card_search"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'runtime/arm-genuine-ca/genuine_ca_output.m'
TABLE = ROOT / 'runtime/ui-runtime-inputs/dh_cache_pins/23F77.json'
CC = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
HARNESS = r'''
#include <stdatomic.h>
#include <stdio.h>
%s
static int asked,cards[8],n;
static void *metal(void) {int c=cards[asked<n?asked:n-1];asked++;return c?&cards[0]:NULL;}
int main(int argc,char **argv) {   /* argv: Metal's answer to its first, second ... question; QuartzCore asks as often */
    for(int i=1;i<argc;i++)cards[n++]=argv[i][0]=='1';
    cvcard.ask=metal;
    for(int i=1;i<argc;i++)printf("%%d",cvcard_device()!=NULL);
    printf(" %%d\n",asked);
    return 0;
}
'''


@unittest.skipUnless(SOURCE.is_file() and CC, 'needs the runtime sources and a C compiler')
class CardSearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = SOURCE.read_text()

    def ask(self, *cards: int) -> str:
        """what QuartzCore hears, question by question, and how often Metal was asked"""
        piece = self.text[self.text.index('/* cvcard-begin'):self.text.index('/* cvcard-end */')]
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / 'card.c', Path(folder) / 'card'
            source.write_text(HARNESS % piece)
            subprocess.run([CC, '-std=gnu11', '-Wall', '-Werror', '-o', program, source], check=True, capture_output=True, text=True)
            return subprocess.run([program, *map(str, cards)], check=True, capture_output=True, text=True).stdout.strip()

    def test_no_card_is_looked_for_once(self) -> None:
        self.assertEqual(self.ask(0, 0, 0, 0), '0000 1')

    def test_a_card_is_asked_for_every_time(self) -> None:
        self.assertEqual(self.ask(1, 1, 1), '111 3')

    def test_a_card_that_goes_away_is_not_handed_out_again(self) -> None:
        self.assertEqual(self.ask(1, 0, 1), '100 2')

    def test_the_call_and_its_target_are_the_pinned_ones(self) -> None:
        site = next(s for s in json.loads(TABLE.read_text())['sites'] if s['id'] == 'card.search-call')
        offset, word = int(site['offset'], 16), int(site['words'][0], 16)
        self.assertEqual(word >> 26, 0b100101)   # bl
        self.assertEqual(bytes.fromhex(site['bytes']), word.to_bytes(4, 'little'))
        found = re.search(r'cvcard\.ask=\(void \*\)\(\(uintptr_t\)base\+(0x[0-9a-f]+)\);', self.text)
        self.assertEqual(int(found[1], 16), offset + 4 * (word & 0x3ffffff))
        self.assertIn(f'cvdmg_island(base,{site["offset"]},0x{word:08x}u,(void *)cvcard_device)', self.text)


if __name__ == '__main__':
    unittest.main()
