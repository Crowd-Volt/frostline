"""The guard that gives Go its thread data (guards/go_tls.c) finds Go's code in the images that each Go writes: up to 1.25 the function
table names its start, from 1.26 on only the module data does. The guard's own code runs here, on an image made in memory and on one that Go
itself wrote: this tree's own Go, and the newest (canon/ci/test_tools.py NEWEST_GO). When Go changes its layout again, a new number there
makes this red."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent / 'guards/go_tls.c'
TP = '__asm__ volatile("mrs %0, tpidr_el0" : "=r"(v));'   # the only assembly; the image is not run, so nothing here needs it
HEADERS = {
    'mach-o/dyld.h': '''#include <stdint.h>
struct mach_header {uint32_t magic;};
typedef void (*added)(const struct mach_header *, intptr_t);
static inline uint32_t _dyld_image_count(void) {return 0;}
static inline const struct mach_header *_dyld_get_image_header(uint32_t i) {(void)i; return 0;}
static inline void _dyld_register_func_for_add_image(added f) {(void)f;}
''',
    'mach-o/loader.h': '#define MH_MAGIC_64 0xfeedfacfu\nstruct mach_header_64 {uint32_t magic, cpu, sub, type, ncmds, size, flags, reserved;};\n',
    'mach-o/getsect.h': 'uint8_t *getsectiondata(const struct mach_header_64 *, const char *, const char *, unsigned long *);\n',
    'libkern/OSCacheControl.h': '#include <stddef.h>\nstatic inline void sys_icache_invalidate(void *p, size_t n) {(void)p; (void)n;}\n',
}
# A Go image of one function, runtime.load_g, whose third word reads the register. argv: textStart in the table? module data: right,
# other (of another table), short, none. Prints the word at the read: "read" as it was, "jump" when the guard has changed it.
MAIN = r'''
static uint8_t *image, info[32] = "\xff Go buildinf:\x08\x02", table[256]; static uint64_t module[40]; static unsigned long module_size;
uint8_t *getsectiondata(const struct mach_header_64 *h, const char *seg, const char *sect, unsigned long *n) {
  (void)h;
  if (!strcmp(seg, "__TEXT") && !strcmp(sect, "__text")) {*n = 4096; return image + 4096;}
  if (!strcmp(seg, "__TEXT") && !strcmp(sect, "__gopclntab")) {*n = sizeof table; return table;}
  if (strcmp(seg, "__DATA")) return NULL;
  if (!strcmp(sect, "__go_buildinfo")) {*n = sizeof info; return info;}
  if (!strcmp(sect, "__go_module") && module_size) {*n = module_size; return (uint8_t *)module;}
  return NULL;
}
int main(int n, char **v) {
  (void)n; size_t page = (size_t)getpagesize(), size = page > 8192 ? page : 8192;
  image = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0); ((struct mach_header_64 *)image)->magic = MH_MAGIC_64;
  uint32_t *go = (uint32_t *)(image + 4096 + 64); go[2] = GO_MRS_TPIDRRO | 3; go[3] = GO_AND_NOT7 | 3 << 5 | 3;
  uint64_t start = (uint64_t)(uintptr_t)go; uint32_t magic = 0xfffffff1u;
  memcpy(table, &magic, 4); table[6] = 4; table[7] = 8;
  uint64_t head[8] = {1, 1, strcmp(v[1], "table") ? 0 : start, 72, 0, 0, 0, 96}; memcpy(table + 8, head, sizeof head);
  strcpy((char *)table + 72, "runtime.load_g");
  uint32_t funcs[6] = {0, 16, 64, 0, 0, 0}; memcpy(table + 96, funcs, sizeof funcs);   /* one function of 64 bytes, its record at +16, its name at 0 */
  module[0] = (uint64_t)(uintptr_t)table + (strcmp(v[2], "other") ? 0 : 8); module[22] = start;
  module_size = !strcmp(v[2], "none") ? 0 : !strcmp(v[2], "short") ? 22 * 8 : sizeof module;
  go_k = 24; go_k_threads = 4; go_t = 224;
  go_image((const struct mach_header *)image, 0);
  puts(go[2] == (GO_MRS_TPIDRRO | 3) ? "read" : go[2] >> 26 == 5 ? "jump" : "?"); return 0;
}
'''
# The image in the file argv[1], laid where its own segments say, so that nothing in it has to be moved. Prints how many reads were there
# and how many of them the guard has changed.
REAL = r'''
#include <fcntl.h>
struct segment {uint32_t cmd, size; char name[16]; uint64_t at, room, from, length; uint32_t most, now, sections, flags;};
struct section {char name[16], segment[16]; uint64_t at, size; uint32_t rest[8];};
uint8_t *getsectiondata(const struct mach_header_64 *h, const char *seg, const char *sect, unsigned long *n) {
  const uint8_t *c = (const uint8_t *)(h + 1);
  for (uint32_t i = 0; i < h->ncmds; i++, c += ((const struct segment *)c)->size) {
    const struct segment *s = (const struct segment *)c; const struct section *x = (const struct section *)(s + 1);
    for (uint32_t k = 0; s->cmd == 0x19 && k < s->sections; k++, x++)
      if (!strncmp(x->segment, seg, 16) && !strncmp(x->name, sect, 16)) {*n = x->size; return (uint8_t *)(uintptr_t)x->at;}
  }
  return NULL;
}
int main(int n, char **v) {
  static uint8_t head[1 << 16]; int f = open(v[n - 1], O_RDONLY); if (f < 0 || pread(f, head, sizeof head, 0) < 64) return 2;
  const struct mach_header_64 *h = (const struct mach_header_64 *)head, *image = NULL; const uint8_t *c = (const uint8_t *)(h + 1);
  for (uint32_t i = 0; i < h->ncmds; i++, c += ((const struct segment *)c)->size) {
    const struct segment *s = (const struct segment *)c; if (s->cmd != 0x19 || !s->at || !s->room) continue;
    void *at = mmap((void *)(uintptr_t)s->at, s->room, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED_NOREPLACE, -1, 0);
    if (at != (void *)(uintptr_t)s->at || pread(f, at, s->length, (off_t)s->from) != (ssize_t)s->length) return 3;
    if (!strcmp(s->name, "__TEXT")) image = at;
  }
  unsigned long size; uint32_t *text = (uint32_t *)getsectiondata(image, "__TEXT", "__text", &size), *was = malloc(size); memcpy(was, text, size);
  go_k = 24; go_k_threads = 4; go_t = 224; go_image((const struct mach_header *)image, 0);
  int reads = 0, jumps = 0, other = 0;
  for (size_t i = 0; i < size / 4; i++) {
    int read = (was[i] & ~31u) == GO_MRS_TPIDRRO; reads += read;
    if (read && text[i] >> 26 == 5) jumps++; else if (text[i] != was[i]) other++;
  }
  printf("%d reads, %d changed, %d other words\n", reads, jumps, other); return 0;
}
'''


def build(folder, main, *flags):
    """the guard's own code with MAIN, as a program of this machine"""
    for name, text in HEADERS.items():
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text(text)
    code = SOURCE.read_text()
    assert code.count(TP) == 1
    (folder / 't.c').write_text(code.replace(TP, 'v = 0;') + main)
    subprocess.run(['cc', '-std=gnu11', '-D_GNU_SOURCE', '-Wall', '-Wno-format-truncation', *flags, '-I', folder, '-o', folder / 't', folder / 't.c', '-lpthread', '-ldl'], check=True)
    return folder / 't'


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class AnImageThatGoWrote(unittest.TestCase):
    def see(self, go):
        with tempfile.TemporaryDirectory() as held:
            d = Path(held)
            (d / 'go.mod').write_text('module small\n\ngo 1.25\n')
            (d / 'main.go').write_text('package main\n\nfunc main() { println("a") }\n')
            env = dict(os.environ, GOOS='darwin', GOARCH='arm64', CGO_ENABLED='0', GOTOOLCHAIN='local', GOFLAGS='', GOWORK='off', GOENV='off', GOCACHE=str(d / 'cache'))
            env.pop('GOROOT', None)
            subprocess.run([go, 'build', '-o', 'small', '.'], cwd=d, env=env, check=True)
            (d / 'guard').mkdir()
            r = subprocess.run([build(d / 'guard', REAL), d / 'small'], capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout, '3 reads, 3 changed, 0 other words\n', r.stderr)

    @unittest.skipUnless(shutil.which('go'), 'no go')
    def test_this_trees_go(self):
        self.see(shutil.which('go'))

    def test_the_newest_go(self):
        newest = os.environ.get('FROSTLINE_TEST_NEWEST_GO')
        if not newest:
            self.skipTest('needs the newest Go: FROSTLINE_TEST_NEWEST_GO (pr_check provides it, canon/ci/test_tools.py)')
        self.see(Path(newest) / 'go')


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class GoTLSGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory()
        cls.addClassCleanup(held.cleanup)
        cls.program = build(Path(held.name), MAIN, '-fsanitize=address,undefined')

    def ask(self, table, module):
        r = subprocess.run([self.program, table, module], capture_output=True, text=True, check=True)
        return r.stdout.strip(), r.stderr

    def test_go_up_to_1_25_names_the_start_in_its_table(self):
        self.assertEqual(self.ask('table', 'none')[0], 'jump')

    def test_go_from_1_26_on_names_it_only_in_the_module_data(self):
        answer, said = self.ask('zero', 'right')
        self.assertEqual(answer, 'jump', said)
        self.assertIn('1/1 sites (load_g)', said)

    def test_module_data_that_is_not_this_tables_is_not_believed(self):
        for module in 'other', 'short', 'none':
            with self.subTest(module):
                answer, said = self.ask('zero', module)
                self.assertEqual(answer, 'read')
                self.assertIn('no Go text start in pclntab or __go_module', said)
