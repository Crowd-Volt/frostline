// frostline lab 3 v78 (L3-0394): Go's TLS reads on Frostline, linked into the runtime-additions TLS guard
// (/usr/lib/libFrostlineTLS19.dylib, the existing runtime patcher that the runner inserts into the app child and every
// provider-spawned daemon by default).
//
// Go on darwin/arm64 reads the thread's TSD base with `mrs xN, TPIDRRO_EL0` + `and xN, xN, #~7` (runtime.rt0_go,
// runtime.load_g, runtime.save_g; older Go also runtime.tlsinit). Linux keeps TPIDRRO_EL0 at 0 for 64-bit tasks, so Go's
// first g lookup reads address 0 and the app dies in its Go runtime start. mldr keeps each Darwin thread's TSD base in its
// own local-exec TLS variable (t_darwin_tsd_base, read by darwin_tsd_get as `mrs x8, tpidr_el0; ... ldr x0, [x8, #K]`).
//
// For every image dyld adds (the add-image notifier runs before the image's initializers, which start Go):
//   1. cheap reject: carries __go_buildinfo with Go's magic; not a system image (/System, /usr, a runtime root or the
//      runtime additions);
//   2. Go's pclntab (1.18+ header; from 1.26 with the module data) gives the Go text range and function names; every TPIDRRO read in that range must be
//      `mrs xN, TPIDRRO_EL0` immediately followed by `and xN, xN, #0xfffffffffffffff8`, inside runtime.rt0_go,
//      runtime.load_g, runtime.save_g or runtime.tlsinit; any other TPIDRRO read refuses the whole image (unchanged);
//   3. each site's word becomes `b island`; the island is
//          mrs xN, TPIDR_EL0 ; ldr xN, [xN, #K] ; b site+4
//      so it writes xN only (the register the replaced instruction writes), touches no flags, no stack, no other register,
//      and branches back to Go's own `and` (a no-op on the 8-aligned base).
// K is measured once per process (in the constructor when a launch-time image is Go) and refused unless it holds this thread's TSD base and every new
// thread's own TSD base (4 threads). An image dlopened after launch is patched only if K was already checked that way (the
// notifier runs under dyld's lock, where no new thread can be started to check K): on doubt it is refused, never guessed
// (review 4.35 F6). FROSTLINE_GO_TLS_MEASURE=1 measures K in the constructor of every process, so late Go images can be
// patched. Islands are per image, mapped RW, written, then flipped to RX (never RWX); the text pages are flipped RW (no X)
// for the branch writes and back to RX, before the image has run any code, all or nothing (F8). The file on disk is never
// written (the text mapping is a private copy-on-write mapping). FROSTLINE_GO_TLS=0 turns all of it off; run.py puts it in
// the app child, DisplayHost and every provider-spawned daemon and extension (F10).
#include <stdio.h>
#include <stdarg.h>
#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <pthread.h>
#include <dlfcn.h>
#include <unistd.h>
#include <sys/mman.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach-o/getsect.h>
#include <libkern/OSCacheControl.h>

#define GO_MRS_TPIDRRO   0xd53bd060u   // mrs xN, TPIDRRO_EL0 (| N)
#define GO_MRS_TPIDR     0xd53bd040u   // mrs xN, TPIDR_EL0   (| N)
#define GO_AND_NOT7      0x927df000u   // and xN, xN, #0xfffffffffffffff8 (| N<<5 | N)
#define GO_MAX_SITES     32
#define GO_MAX_LOG       16

static long go_k = -1;          // TP offset of mldr's t_darwin_tsd_base; -2 = refused for this process
static int go_k_threads;        // new threads K was checked on (0 = not checked across threads: late images are refused)
static long go_t = -1;          // offset of tsd[0] in Darwin's thread structure
static unsigned go_logged;
static pthread_mutex_t go_lock = PTHREAD_MUTEX_INITIALIZER;

__attribute__((format(printf, 1, 2))) static void go_log(const char *fmt, ...) {
  if (go_logged >= GO_MAX_LOG) return;
  if (++go_logged == GO_MAX_LOG) { fprintf(stderr, "MEASURED frostline-gotls: further lines not logged (cap %d)\n", GO_MAX_LOG); return; }
  va_list ap; va_start(ap, fmt); vfprintf(stderr, fmt, ap); va_end(ap);
}
static inline uintptr_t go_tp(void) { uintptr_t v; __asm__ volatile("mrs %0, tpidr_el0" : "=r"(v)); return v; }

