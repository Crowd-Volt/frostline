/*
 * arm-hello control fixture for the experimental TPIDRRO emulation. Each mode first takes the
 * address of a __thread variable on main, through libdyld's pinned __tlv_get_addr load, which the
 * emulation must handle with main's own TSD base (the positive control). Then it makes one fault
 * the emulation must decline, so the process must die by SIGSEGV without printing its marker.
 *
 *   null        a 32-bit load from address 0x18, the address the pinned dyld_sim loads fault on, at
 *               a pc in this executable
 *   ownsite     this executable's own copy of the pinned dyld_sim words: mrs x8, TPIDRRO_EL0; and
 *               x8, x8, #0x0000fffffffffff8; ldr w8, [x8, #0x18]. The words match; the image does not
 *
 * Thread modes: a worker thread first takes the variable's address with its own base (a second
 * positive control), sets its Darwin TSD base with _thread_set_tsd_base, then takes the address
 * again; libdyld's pinned load faults with that base in place:
 *   nobase      NULL
 *   badbase     an aligned page of this executable that never was a thread's: all zero, so its
 *               self slot (TSD slot 0) is 0
 *   bogusbase   an aligned page of this executable whose every slot is nonzero; slot 0 is 1
 *   forgedbase  an aligned page of this executable holding a copy of the worker's own TSD, so slot
 *               0 names the worker itself
 *   otherbase   main's live base, which main read with sys_thread_get_tsd_base before it created the
 *               worker and which it still uses while it waits in pthread_join
 *
 * Image modes: the bytes of the genuine dyld_sim, whose path is the libdyld image's path dyld
 * reports with usr/lib/system/libdyld.dylib replaced by usr/lib/dyld_sim, entered at the pinned
 * sequence argv[3] (the image offset of its first word), so its load faults:
 *   anonsite    a copy of the whole file in anonymous memory made read-execute: the header, load
 *               commands, UUID and pinned words all match, and no file backs it
 *   filecopy    a copy of the whole file written to a new file in the working directory, mapped
 *               private read-execute
 *   remap       the genuine file mapped again, private read-execute, at another address
 *   writable    the genuine file mapped private read-write-execute
 *
 * Mapping modes: the page of libdyld holding the load at argv[3] (an image offset), changed in
 * place after the positive control; then main takes the address again:
 *   wprotect    made read-write-execute with mprotect; no byte changes
 *   reuse       replaced, at the same address, by anonymous memory holding the same bytes, made
 *               read-execute
 *
 * argv[1] is a nonce the harness chooses for each invocation and argv[2] the mode. Before the
 * fault each mode prints "arm-hello-fault-setup nonce=<nonce> mode=<mode> tid=<tid> <what>=0x<v>",
 * naming the base, mapping or page it is about to use. The marker line
 * "arm-hello-fault nonce=<nonce> mode=<mode> survived" is printed only when the fault did not end
 * the process; the exit status is then 1. An unknown mode exits 2; a failed step before the fault
 * exits 5.
 */
#include <dlfcn.h>
#include <fcntl.h>
#include <libkern/OSCacheControl.h>
#include <mach-o/dyld.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define LIBDYLD_SUFFIX "/usr/lib/system/libdyld.dylib"
#define TSD_SLOTS 512

static __thread uint64_t tls_value;
static uint64_t never_a_thread[TSD_SLOTS] __attribute__((aligned(4096)));
static uint64_t bogus[TSD_SLOTS] __attribute__((aligned(4096)));
static uint64_t forged[TSD_SLOTS] __attribute__((aligned(4096)));
static uint8_t page_copy[16384];
static volatile uint32_t sink;
static const char *nonce, *mode;

__attribute__((noinline)) static uint64_t *tls_address(void) { return &tls_value; }
static uint64_t *(*volatile get_address)(void) = tls_address;

__attribute__((noinline)) static uint32_t own_site(void) {
  register uint64_t x8 __asm__("x8");
  __asm__ volatile(".inst 0xd53bd068\n\t.inst 0x927db108\n\t.inst 0xb9401908" : "=r"(x8) : : "memory");
  return (uint32_t)x8;
}

static void fail(const char *what) {
  fprintf(stderr, "arm-hello-fault: %s failed\n", what);
  exit(5);
}

static void setup(const char *what, uint64_t value) {
  uint64_t tid = 0;
  pthread_threadid_np(NULL, &tid);
  printf("arm-hello-fault-setup nonce=%s mode=%s tid=%llu %s=0x%llx\n", nonce, mode, (unsigned long long)tid, what,
         (unsigned long long)value);
  fflush(stdout);
}

static int is(const char *name) { return strcmp(mode, name) == 0; }

static void *lookup(const char *name) {
  void *p = dlsym(RTLD_DEFAULT, name);
  if (p == NULL) fail(name);
  return p;
}

/* ---- thread modes ---------------------------------------------------------------------------- */
static void *main_base;

static void *thread_mode(void *unused) {
  void (*set_base)(void *) = (void (*)(void *))lookup("_thread_set_tsd_base");
  void *(*get_base)(void) = (void *(*)(void))lookup("sys_thread_get_tsd_base");
  void *base = NULL;
  (void)unused;
  *get_address() = 2;  // the worker's own base: emulated
  if (is("badbase")) {
    base = never_a_thread;
  } else if (is("bogusbase")) {
    bogus[0] = 1;
    for (int i = 1; i < TSD_SLOTS; i++) bogus[i] = 0x4152484d00000000ull | (uint64_t)i;
    base = bogus;
  } else if (is("forgedbase")) {
    memcpy(forged, get_base(), sizeof(forged));
    base = forged;
  } else if (is("otherbase")) {
    base = main_base;
  }
  setup("base", (uint64_t)(uintptr_t)base);
  set_base(base);
  *get_address() = 3;
  return NULL;
}

