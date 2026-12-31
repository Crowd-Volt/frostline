"""DisplayHost's checks for an iOS build whose frameworks exist only in Apple's library cache (cached_images.py, cached_images.h).

The rows: every place a source checks has one in every build, under the same method's name, and the header holds exactly them.
The header: compiled into a host program (stub Mach-O headers, no Apple SDK) with rows made up here, against a made-up library cache.
An image without rows answers as if the header did not exist: that is the default runtime, and what keeps its checks as they were."""
import copy
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNTIMES = Path(__file__).resolve().parents[1]
REPO = RUNTIMES.parents[2]
sys.path.insert(0, str(RUNTIMES))
import cached_images as C   # noqa: E402

CC = shutil.which('cc')
BASE_BOARD, QUARTZ = C.PRIVATE % ('BaseBoard', 'BaseBoard'), C.QUARTZCORE

STUBS = {'mach-o/loader.h': r'''
#include <stdint.h>
#define MH_MAGIC_64 0xfeedfacfu
#define LC_UUID 0x1b
struct mach_header_64 { uint32_t magic; int32_t cputype, cpusubtype; uint32_t filetype, ncmds, sizeofcmds, flags, reserved; };
struct load_command { uint32_t cmd, cmdsize; };
struct uuid_command { uint32_t cmd, cmdsize; uint8_t uuid[16]; };
''', 'CommonCrypto/CommonDigest.h': r'''
#include <stdint.h>
#include <string.h>
#define CC_SHA256_DIGEST_LENGTH 32
static uint32_t sha_r(uint32_t x, int n) { return x >> n | x << (32 - n); }
/* one block is enough: 32 bytes */
static unsigned char *CC_SHA256(const void *data, uint32_t n, unsigned char *out) {
    static const uint32_t k[64] = {@K@};
    uint32_t h[8] = {@H@}, w[64], v[8]; unsigned char b[64] = {0};
    memcpy(b, data, n); b[n] = 0x80; b[62] = (unsigned char)(n * 8 >> 8); b[63] = (unsigned char)(n * 8);
    for (int i = 0; i < 16; i++) w[i] = (uint32_t)b[4*i] << 24 | b[4*i+1] << 16 | b[4*i+2] << 8 | b[4*i+3];
    for (int i = 16; i < 64; i++) w[i] = w[i-16] + w[i-7] + (sha_r(w[i-15],7) ^ sha_r(w[i-15],18) ^ w[i-15] >> 3) + (sha_r(w[i-2],17) ^ sha_r(w[i-2],19) ^ w[i-2] >> 10);
    memcpy(v, h, 32);
    for (int i = 0; i < 64; i++) {
        uint32_t t = v[7] + (sha_r(v[4],6) ^ sha_r(v[4],11) ^ sha_r(v[4],25)) + ((v[4] & v[5]) ^ (~v[4] & v[6])) + k[i] + w[i];
        uint32_t u = (sha_r(v[0],2) ^ sha_r(v[0],13) ^ sha_r(v[0],22)) + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
        memmove(v + 1, v, 28); v[4] += t; v[0] = t + u;
    }
    for (int i = 0; i < 8; i++) { h[i] += v[i]; for (int j = 0; j < 4; j++) out[4*i+j] = (unsigned char)(h[i] >> (24 - 8*j)); }
    return out;
}
'''}

# the made-up cache is read from a file into memory; each question is one line on stdin, each answer one line on stdout
PROGRAM = r'''
#include "cached_images.h"
#include <stdio.h>
#include <stdlib.h>
static unsigned char *cache; static size_t size;
const void *_dyld_get_shared_cache_range(size_t *length) { *length = size; return size ? cache : NULL; }
int main(int argc, char **argv) {
    FILE *f = fopen(argv[1], "rb"); cache = calloc(1, 1 << 20); size = argc > 2 ? 0 : fread(cache, 1, 1 << 20, f);
    if (argc > 2) (void)!fread(cache, 1, 1 << 20, f);
    char word[16], path[200]; unsigned long image, a, b;
    while (scanf("%15s", word) == 1) {
        if (!strcmp(word, "offset") && scanf("%lx %lx", &image, &a) == 2) printf("0x%lx\n", (unsigned long)fl_cached_offset(cache + image, a));
        else if (!strcmp(word, "at") && scanf("%lx %lx %lx", &image, &a, &b) == 3) printf("%d\n", fl_cached_at(cache + image, a, cache + image + b));
        else if (!strcmp(word, "there") && scanf("%lx %lx %lx", &image, &a, &b) == 3) printf("%d\n", fl_cached_there(cache + image, a, cache + image + b));
        else if (!strcmp(word, "code") && scanf("%lx %lx %lx", &image, &a, &b) == 3) printf("%d\n", fl_cached_code_same(cache + image, a, cache + image + b));
        else if (!strcmp(word, "is") && scanf("%lx %199s", &image, path) == 2) printf("%d\n", fl_cached_is(fl_cached_image_at(cache + image), path));
        else if (!strcmp(word, "path") && scanf("%199s", path) == 1) { const struct fl_cached_image *i = fl_cached_path(path); printf("%s\n", i ? i->build : "file"); }
        else return 9;
    }
    return 0;
}
'''


