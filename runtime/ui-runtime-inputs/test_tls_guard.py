"""The guard that answers a read of a thread's own variable without a fault (guards/tls19.m) knows the libdyld of every iOS whose places
the core has (canon/darling/tpidrro-pins). One that it does not know is slow, not wrong: nothing else says so."""
from pathlib import Path
import json
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent / 'guards/tls19.m'
PINS = Path(__file__).resolve().parents[2] / 'canon/darling/tpidrro-pins'
HEADER = '''#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define MH_MAGIC_64 0xfeedfacfu
#define LC_UUID 0x1bu
struct mach_header_64 {uint32_t magic,cpu,sub,type,ncmds,size,flags,reserved;};
struct load_command {uint32_t cmd,cmdsize;};
struct uuid_command {uint32_t cmd,cmdsize;unsigned char uuid[16];};
'''
MAIN = '''
int main(int n,char **v){(void)n;static uint64_t image[64];FILE *f=fopen(v[1],"rb");if(!f||!fread(image,1,sizeof(image),f))return 2;fclose(f);
 const struct build *b=build_of((const void*)image);if(b)printf("%s %x %s",b->name,b->first,b->sha256?b->sha256:"-");return 0;}
'''


def rows():
    """{build: (uuid, first, sha256 or -)} of every libdyld that the core's table has"""
    out = {}
    for file in sorted(PINS.glob('*.json')):
        pin = json.loads(file.read_text())
        site = next(s for s in pin['sites'] if s['role'] == 'tlv_get_addr')
        image = pin['images'][site['image']]
        sha = '-' if image['root_path'].startswith('@cache/') else image['sha256']
        out[pin['build']] = (bytes.fromhex(image['uuid'].replace('-', '')), site['first'], sha)
    return out


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class TLSGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory()
        cls.addClassCleanup(held.cleanup)
        cls.dir = Path(held.name)
        text = SOURCE.read_text()
        code = text[text.index('static const struct build {'):text.index('struct desc {')]
        (cls.dir / 't.c').write_text(HEADER + code + MAIN)
        subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined', '-o', cls.dir / 't', cls.dir / 't.c'], check=True)

    def ask(self, uuid, magic=0xfeedfacf):
        segment = struct.pack('<II', 0x19, 72) + bytes(64)   # the id is not the first command
        image = struct.pack('<8I', magic, 0x0100000c, 0, 6, 2, 96, 0, 0) + segment + struct.pack('<II', 0x1b, 24) + uuid
        (self.dir / 'image').write_bytes(image)
        return subprocess.run([self.dir / 't', self.dir / 'image'], capture_output=True, text=True, check=True).stdout

    def test_each_ios_of_the_core_is_known_by_its_library_with_its_place(self):
        self.assertLessEqual({'23F77', '24B8117', '24B91016s', '24C64'}, set(rows()))
        for build, (uuid, first, sha) in rows().items():
            with self.subTest(build):
                self.assertEqual(self.ask(uuid), '%s %x %s' % (build, first, sha))

    def test_another_library_is_left_alone(self):
        uuid = rows()['24B8117'][0]
        self.assertEqual(self.ask(uuid[:15] + bytes([uuid[15] ^ 1])), '')
        self.assertEqual(self.ask(uuid, magic=0xfeedface), '')

    def test_a_library_that_is_a_file_is_known_by_its_digest_too_and_every_place_comes_from_the_row(self):
        text = SOURCE.read_text()
        install = text[text.index('static void install_tls(void){'):]
        self.assertIn('if(!b || (b->sha256&&!digest_matches(path,b->sha256)))', install)
        self.assertLess(install.index('refused image'), install.index('expected'))
        self.assertIsNone(re.search(r'base\+0x', install))   # 26.5's numbers stood here
        # the word that is replaced, the one it goes back to and the function that is tried afterwards are the row's
        self.assertIn('memcmp((void*)(base+b->first),expected', install)
        self.assertIn('entry=base+b->first+4;', install)
        self.assertIn('bd=(intptr_t)(base+b->first+16)-(intptr_t)back;', install)
        self.assertIn('tlv=(void*)(base+b->first);', install)


if __name__ == '__main__':
    unittest.main()
