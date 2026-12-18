"""scene_tap.h's SHA-256: the ARMv8 instruction path (st_sha_blocks_arm) gives the digest of the plain one (st_sha_block).

Every host checks the plain path (built with ST_SHA_SOFT) against FIPS 180-4's known answers and hashlib. An arm64 host
with the sha2 instructions also builds the instruction path and checks it the same way, size by size, against both: whole
blocks, every tail around a block edge, a message fed in odd pieces (the buffered block), and 16 MiB, at -O0 and at -O2 (how
DisplayHost is built). Elsewhere that half is skipped, and says so. Both paths take zero blocks at a page nobody may read
and leave the state as it was.
"""
import hashlib
import os
import platform
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

CC = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
HEADER = Path(__file__).resolve().parents[4] / 'runtime/arm-genuine-ca/scene_tap.h'

DRIVER = r'''
#include <stdio.h>
#include <sys/mman.h>
#include "scene_tap.h"
static void hex(const uint8_t *d, size_t n) { for (size_t i = 0; i < n; i++) printf("%02x", d[i]); }
/* byte j of a test message: (j % 256) * 7 + j / 256 */
static uint8_t *msg(size_t n) { uint8_t *p = (uint8_t *)malloc(n ? n : 1); for (size_t j = 0; j < n; j++) p[j] = (uint8_t)((j % 256) * 7 + j / 256); return p; }
int main(int argc, char **argv) {
#ifdef ST_SHA_ARM
    printf("arm 1\n");
#else
    printf("arm 0\n");
#endif
    { /* zero blocks read and write nothing, even at a page nobody may read */
      uint8_t *none = (uint8_t *)mmap(NULL, 4096, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
      st_sha s; uint32_t was[8]; st_sha_init(&s); memcpy(was, s.h, sizeof was);
      if (none == MAP_FAILED) { printf("zero nomap\n"); return 1; }
#ifdef ST_SHA_ARM
      st_sha_blocks_arm(s.h, none, 0);
#else
      st_sha_blocks(&s, none, 0);
#endif
      printf("zero %s\n", memcmp(was, s.h, sizeof was) ? "changed" : "ok"); }
    static const char *kat[] = {"", "abc", "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"};
    for (int i = 0; i < 3; i++) { st_sha s; uint8_t d[32]; st_sha_init(&s); st_sha_add(&s, kat[i], strlen(kat[i])); st_sha_end(&s, d);
                                  printf("kat %d ", i); hex(d, 32); printf("\n"); }
    { st_sha s; uint8_t d[32], a[1000]; memset(a, 'a', sizeof a); st_sha_init(&s);   /* a million 'a', 1000 at a time */
      for (int i = 0; i < 1000; i++) st_sha_add(&s, a, sizeof a);
      st_sha_end(&s, d); printf("kat 3 "); hex(d, 32); printf("\n"); }
    for (int i = 1; i < argc; i++) {
        size_t n = (size_t)strtoull(argv[i], NULL, 10); uint8_t *p = msg(n), d[32], e[32], f[16];
        st_sha s; st_sha_init(&s); st_sha_add(&s, p, n); st_sha_end(&s, d);
        st_sha t; st_sha_init(&t);   /* in pieces of 1, 7, 13, 64, 100, ...: the buffered block, then whole blocks again */
        static const size_t piece[] = {1, 7, 13, 64, 100, 3, 200};
        for (size_t at = 0, k = 0; at < n; k++) { size_t m = piece[k % 7]; if (m > n - at) m = n - at; st_sha_add(&t, p + at, m); at += m; }
        st_sha_end(&t, e);
        st_image_hash(0, (uint32_t)n, 1, p, n, f);
        printf("size %zu ", n); hex(d, 32); printf(" "); hex(e, 32); printf(" "); hex(f, 16); printf("\n");
        free(p);
    }
    return 0;
}
'''

KAT = [
    'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    '248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1',
    'cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0',
]
# every tail around one and two block edges (55/56: the length no longer fits the last block), odd tails, 16 MiB and past it
SIZES = [0, 1, 2, 55, 56, 57, 63, 64, 65, 111, 112, 119, 120, 127, 128, 129, 191, 192, 193, 1000, 4097, 65537,
         16 << 20, (16 << 20) + 13]


def message(n):
    chunks = [bytes(((i * 7) + c) & 255 for i in range(256)) for c in range(256)]
    whole, tail = divmod(n, 256)
    return b''.join(chunks[c & 255] for c in range(whole)) + chunks[whole & 255][:tail]


def arm_sha2_host():
    if platform.machine() not in ('aarch64', 'arm64'):
        return False
    try:
        feats = next((l for l in Path('/proc/cpuinfo').read_text().splitlines() if l.startswith('Features')), '')
    except OSError:
        return False
    return 'sha2' in feats.split()


class SceneTapSha(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not CC:
            raise unittest.SkipTest('no C compiler')
        cls.tmp = tempfile.mkdtemp(prefix='scene-tap-sha-')
        drv = os.path.join(cls.tmp, 'drv.c')
        Path(drv).write_text(DRIVER)
        cls.want = {n: hashlib.sha256(message(n)).hexdigest() for n in SIZES}
        cls.drv = drv

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def build(self, name, flags, opt='-O0'):
        exe = os.path.join(self.tmp, name)
        subprocess.run([CC, '-std=c11', '-D_GNU_SOURCE', opt, '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', *flags,
                        '-I', str(HEADER.parent), self.drv, '-o', exe], check=True, env={'PATH': os.environ.get('PATH', '/usr/bin:/bin')})
        out = subprocess.run([exe, *map(str, SIZES)], capture_output=True, text=True, check=True, env={}).stdout.splitlines()
        return out

    def check(self, out, arm):
        self.assertEqual(out[0], 'arm %d' % arm)
        self.assertEqual(out[1], 'zero ok')
        self.assertEqual([l.split()[2] for l in out[2:6]], KAT)
        rows = out[6:]
        self.assertEqual(len(rows), len(SIZES))
        for n, row in zip(SIZES, rows):
            _, size, whole, pieces, image = row.split()
            self.assertEqual(int(size), n)
            self.assertEqual(whole, self.want[n], n)
            self.assertEqual(pieces, self.want[n], n)
            head = b'FLI1' + bytes([0]) + struct.pack('<II', n, 1)
            self.assertEqual(image, hashlib.sha256(head + message(n)).hexdigest()[:32], n)

    def test_the_plain_path_gives_the_known_answers(self):
        self.check(self.build('soft', ['-DST_SHA_SOFT']), 0)

    def test_the_arm_instruction_path_gives_the_plain_paths_digest(self):
        if not arm_sha2_host():
            self.skipTest('needs an arm64 host with the sha2 instructions (this is %s); the plain path is checked above'
                          % platform.machine())
        soft = self.build('soft', ['-DST_SHA_SOFT'])
        for opt in ('-O0', '-O2'):
            with self.subTest(opt=opt):
                arm = self.build('arm' + opt, ['-march=armv8-a+crypto'], opt)
                self.check(arm, 1)
                self.assertEqual(arm[1:], soft[1:])


if __name__ == '__main__':
    unittest.main()