def primes():
    n, found = 2, []
    while len(found) < 64:
        if all(n % p for p in found):
            found.append(n)
        n += 1
    return found


def root_bits(n, power):   # the first 32 bits of the fraction of n's square or cube root, in whole numbers
    want = n << (32 * power)
    lo, hi = 0, 1 << 40
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if mid ** power <= want else (lo, mid - 1)
    return lo & 0xffffffff


def rows():
    """Two images as cached/BUILD.json holds them: a method in both, one whose first bytes are compared, one image without a method.
    T2 is a later build with the same BaseBoard, whose code names its pages by the distances of another cache."""
    def build(name, code, quartz):
        return {'kind': 'frostline-cached-images', 'build': name, 'cache': name[1] * 32, 'images': {
            BASE_BOARD: {'uuid': '11' * 16, 'file_sha256': 'a' * 64, 'methods': [['-[A one]', '0x100', '0x240'], ['-[A two]', '0x180', '0x300', hashlib.sha256(code).hexdigest()]]},
            QUARTZ: {'uuid': quartz, 'file_sha256': 'b' * 64, 'methods': []}}}
    return {'T1': build('T1', bytes(range(32)), '22' * 16), 'T2': build('T2', bytes(range(1, 33)), '44' * 16)}


def cache(images, base=0x180000000):
    """A library cache: its header, the table of its images and the images, each a Mach-O header with a segment and its UUID."""
    names, at = bytearray(), 0x1000
    table, body = bytearray(), {}
    names_at = 0x200 + 32 * len(images)
    for install, uuid, flags in images:
        header = struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 6, 2, 72 + 24, flags, 0)
        header += struct.pack('<II', 0x19, 72) + bytes(64) + struct.pack('<II', 0x1b, 24) + bytes.fromhex(uuid)
        body[at] = header
        table += bytes.fromhex(uuid) + struct.pack('<QII', base + at, 0x1000, names_at + len(names))
        names += install.encode() + b'\0'
        at += 0x1000
    out = bytearray(at)
    out[:16] = b'dyld_v1   arm64\0'
    struct.pack_into('<QQ', out, 0x88, 0x200, len(images))
    struct.pack_into('<Q', out, 0xe0, base)
    out[0x200:0x200 + len(table)] = table
    out[names_at:names_at + len(names)] = names
    for where, header in body.items():
        out[where:where + len(header)] = header
        out[where + 0x300:where + 0x320] = bytes(range(32))   # the method that BaseBoard's second row names
    return out


CACHED = 0x80000000
IMAGES = [(BASE_BOARD, '11' * 16, CACHED), (QUARTZ, '22' * 16, CACHED), ('/usr/lib/libother.dylib', '33' * 16, CACHED), ('/a/file', '11' * 16, 0),
          ('/System/Moved/BaseBoard', '11' * 16, CACHED)]
BB, QC, OTHER, FILE, MOVED = (0x1000 * (i + 1) for i in range(5))