// tsd base of the calling thread: pthread_self() + T, T measured as the first self-pointing word of the thread structure and
// confirmed with a pthread key round trip (tsd[k] == T + 8k)
static uintptr_t go_tsd_base(void) {
  uintptr_t p = (uintptr_t)pthread_self();
  if (go_t < 0) {
    long found = -1;
    for (long off = 8; off < 1024; off += 8) if (*(uintptr_t *)(p + off) == p) { found = off; break; }
    if (found < 0) return 0;
    pthread_key_t k; if (pthread_key_create(&k, NULL)) return 0;
    const uintptr_t magic = 0x5a17c0de5a17c0deull; pthread_setspecific(k, (void *)magic);
    int ok = *(uintptr_t *)(p + found + 8 * (long)k) == magic;
    pthread_setspecific(k, NULL); pthread_key_delete(k);
    if (!ok) return 0;
    go_t = found;
  }
  return p + go_t;
}
static void *go_check_thread(void *arg) {
  uintptr_t base = go_tsd_base();
  *(int *)arg = base && *(uintptr_t *)(go_tp() + go_k) == base;
  return NULL;
}
static int go_measure_k(int threads) {
  uintptr_t base = go_tsd_base(), tp = go_tp(); long hit = -1; int hits = 0;
  if (!base || !tp) { fprintf(stderr, "MEASURED frostline-gotls refused: no TSD base (T) or TP\n"); return 0; }
  // mldr's TLS segment is the first static TLS block (TP + 16 on arm64); 512 bytes stay inside the static TLS area
  for (long k = 16; k < 528; k += 8) if (*(uintptr_t *)(tp + k) == base) { hit = k; hits++; }
  if (hits != 1) { fprintf(stderr, "MEASURED frostline-gotls refused: TSD base found %d times in mldr's TLS\n", hits); return 0; }
  go_k = hit;
  for (int i = 0; i < threads; i++) {
    int ok = 0; pthread_t t;
    if (pthread_create(&t, NULL, go_check_thread, &ok) || pthread_join(t, NULL) || !ok) {
      fprintf(stderr, "MEASURED frostline-gotls refused: K=0x%lx does not hold thread %d's TSD base\n", hit, i); go_k = -1; return 0;
    }
  }
  go_k_threads = threads;
  fprintf(stderr, "MEASURED frostline-gotls K=0x%lx T=%ld checked on this thread and %d new threads\n", go_k, go_t, threads);
  return 1;
}

