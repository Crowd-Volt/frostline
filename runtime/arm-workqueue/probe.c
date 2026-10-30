#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <unistd.h>

extern int _pthread_workqueue_init(void (*)(unsigned long), int, int);
extern int _pthread_workqueue_addthreads(int, unsigned long);
extern int _pthread_workqueue_supported(void);
extern int _pthread_set_properties_self(unsigned int, unsigned long, unsigned int);
extern int __bsdthread_ctl(long, unsigned long, unsigned long, unsigned long);
extern int pthread_get_qos_class_np(pthread_t, unsigned int *, int *);

/* Independent Linux observation, not the Darwin compatibility getter.
 * arm64 generic syscall numbers are pinned by linux-generic.h. */
static long linux_observe(long number) {
  register long x0 __asm__("x0") = 0;
  register long x8 __asm__("x8") = number;
  __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8) : "memory", "cc");
  return x0;
}
static const unsigned classes[] = {5, 9, 17, 21, 25, 33, 5};
static const unsigned long priorities[] = {0x1ff, 0x2ff, 0x4ff, 0x8ff, 0x10ff, 0x20ff, 0x1ff};
#define JOBS (sizeof(classes) / sizeof(classes[0]))
static _Atomic unsigned started, finished;
static int all_ok = 1;
static pthread_t identities[JOBS];
static const char *nonce;

static int check_qos(const char *where, unsigned slot, unsigned long priority) {
  unsigned qos = 0; int relative = 999;
  pthread_t self = pthread_self();
  int rc = pthread_get_qos_class_np(self, &qos, &relative);
  errno = 0; int nice = getpriority(PRIO_PROCESS, 0); int error = errno;
  long policy = linux_observe(120), tid = linux_observe(178);
  int expected_policy = classes[slot] <= 9 ? 3 : 0;
  int ok = rc == 0 && qos == classes[slot] && relative == 0
      && priority == priorities[slot] && !error && nice == 10 && policy == expected_policy;
  printf("workqueue-%s nonce=%s slot=%u self=%p tid=%ld priority=%lx qos=%u relative=%d rc=%d nice=%d policy=%ld errno=%d ok=%d\n",
      where, nonce, slot, (void *)self, tid, priority, qos, relative, rc, nice, policy, error, ok);
  return ok;
}
static void worker(unsigned long priority) {
  unsigned slot = atomic_fetch_add_explicit(&started, 1, memory_order_relaxed);
  if (slot >= JOBS) _exit(3);
  identities[slot] = pthread_self();
  if (!check_qos("worker", slot, priority)) all_ok = 0;
  atomic_store_explicit(&finished, slot + 1, memory_order_release);
}
static int refuse(long command, unsigned long priority, unsigned long voucher, unsigned long flags, int expected) {
  errno = 0; int rc = __bsdthread_ctl(command, priority, voucher, flags), e = errno;
  int ok = rc == -1 && e == expected;
  printf("workqueue-refusal command=%lx priority=%lx voucher=%lx flags=%lx rc=%d errno=%d expected=%d ok=%d\n", command, priority, voucher, flags, rc, e, expected, ok);
  return ok;
}
int main(int argc, char **argv) {
  if (argc != 3) return 2;
  nonce = argv[2]; setbuf(stdout, NULL);
  int features = _pthread_workqueue_supported();
  printf("workqueue-main nonce=%s features=%x self=%p nice=%d policy=%ld\n", nonce, features,
      (void *)pthread_self(), getpriority(PRIO_PROCESS, 0), linux_observe(120));
  for (unsigned i = 0; i < JOBS; ++i) {
    int rc = _pthread_set_properties_self(1, priorities[i], 0);
    if (rc || !check_qos("self", i, priorities[i])) all_ok = 0;
  }
  if (_pthread_set_properties_self(1, 0x8ff, 0) || linux_observe(120) != 0) all_ok = 0;
  all_ok &= refuse(0x7fffffff, 0, 0, 0, ENOTSUP);
  all_ok &= refuse(0x100, 0x8ff, 0, 0x40000000, ENOTSUP);
  all_ok &= refuse(0x100, 0x8ff, 1, 1, ENOTSUP);
  all_ok &= refuse(0x100, 0x3ff, 0, 1, EINVAL);
  int setup = _pthread_workqueue_init(worker, 0, 0);
  printf("workqueue-setup rc=%d\n", setup);
  if (setup) return 3;
  int manager_refusal=_pthread_workqueue_addthreads(1,0x02000000);
  printf("workqueue-normal-manager-refusal rc=%d ok=%d\n",manager_refusal,manager_refusal==EINVAL);
  if(manager_refusal!=EINVAL)return 6;
  for (unsigned job = 0; job < JOBS; ++job) {
    int rc = _pthread_workqueue_addthreads(1, priorities[job]);
    printf("workqueue-request slot=%u rc=%d\n", job, rc);
    if (rc) return 4;
    unsigned wait;
    for (wait = 0; wait < 300 && atomic_load_explicit(&finished, memory_order_acquire) <= job; ++wait) usleep(10000);
    if (wait == 300) { puts("workqueue-timeout"); return 5; }
    usleep(100000);
  }
  int reuse = 1;
  for (unsigned i = 1; i < JOBS; ++i) reuse &= identities[0] == identities[i];
  /* Async workloop requests are now implemented and separately exercised. */
  int required = 0x400000df;
  int unsupported = features & ~required;
  printf("workqueue-complete nonce=%s workers=%u features=%x reuse=%d all_ok=%d unsupported=%d\n", nonce,
      atomic_load(&finished), features, reuse, all_ok, unsupported);
  return all_ok && reuse && !unsupported && (features & required) == required ? 0 : 1;
}