@unittest.skipUnless(CC, 'no C compiler')
class TheHeader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        d = Path(cls.tmp.name)
        for name, text in STUBS.items():
            (d / name).parent.mkdir(exist_ok=True)
            p = primes()
            (d / name).write_text(text.replace('@K@', ','.join('0x%xu' % root_bits(n, 3) for n in p))
                                  .replace('@H@', ','.join('0x%xu' % root_bits(n, 2) for n in p[:8])))
        (d / 'cached_images.h').write_text(C.with_block((REPO / C.HEADER).read_text(), C.c_block(rows())))
        (d / 'main.c').write_text(PROGRAM)
        r = subprocess.run([CC, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-I', str(d), str(d / 'main.c'), '-o', str(d / 'main')],
                           capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise AssertionError(r.stderr)

    def ask(self, *questions, image=None, mapped=True, said=''):
        d = Path(self.tmp.name)
        (d / 'cache').write_bytes(cache(IMAGES) if image is None else image)
        r = subprocess.run([str(d / 'main'), str(d / 'cache'), *([] if mapped else ['none'])], input='\n'.join(questions), capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.replace('frostline-kit-row refused: iOS build T1, %s: ' % BASE_BOARD, ''), said)
        return r.stdout.split()

    def test_an_image_with_rows_answers_with_this_builds_place(self):
        self.assertEqual(self.ask('offset %x 100' % BB, 'offset %x 180' % BB), ['0x240', '0x300'])

    def test_a_method_at_another_place_than_its_row_says_is_refused_in_words_once(self):
        self.assertEqual(self.ask('at %x 100 240' % BB, 'at %x 180 300' % BB, 'at %x 100 100' % OTHER, 'at %x 100 104' % OTHER, 'at %x 100 104' % FILE),
                         ['1', '1', '1', '0', '0'])   # an image without rows is refused as before, by its caller's own words
        self.assertEqual(self.ask(*['at %x 100 244' % BB] * 3, 'at %x 180 304' % BB, 'at %x 104 104' % BB, 'at %x 108 0' % BB, said=(
            '-[A one] lies at 0x244, its row says 0x240\n-[A two] lies at 0x304, its row says 0x300\nno row for the method at 0x104 of the default runtime\n')),
            ['0'] * 5 + ['1'])

    def test_a_check_the_phone_draws_without_answers_the_same_and_says_nothing(self):
        asked = ['%x 100 240' % BB, '%x 180 300' % BB, '%x 100 100' % OTHER, '%x 100 104' % OTHER, '%x 100 244' % BB, '%x 104 104' % BB]
        self.assertEqual(self.ask(*['there ' + q for q in asked]), ['1', '1', '1', '0', '0', '0'])

    def test_a_method_without_a_row_is_nowhere(self):
        self.assertEqual(self.ask('offset %x 104' % BB, 'offset %x 240' % BB, 'offset %x 100' % QC), ['0x0', '0x0', '0x0'])

    def test_an_image_without_rows_keeps_the_sources_own_numbers(self):   # the default runtime, with and without a library cache
        self.assertEqual(self.ask('offset %x 100' % OTHER, 'offset %x 104' % OTHER, 'offset %x 100' % FILE), ['0x100', '0x104', '0x100'])

    def test_the_first_bytes_are_compared_at_the_rows_place(self):
        other = cache(IMAGES)
        other[BB + 0x31f] ^= 1
        ask = ['code %x 180 300' % BB]
        self.assertEqual((self.ask(*ask), self.ask(*ask * 2, image=other, said='-[A two] begins with other bytes than its row says\n')), (['1'], ['0', '0']))
        # the right bytes elsewhere; a row that has none; no row; an image without rows
        copied = cache(IMAGES)
        copied[BB + 0x400:BB + 0x420] = bytes(range(32))
        self.assertEqual(self.ask('code %x 180 400' % BB, 'code %x 100 240' % BB, 'code %x 104 300' % BB, 'code %x 180 300' % OTHER, image=copied, said=(
            '-[A two] lies at 0x400, its row says 0x300\n-[A one] has no first bytes in its row, and this check compares them\n'
            'no row for the method at 0x104 of the default runtime\n')), ['0'] * 4)

    def test_two_builds_with_one_framework_are_told_apart_by_the_cache_that_is_mapped(self):
        ask = ['code %x 180 300' % BB, 'code %x 180 300' % BB, 'path ' + BASE_BOARD]
        later = cache(IMAGES)
        later[0x58:0x68] = bytes.fromhex('2' * 32)
        words = '-[A two] begins with other bytes than its row says\n'
        self.assertEqual(self.ask(*ask, image=later, said='frostline-kit-row refused: iOS build T2, %s: %s' % (BASE_BOARD, words)), ['0', '0', 'T2'])
        later[BB + 0x300:BB + 0x320] = bytes(range(1, 33))
        self.assertEqual(self.ask(*ask, image=later), ['1', '1', 'T2'])
        later[0x58:0x68] = bytes.fromhex('1' * 32)   # the first build's cache with the later one's bytes
        self.assertEqual(self.ask(*ask, image=later, said=words), ['0', '0', 'T1'])

    def test_a_check_that_names_one_framework_takes_no_other(self):
        self.assertEqual(self.ask('is %x %s' % (BB, 'a' * 64), 'is %x %s' % (QC, 'a' * 64), 'is %x %s' % (QC, 'b' * 64), 'is %x %s' % (OTHER, 'a' * 64)),
                         ['1', '0', '1', '0'])

    def test_a_path_is_looked_up_in_the_mapped_cache(self):
        asked = ['path ' + p for p in (BASE_BOARD, QUARTZ, '/usr/lib/libother.dylib', '/System/Moved/BaseBoard', '/Volumes/SystemRoot' + BASE_BOARD, BASE_BOARD[:-1])]
        self.assertEqual(self.ask(*asked), ['T1', 'T1', 'file', 'file', 'file', 'file'])
        self.assertEqual(self.ask(*asked, mapped=False), ['file'] * 6)

    def test_a_broken_cache_header_answers_nothing(self):
        for where, value in ((0, b'nothing'), (0x88, struct.pack('<Q', 1 << 40)), (0x90, struct.pack('<Q', 1 << 60)), (0xe0, struct.pack('<Q', 1 << 50)),
                             (0x200 + 28, struct.pack('<I', 1 << 31))):
            broken = cache(IMAGES)
            broken[where:where + len(value)] = value
            with self.subTest(hex(where)):
                self.assertEqual(self.ask('path ' + BASE_BOARD, image=broken), ['file'])


class TheRows(unittest.TestCase):
    def setUp(self):
        self.docs, self.want, self.files = C.tables(), C.wanted(), C.named_files()

    def test_every_check_has_its_row_in_every_build(self):
        self.assertTrue(self.docs)
        self.assertEqual(C.missing(self.docs, self.want, self.files), [])

    def test_the_header_holds_the_rows(self):
        text = (REPO / C.HEADER).read_text()
        self.assertEqual(C.with_block(text, C.c_block(self.docs)), text, 'run cached_images.py emit-c --write')

    def test_a_document_is_written_as_it_is_read(self):
        for build, d in self.docs.items():
            self.assertEqual(C.text_of(d), (C.ROWS / (build + '.json')).read_text())
            self.assertEqual(json.loads(C.text_of(d)), d)

    def test_a_lost_row_another_method_and_lost_bytes_are_reported(self):
        def said(change):
            docs = copy.deepcopy(self.docs)
            change(docs['24B8117']['images'])
            return C.missing(docs, self.want, self.files)

        def at(images, name):
            return next((m, r) for i in images.values() for m in [i['methods']] for r in m if r[0] == name)

        def lose(images):
            methods, row = at(images, '-[BSAuditToken realToken]')
            methods.remove(row)

        def rename(images):
            at(images, '_CARenderServerStart')[1][0] = '_CARenderServerStop'

        def bare(images):
            at(images, '-[BKSHIDEventObserver _initWithConnectionFactory:]')[1].pop()

        self.assertRegex(' '.join(said(lose)), r'no row for -\[BSAuditToken realToken\] at 0x')
        self.assertRegex(' '.join(said(rename)), r'no row for _CARenderServerStart at 0x')
        self.assertRegex(' '.join(said(bare)), r'has no sha256 of its first bytes')
        self.assertRegex(' '.join(said(lambda images: images.pop(QUARTZ))), r'no image for the framework file 674b61f7')

    def test_a_check_in_a_new_form_is_reported(self):
        with tempfile.TemporaryDirectory() as t:
            for source in (C.SCENE, C.CLIENT, *C.LOADS, C.LISTENER, C.BRIDGE, C.OUTPUT):
                (Path(t) / 'runtime' / source).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(REPO / 'runtime' / source, Path(t) / 'runtime' / source)
            self.assertEqual(C.wanted(Path(t)), self.want)
            p = Path(t) / 'runtime' / C.SCENE
            kept = p.read_text()
            p.write_text(kept + '\n/* was at 0x123456 */ // 0x123456\n#define MASK 0x12345678u\n')   # no check: a comment, and a word of eight digits
            self.assertEqual(C.wanted(Path(t)), self.want)
            p.write_text(kept)
            for source, line in ((C.OUTPUT, 'if(!newCheck(thing,_base,0x123456))return NO;'),
                                 (C.SCENE, 'static BOOL r(SEL s) { return methodOrigin("FBSScene",s,NO,0x123456); }'),
                                 (C.CLIENT, 'static BOOL r(SEL s) { return cvMethodOrigin("FBSScene", s, NO, 0x123456); }'),
                                 (C.LISTENER, 'static int r(id l,SEL s) { return [l load:"/x" class:"A" selector:s classMethod:NO offset:0x123456]; }'),
                                 (C.BRIDGE, 'static const uintptr_t next=0x123456;'),
                                 *((s, 'static BOOL r(Class c,SEL s) { return methodOrigin(c,s,NO,"v16@0:8",0X123456,nil,nil); }') for s in C.LOADS)):
                p = Path(t) / 'runtime' / source
                kept = p.read_text()
                p.write_text(f'{kept}\n{line}\n')
                with self.subTest(source), self.assertRaisesRegex(C.RowError, re.escape(source) + r': checks at 0[xX]123456 have a form'):
                    C.wanted(Path(t))
                p.write_text(kept)

    def test_rows_that_would_weaken_the_default_runtime_or_answer_twice_are_refused(self):
        def read(*docs):
            with tempfile.TemporaryDirectory() as t:
                for d in docs:
                    (Path(t) / (d['build'] + '.json')).write_text(C.text_of(d))
                return list(C.tables(Path(t)))
        ours = self.docs['24B8117']
        twin = copy.deepcopy(ours) | {'build': '24B8118'}
        self.assertEqual(read(ours, twin), ['24B8117', '24B8118'])   # a later build may carry the same framework: one UUID, one table
        for change in (lambda i: i['methods'][0].__setitem__(2, '0x23170'), lambda i: i.__setitem__('file_sha256', 'c' * 64), lambda i: i['methods'].pop()):
            other = copy.deepcopy(twin)
            change(other['images'][C.PRIVATE % ('FrontBoardServices', 'FrontBoardServices')])
            with self.assertRaisesRegex(C.RowError, r'^24B8118\.json: \S+FrontBoardServices: another table for the UUID of 24B8117\.json: '):
                read(ours, other)
        moved = copy.deepcopy(twin)   # the same places, other first bytes: only a cache of its own says which build's they are
        next(m for m in moved['images'][C.PRIVATE % ('BoardServices', 'BoardServices')]['methods'] if len(m) == 4)[3] = '0' * 64
        for cache_of in (ours['cache'], None):
            other = {k: v for k, v in (moved | {'cache': cache_of}).items() if v}
            with self.subTest(cache_of), self.assertRaisesRegex(C.RowError, r'BoardServices: other first bytes than in 24B8117\.json: .* which cache holds which'):
                read(ours, other)
        self.assertEqual(read(ours, moved | {'cache': 'c' * 32}), ['24B8117', '24B8118'])
        with self.assertRaisesRegex(C.RowError, 'expected the UUID of its library cache'):
            read(ours, moved | {'cache': 'the other one'})
        with self.assertRaisesRegex(C.RowError, 'is the default runtime: its files are pinned'):
            read(copy.deepcopy(ours) | {'build': C.default_build()})
        with tempfile.TemporaryDirectory() as t, self.assertRaisesRegex(C.RowError, 'is the default runtime: its files are pinned'):
            C.main(['scan', C.default_build(), '--default-root', t, '--cache', t, '--out', t + '/x.json'])


class TheCache(unittest.TestCase):
    def test_its_uuid_is_read_from_its_header(self):
        with tempfile.TemporaryDirectory() as t:
            head = bytearray(cache(IMAGES))
            f = Path(t) / 'dyld_sim_shared_cache_arm64'
            f.write_bytes(head)
            with self.assertRaisesRegex(C.RowError, 'no library cache with a UUID'):
                C.cache_uuid(Path(t))
            head[0x58:0x68] = bytes(range(16))
            f.write_bytes(head)
            self.assertEqual(C.cache_uuid(Path(t)), bytes(range(16)).hex())


class TheSources(unittest.TestCase):
    def test_no_check_compares_the_default_offset_itself(self):
        """An offset, a file's bytes and the code bytes: each is asked through cached_images.h, whatever the image."""
        for source in (C.SCENE, C.CLIENT, *C.LOADS, C.LISTENER, C.OUTPUT):
            text = (REPO / 'runtime' / source).read_text()
            with self.subTest(source):
                self.assertIn('cached_images.h"', text)
                self.assertNotIn('fl_cached_offset(', text, 'fl_cached_at says why it refuses')
                raw = [line for line in text.split('\n') if re.search(r'(base|delta)\s*[!=]=\s*offset\b', line)]
                self.assertEqual(raw, ['        (uintptr_t)implementation - (uintptr_t)binding.dli_fbase != offset ||'] if source == C.LISTENER else [])

    def test_only_what_the_phone_draws_without_is_asked_in_silence(self):
        """The pacing's five: each switches its own part off. `up` ends its wait at a refusal's line, and with a wrong row there the phone would draw."""
        text = (REPO / 'runtime' / C.OUTPUT).read_text()
        self.assertEqual(re.findall(r'atOptional\(\(const void \*\)(\w+)', text), ['_pcById', '_pcChanged', '_pcCommit', '_pcRelease', 'addObs'])
        self.assertEqual(text.count('fl_cached_there('), 1)
        checked = r'_pcReady=(?:atOptional\(\(const void \*\)_pc\w+,_base,0x\w+\)(?: &&\s+|;)){4}'   # on by the four checks alone, and its refusal is in the log
        self.assertRegex(text, checked + r'\n\s*if\(!_pcReady\)\{[^\n]*\n\s*fprintf\(stderr,"frostline-pacing refused: ')
        for source in (C.SCENE, C.CLIENT, *C.LOADS, C.LISTENER, C.BRIDGE):
            self.assertNotIn('fl_cached_there(', (REPO / 'runtime' / source).read_text(), source)

    def test_a_patch_that_asks_for_no_uuid_is_not_tried_on_a_quartzcore_with_rows(self):
        """Every install into QuartzCore either finds its place by the image's UUID (an anchor row) or stands behind byPlace."""
        folder = REPO / 'runtime/arm-genuine-ca'
        sources = {p.name: p.read_text() for p in sorted(folder.iterdir()) if p.suffix in ('.h', '.m')}
        text = sources[Path(C.OUTPUT).name]
        self.assertEqual(text.count('const BOOL byPlace=!fl_cached_image_at(_base);'), 1)

        def body(name):
            found = [m[0] for s in sources.values() for m in re.finditer(r'^static (?:int|void) %s\(.*?^}' % name, s, re.S | re.M)]
            self.assertEqual(len(found), 1, name)
            return found[0]

        def asks(name):
            b = body(name)
            if 'cvdmg_at' in b and 'FL_ANCHOR(' not in b:   # the damage history's table, whose row cvdmg_install finds by the UUID
                return 'FL_ANCHOR(' in body('cvdmg_install') and text.index('cvdmg_install(_base') < text.index(name + '(_base')
            return 'FL_ANCHOR(' in b or ('cvmin_case_table(' in b and 'FL_ANCHOR(' in body('cvmin_case_table'))
        behind = {}
        for line in text.split('\n'):
            for name in re.findall(r'\b(cv\w*[iI]nstall)\(_base', line):
                self.assertNotIn(name, behind)
                behind[name] = 'byPlace' in line
        self.assertEqual(sorted(n for n, b in behind.items() if b),
                         ['cvBarGateInstall', 'cvcard_install', 'cvsdf_install', 'cvsec_install', 'cvsw_install'])
        self.assertEqual({n: not b for n, b in behind.items()}, {n: asks(n) for n in behind})
        self.assertEqual(text.count('\n    if(cvclk.on)cvDemandInstall(_base);\n'), 1)   # without the clock nothing wakes a phone that draws on demand for an animation

    def test_a_framework_file_is_read_only_after_the_cache_was_asked(self):
        for source in (C.BRIDGE, *C.LOADS):
            text = (REPO / 'runtime' / source).read_text()
            body = text[text.index('static int hashFile('):]
            with self.subTest(source):
                self.assertLess(body.index('fl_cached_path('), body.index('open('))


if __name__ == '__main__':
    unittest.main()