static const uint8_t *go_section(const struct mach_header_64 *h, const char *const *segs, const char *sect, unsigned long *size) {
  for (; *segs; segs++) { const uint8_t *p = getsectiondata(h, *segs, sect, size); if (p) return p; }
  return NULL;
}
// Go 1.26 and later leave pclntab's textStart 0 (it took a relocation: Go's src/runtime/symtab.go, pcHeader) and keep the address
// only in the module data, a section of its own since then: word 0 is the address of pclntab, word 22 is text (pcHeader, six
// slices, findfunctab, minpc, maxpc come before it; read in Go 1.26.5 and 1.27.5). dyld has bound both by the time an image is announced.
// 0 = not this image's module data.
#define GO_MODULE_TEXT 22
static uintptr_t go_module_text(const uint8_t *mod, unsigned long size, const uint8_t *pcl) {
  uint64_t w[GO_MODULE_TEXT + 1];
  if (!mod || size < sizeof w) return 0;
  memcpy(w, mod, sizeof w);
  return w[0] == (uintptr_t)pcl ? (uintptr_t)w[GO_MODULE_TEXT] : 0;
}
static int go_allowed(const char *name) {
  return !strcmp(name, "runtime.rt0_go") || !strcmp(name, "runtime.load_g") || !strcmp(name, "runtime.save_g") ||
         !strcmp(name, "runtime.tlsinit");
}
static void *go_page_near(uintptr_t site, size_t page) {
  for (long i = 1; i <= 120; i++) for (int s = -1; s <= 1; s += 2) {
    uintptr_t want = (site & ~(uintptr_t)0xfffff) + (uintptr_t)((intptr_t)s * i * 0x100000);
    void *v = mmap((void *)want, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (v == MAP_FAILED) continue;
    intptr_t d = (intptr_t)v - (intptr_t)site;
    if (d > -(1ll << 27) + (intptr_t)page && d < (1ll << 27) - (intptr_t)page) return v;
    munmap(v, page);
  }
  return NULL;
}
static int go_in_branch(uintptr_t from, uintptr_t to) { intptr_t d = (intptr_t)to - (intptr_t)from; return d > -(1ll << 27) && d < (1ll << 27); }
static uint32_t go_b(uintptr_t from, uintptr_t to) { return 0x14000000u | ((uint32_t)(((intptr_t)to - (intptr_t)from) >> 2) & 0x3ffffffu); }

static int go_is_go(const struct mach_header *mh);
static void go_image(const struct mach_header *mh, intptr_t slide) {
  const struct mach_header_64 *h = (const struct mach_header_64 *)mh;
  if (h->magic != MH_MAGIC_64) return;
  if (!go_is_go(mh)) return;   // not Go: nothing else is looked at
  Dl_info di; const char *path = dladdr(mh, &di) && di.dli_fname ? di.dli_fname : "?";
  // system images (the shared cache, the runtime root, the runtime additions) are never touched; Go build info is required anyway
  if (!strncmp(path, "/System/", 8) || !strncmp(path, "/usr/", 5) || strstr(path, "/RuntimeRoot/") || strstr(path, "/runtime-resources/")) return;
  const char *name = strrchr(path, '/') ? strrchr(path, '/') + 1 : path;
  pthread_mutex_lock(&go_lock);
  static const char *const pcl_segs[] = {"__DATA_CONST", "__TEXT", "__DATA", NULL};
  static const char *const mod_segs[] = {"__DATA", "__DATA_CONST", NULL};
  unsigned long psz = 0, tsz = 0; const uint8_t *pcl = go_section(h, pcl_segs, "__gopclntab", &psz);
  const uint8_t *text = getsectiondata(h, "__TEXT", "__text", &tsz);
  const char *why = NULL;
  uintptr_t gs = 0, ge = 0; uint64_t nfunc = 0, fno = 0, plo = 0;
  if (!pcl || psz < 72 || !text) why = "no __gopclntab or __text";
  else {
    uint32_t magic; memcpy(&magic, pcl, 4);
    if ((magic != 0xfffffff0u && magic != 0xfffffff1u) || pcl[4] || pcl[5] || pcl[6] != 4 || pcl[7] != 8) why = "pclntab header (Go < 1.18 or not arm64)";
    else {
      uint64_t hdr[8]; memcpy(hdr, pcl + 8, sizeof hdr);
      nfunc = hdr[0]; fno = hdr[3]; plo = hdr[7];
      uintptr_t ts = (uintptr_t)text, te = ts + tsz, start = hdr[2];
      unsigned long msz = 0; const uint8_t *mod = start ? NULL : go_section(h, mod_segs, "__go_module", &msz);
      if (!start) start = go_module_text(mod, msz, pcl);
      if (!(start >= ts && start < te)) start += slide;
      if (!(start >= ts && start < te)) why = hdr[2] ? "pclntab textStart outside __text" : "no Go text start in pclntab or __go_module";
      // review 4.35 F7: every offset is untrusted; compared by subtraction so nothing wraps
      else if (nfunc == 0 || nfunc > (1u << 24) || plo > psz || nfunc + 1 > (psz - plo) / 8 || fno >= psz) why = "pclntab functab bounds";
      else {
        uint32_t endoff; memcpy(&endoff, pcl + plo + 8 * nfunc, 4);
        gs = start; ge = start + endoff;
        if (ge > te || ge <= gs) why = "Go text range outside __text";
        // review 4.35 F9: the word scan below steps 4 bytes from gs, so gs must be 4-byte aligned (an unaligned start made the
        // site store unaligned: SIGBUS in dyld's notifier). The end may be unaligned (MEASURED Outline: Go's text end is not
        // 4-aligned); the scan reads only whole words that end at or before it.
        else if (gs & 3) why = "Go text start not 4-byte aligned";
      }
    }
  }
  uintptr_t sites[GO_MAX_SITES]; unsigned regs[GO_MAX_SITES]; int ns = 0; char fns[128] = "";
  for (uintptr_t a = gs; !why && a + 8 <= ge; a += 4) {
    uint32_t w = *(const uint32_t *)a;
    if ((w & 0xffffffe0u) != GO_MRS_TPIDRRO) continue;
    unsigned n = w & 31; uint32_t next = *(const uint32_t *)(a + 4);
    // function containing a (binary search of functab: entries are (entryoff, funcoff) u32 pairs)
    uint32_t off = (uint32_t)(a - gs); uint64_t lo = 0, hi = nfunc;
    while (hi - lo > 1) { uint64_t mid = (lo + hi) / 2; uint32_t e; memcpy(&e, pcl + plo + 8 * mid, 4); if (e <= off) lo = mid; else hi = mid; }
    uint32_t funcoff; int32_t nameoff; memcpy(&funcoff, pcl + plo + 8 * lo + 4, 4);
    const char *fn = "?";
    // review 4.35 F7: funcoff and nameoff are untrusted; the name must end (NUL) inside the section
    if (funcoff <= psz - plo - 8) { memcpy(&nameoff, pcl + plo + funcoff + 4, 4);
      if (nameoff >= 0 && (uint64_t)nameoff < psz - fno && memchr(pcl + fno + nameoff, 0, psz - fno - (uint64_t)nameoff)) fn = (const char *)pcl + fno + nameoff; }
    if (n == 31 || next != (GO_AND_NOT7 | n << 5 | n) || !go_allowed(fn)) { why = "unpinned TPIDRRO read"; go_log("MEASURED frostline-gotls refused %s: TPIDRRO read outside Go's pinned sequence at +0x%lx (x%u, %s)\n", name, (long)(a - (uintptr_t)mh), n, fn); break; }
    if (ns == GO_MAX_SITES) { why = "too many sites"; break; }
    sites[ns] = a; regs[ns] = n; ns++;
    if (strlen(fns) + strlen(fn) + 2 < sizeof fns) { if (*fns) strcat(fns, ","); strcat(fns, fn + (strncmp(fn, "runtime.", 8) ? 0 : 8)); }
  }
  if (!why && !ns) why = "Go image without TPIDRRO reads";
  // inside the notifier dyld holds its lock: a new thread would wait for it, so K cannot be checked across threads here. A
  // single-thread check cannot tell mldr's TSD-base slot from another TLS word that happens to hold the same value, and a
  // wrong K is silent memory corruption, so an image dlopened after launch is refused unless K was checked across threads
  // before (the constructor; FROSTLINE_GO_TLS_MEASURE=1 does it in every process). Review 4.35 F6.
  if (!why && go_k >= 0 && go_k_threads < 4) why = "K not checked across threads (late image; FROSTLINE_GO_TLS_MEASURE=1 measures at start)";
  if (!why && go_k == -1) why = "K not measured at start (late image; FROSTLINE_GO_TLS_MEASURE=1 measures at start)";
  if (!why && go_k < 0) why = "K refused for this process";
  if (why) { go_log("MEASURED frostline-gotls refused %s: %s (sites=%d, unchanged)\n", name, why, ns); pthread_mutex_unlock(&go_lock); return; }

  // islands: 16 bytes each, per image, in as few RW pages as the branch range allows; flipped to RX before any site points at them
  size_t page = (size_t)getpagesize(); unsigned char *pages[GO_MAX_SITES]; int np = 0; uintptr_t isl[GO_MAX_SITES]; size_t used = page;
  for (int s = 0; s < ns && !why; s++) {
    if (used + 16 > page || !go_in_branch(sites[s], (uintptr_t)pages[np - 1] + used)) {
      unsigned char *p = go_page_near(sites[s], page);
      if (!p) { why = "no page within a branch of a site"; break; }
      pages[np++] = p; used = 0;
    }
    uint32_t *w = (uint32_t *)(pages[np - 1] + used); isl[s] = (uintptr_t)w; used += 16;
    w[0] = GO_MRS_TPIDR | regs[s];
    w[1] = 0xf9400000u | ((uint32_t)(go_k / 8) << 10) | (regs[s] << 5) | regs[s];   // ldr xN, [xN, #K]
    w[2] = go_b((uintptr_t)&w[2], sites[s] + 4);
    w[3] = 0xd4200000u;                                                                // brk #0 (never reached)
  }
  for (int i = 0; i < np && !why; i++) {
    sys_icache_invalidate(pages[i], page);
    if (mprotect(pages[i], page, PROT_READ | PROT_EXEC)) why = "island mprotect RX";
  }
  if (why) { for (int i = 0; i < np; i++) munmap(pages[i], page); go_log("MEASURED frostline-gotls refused %s: %s (unchanged)\n", name, why); pthread_mutex_unlock(&go_lock); return; }
  // review 4.35 F8: all or nothing. Pass 1 makes every site's text page RW (no X) and re-reads every site word; any failure
  // restores what was changed and refuses the image unchanged. Pass 2 writes every branch, then every page goes back to RX;
  // a page that cannot go back to RX gets its original words back, and if even that fails the image is reported unusable.
  uintptr_t tp[GO_MAX_SITES]; int ntp = 0, rw = 0, bad = 0;
  for (int s = 0; s < ns; s++) {
    uintptr_t cp = sites[s] & ~(uintptr_t)(page - 1); int seen = 0;
    for (int i = 0; i < ntp; i++) if (tp[i] == cp) seen = 1;
    if (!seen) tp[ntp++] = cp;
  }
  for (rw = 0; rw < ntp; rw++) if (mprotect((void *)tp[rw], page, PROT_READ | PROT_WRITE)) { why = "text mprotect RW"; break; }
  for (int s = 0; s < ns && !why; s++) if (*(const uint32_t *)sites[s] != (GO_MRS_TPIDRRO | regs[s])) why = "site word changed";
  if (why) {
    for (int i = 0; i < rw; i++) if (mprotect((void *)tp[i], page, PROT_READ | PROT_EXEC)) bad++;
    for (int i = 0; i < np; i++) munmap(pages[i], page);
    go_log("MEASURED frostline-gotls refused %s: %s (unchanged%s)\n", name, why, bad ? "; a text page did not go back to RX: the image will fault" : "");
    pthread_mutex_unlock(&go_lock); return;
  }
  for (int s = 0; s < ns; s++) { __atomic_store_n((uint32_t *)sites[s], go_b(sites[s], isl[s]), __ATOMIC_RELEASE); sys_icache_invalidate((void *)sites[s], 4); }
  for (int i = 0; i < ntp; i++) {
    if (!mprotect((void *)tp[i], page, PROT_READ | PROT_EXEC)) continue;
    for (int s = 0; s < ns; s++) if ((sites[s] & ~(uintptr_t)(page - 1)) == tp[i]) {   // page still RW: put the original words back
      __atomic_store_n((uint32_t *)sites[s], GO_MRS_TPIDRRO | regs[s], __ATOMIC_RELEASE); sys_icache_invalidate((void *)sites[s], 4); }
    bad++;
  }
  if (bad) go_log("MEASURED frostline-gotls FAILED %s: %d text page(s) did not go back to RX after patching (originals restored there; "
                  "the image cannot run)\n", name, bad);
  else go_log("MEASURED frostline-gotls patched %s: %d/%d sites (%s) K=0x%lx T=%ld islands=%d page(s)\n", name, ns, ns, fns, go_k, go_t, np);
  pthread_mutex_unlock(&go_lock);
}

static int go_is_go(const struct mach_header *mh) {
  static const char *const data_segs[] = {"__DATA", "__DATA_CONST", NULL};
  unsigned long bsz = 0; const uint8_t *bi;
  return mh->magic == MH_MAGIC_64 && (bi = go_section((const struct mach_header_64 *)mh, data_segs, "__go_buildinfo", &bsz)) &&
         bsz >= 16 && !memcmp(bi, "\xff Go buildinf:", 14);
}
__attribute__((constructor)) static void go_tls_init(void) {
  const char *k = getenv("FROSTLINE_GO_TLS");
  if (k && !strcmp(k, "0")) return;
  // inserted libraries initialize after every launch-time image is mapped and before those images' initializers (which start
  // Go). K is checked here, outside dyld's lock, on this thread and 4 new ones, only when a loaded image is Go.
  const char *m = getenv("FROSTLINE_GO_TLS_MEASURE");
  int measure = m && !strcmp(m, "1");
  for (uint32_t i = 0; i < _dyld_image_count() && !measure; i++) if (go_is_go(_dyld_get_image_header(i))) measure = 1;
  if (measure && !go_measure_k(4)) go_k = -2;
  _dyld_register_func_for_add_image(go_image);
}
