#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern int call_cpu_with_live_x1(size_t *, volatile uint32_t *);
struct guarded_word { uint64_t before; volatile uint32_t value; uint32_t padding; uint64_t after; };

int main(int argc, char **argv) {
  if (argc != 3) return 2;
  const unsigned expected = (unsigned)strtoul(argv[1], NULL, 10);
  struct guarded_word guard = {0x1122334455667788ULL, 0xa1b2c3d4U, 0x76543210U, 0x8877665544332211ULL};
  size_t cpu = (size_t)-1;
  int rc = call_cpu_with_live_x1(&cpu, &guard.value);
  int intact = guard.before == 0x1122334455667788ULL && guard.value == 0xa1b2c3d4U
      && guard.padding == 0x76543210U && guard.after == 0x8877665544332211ULL;
  printf("cpu-query nonce=%s expected=%u rc=%d cpu=%zu guard=%08x intact=%d\n",
      argv[2], expected, rc, cpu, guard.value, intact);
  return rc == 0 && cpu == expected && intact ? 0 : 1;
}
