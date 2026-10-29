/*
 * arm-hello control fixture for the experimental TPIDRRO emulation. Each mode makes one fault
 * that the emulation must decline, so the process must die by SIGSEGV without printing its
 * marker.
 *
 *   null     a 32-bit load from address 0x18, the address the pinned dyld_sim loads fault on, at
 *            a pc in this executable
 *   ownsite  this executable's own copy of the pinned dyld_sim words: mrs x8, TPIDRRO_EL0; and
 *            x8, x8, #0x0000fffffffffff8; ldr w8, [x8, #0x18]. The words match; the image does not
 *   nobase   a worker thread sets its Darwin TSD base to NULL with _thread_set_tsd_base, then
 *            takes the address of a __thread variable. libdyld's pinned __tlv_get_addr load faults
 *            with no base for that thread
 *   badbase  the same with a base that is aligned and mapped but never was a thread's: a zeroed
 *            page of this executable, whose self slot (TSD slot 0) is 0
 *
 * argv[1] is a nonce the harness chooses for each invocation and argv[2] the mode. The marker line
 * "arm-hello-fault nonce=<nonce> mode=<mode> survived" is printed only when the fault did not end
 * the process; the exit status is then 1. An unknown mode exits 2.
 */
#include <dlfcn.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static __thread uint64_t tls_value;
static uint64_t never_a_thread[512] __attribute__((aligned(4096)));
static volatile uint32_t sink;

__attribute__((noinline)) static uint64_t *tls_address(void) { return &tls_value; }
static uint64_t *(*volatile get_address)(void) = tls_address;

__attribute__((noinline)) static uint32_t own_site(void) {
  register uint64_t x8 __asm__("x8");
  __asm__ volatile(".inst 0xd53bd068\n\t.inst 0x927db108\n\t.inst 0xb9401908" : "=r"(x8) : : "memory");
  return (uint32_t)x8;
}

static void *set_base_then_read(void *base) {
  void (*set_base)(void *) = (void (*)(void *))dlsym(RTLD_DEFAULT, "_thread_set_tsd_base");
  if (set_base == NULL) {
    fprintf(stderr, "arm-hello-fault: no _thread_set_tsd_base\n");
    return NULL;
  }
  set_base(base);
  *get_address() = 1;
  return NULL;
}

int main(int argc, char **argv) {
  const char *nonce = argc > 1 ? argv[1] : "";
  const char *mode = argc > 2 ? argv[2] : "";
  if (strcmp(mode, "null") == 0) {
    sink = *(volatile uint32_t *)(uintptr_t)0x18;
  } else if (strcmp(mode, "ownsite") == 0) {
    sink = own_site();
  } else if (strcmp(mode, "nobase") == 0 || strcmp(mode, "badbase") == 0) {
    pthread_t thread;
    void *base = strcmp(mode, "nobase") == 0 ? NULL : (void *)never_a_thread;
    if (pthread_create(&thread, NULL, set_base_then_read, base) != 0 || pthread_join(thread, NULL) != 0) {
      fprintf(stderr, "arm-hello-fault: thread failed\n");
      return 1;
    }
  } else {
    fprintf(stderr, "arm-hello-fault: unknown mode %s\n", mode);
    return 2;
  }
  printf("arm-hello-fault nonce=%s mode=%s survived\n", nonce, mode);
  return 1;
}