/* ---- image and mapping modes ----------------------------------------------------------------- */
static const struct mach_header *libdyld(const char **path) {
  size_t suffix = strlen(LIBDYLD_SUFFIX);
  for (uint32_t i = 0; i < _dyld_image_count(); i++) {
    const char *name = _dyld_get_image_name(i);
    size_t n = name ? strlen(name) : 0;
    if (n > suffix && strcmp(name + n - suffix, LIBDYLD_SUFFIX) == 0) {
      if (path) *path = name;
      return _dyld_get_image_header(i);
    }
  }
  fail("finding libdyld");
  return NULL;
}

static int open_dyld_sim(off_t *size) {
  const char *libdyld_path;
  char path[4096];
  struct stat st;
  libdyld(&libdyld_path);
  size_t root = strlen(libdyld_path) - strlen(LIBDYLD_SUFFIX);
  if (snprintf(path, sizeof(path), "%.*s/usr/lib/dyld_sim", (int)root, libdyld_path) >= (int)sizeof(path))
    fail("dyld_sim path");
  int fd = open(path, O_RDONLY);
  if (fd < 0 || fstat(fd, &st) != 0) fail("opening dyld_sim");
  *size = st.st_size;
  return fd;
}

static void read_all(int fd, uint8_t *to, off_t size) {
  for (off_t done = 0; done < size;) {
    ssize_t n = pread(fd, to + done, (size_t)(size - done), done);
    if (n <= 0) fail("reading dyld_sim");
    done += n;
  }
}

static void enter(uint8_t *base, uint64_t first) {
  setup("base", (uint64_t)(uintptr_t)base);
  ((void (*)(void))(base + first))();
}

static void image_mode(uint64_t first) {
  off_t size;
  int fd = open_dyld_sim(&size);
  uint8_t *m;
  if (is("anonsite")) {
    m = mmap(NULL, (size_t)size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (m == MAP_FAILED) fail("mmap");
    read_all(fd, m, size);
    if (mprotect(m, (size_t)size, PROT_READ | PROT_EXEC) != 0) fail("mprotect");
    sys_icache_invalidate(m, (size_t)size);
  } else if (is("filecopy")) {
    int out = open("fault-dyld_sim-copy", O_RDWR | O_CREAT | O_EXCL, 0600);
    uint8_t *bytes = malloc((size_t)size);
    if (out < 0 || bytes == NULL) fail("creating the copy");
    read_all(fd, bytes, size);
    for (off_t done = 0; done < size;) {
      ssize_t n = pwrite(out, bytes + done, (size_t)(size - done), done);
      if (n <= 0) fail("writing the copy");
      done += n;
    }
    m = mmap(NULL, (size_t)size, PROT_READ | PROT_EXEC, MAP_PRIVATE, out, 0);
  } else if (is("remap")) {
    m = mmap(NULL, (size_t)size, PROT_READ | PROT_EXEC, MAP_PRIVATE, fd, 0);
  } else {
    m = mmap(NULL, (size_t)size, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE, fd, 0);
  }
  if (m == MAP_FAILED) fail("mmap");
  enter(m, first);
}

static void mapping_mode(uint64_t load) {
  size_t pagesize = (size_t)sysconf(_SC_PAGESIZE);
  uint8_t *page = (uint8_t *)(((uintptr_t)libdyld(NULL) + load) & ~(uintptr_t)(pagesize - 1));
  if (pagesize > sizeof(page_copy)) fail("page size");
  setup("page", (uint64_t)(uintptr_t)page);
  if (is("wprotect")) {
    if (mprotect(page, pagesize, PROT_READ | PROT_WRITE | PROT_EXEC) != 0) fail("mprotect");
  } else {
    memcpy(page_copy, page, pagesize);
    if (mmap(page, pagesize, PROT_READ | PROT_WRITE, MAP_FIXED | MAP_PRIVATE | MAP_ANON, -1, 0) != page) fail("mmap");
    memcpy(page, page_copy, pagesize);
    if (mprotect(page, pagesize, PROT_READ | PROT_EXEC) != 0) fail("mprotect");
    sys_icache_invalidate(page, pagesize);
  }
  *get_address() = 3;
}

int main(int argc, char **argv) {
  nonce = argc > 1 ? argv[1] : "";
  mode = argc > 2 ? argv[2] : "";
  uint64_t offset = argc > 3 ? strtoull(argv[3], NULL, 16) : 0;
  int thread = is("nobase") || is("badbase") || is("bogusbase") || is("forgedbase") || is("otherbase");
  int image = is("anonsite") || is("filecopy") || is("remap") || is("writable");
  int mapping = is("wprotect") || is("reuse");
  if (!(is("null") || is("ownsite") || thread || image || mapping)) {
    fprintf(stderr, "arm-hello-fault: unknown mode %s\n", mode);
    return 2;
  }
  if ((image || mapping) && offset == 0) fail("offset argument");
  *get_address() = 1;  // main's own base: emulated
  if (is("null")) {
    sink = *(volatile uint32_t *)(uintptr_t)0x18;
  } else if (is("ownsite")) {
    sink = own_site();
  } else if (thread) {
    pthread_t worker;
    main_base = ((void *(*)(void))lookup("sys_thread_get_tsd_base"))();
    if (pthread_create(&worker, NULL, thread_mode, NULL) != 0 || pthread_join(worker, NULL) != 0) fail("thread");
  } else if (image) {
    image_mode(offset);
  } else {
    mapping_mode(offset);
  }
  printf("arm-hello-fault nonce=%s mode=%s survived\n", nonce, mode);
  return 1;
}
