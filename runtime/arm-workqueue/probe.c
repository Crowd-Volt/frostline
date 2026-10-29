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
extern int pthread_get_qos_class_np(pthread_t, unsigned int *, int *);

static const unsigned classes[3] = {5, 21, 5};
static const unsigned long priorities[3] = {0x1ff, 0x8ff, 0x1ff};
static _Atomic unsigned started, finished;
static int all_ok = 1;
static pthread_t identities[3];
static const char *nonce;

static void worker(unsigned long priority) {
  unsigned slot = atomic_fetch_add_explicit(&started, 1, memory_order_relaxed);
  if (slot >= 3) _exit(3);
  unsigned qos = 0; int relative = 999;
  pthread_t self = pthread_self();
  int rc = pthread_get_qos_class_np(self, &qos, &relative);
  errno = 0; int nice = getpriority(PRIO_PROCESS, 0); int error = errno;
  identities[slot] = self;
  int expected_nice = classes[slot] == 5 ? 19 : 10;
  int ok = rc == 0 && qos == classes[slot] && relative == 0
      && priority == priorities[slot] && !error && nice == expected_nice;
  if (!ok) all_ok = 0;
  printf("workqueue-worker nonce=%s slot=%u self=%p priority=%lx qos=%u relative=%d rc=%d nice=%d errno=%d ok=%d\n",
      nonce, slot, (void *)self, priority, qos, relative, rc, nice, error, ok);
  atomic_store_explicit(&finished, slot + 1, memory_order_release);
}

int main(int argc, char **argv) {
  if (argc != 3) return 2;
  nonce = argv[2]; setbuf(stdout, NULL);
  int features = _pthread_workqueue_supported();
  int setup = _pthread_workqueue_init(worker, 0, 0);
  printf("workqueue-main nonce=%s features=%x setup=%d self=%p nice=%d\n", nonce, features, setup,
      (void *)pthread_self(), getpriority(PRIO_PROCESS, 0));
  if (setup) return 3;
  for (unsigned job = 0; job < 3; ++job) {
    int rc = _pthread_workqueue_addthreads(1, priorities[job]);
    printf("workqueue-request slot=%u rc=%d\n", job, rc);
    if (rc) return 4;
    unsigned wait;
    for (wait = 0; wait < 300 && atomic_load_explicit(&finished, memory_order_acquire) <= job; ++wait) usleep(10000);
    if (wait == 300) { puts("workqueue-timeout"); return 5; }
    usleep(100000);
  }
  int reuse = identities[0] == identities[2] && identities[0] != identities[1];
  printf("workqueue-complete nonce=%s workers=%u features=%x reuse=%d all_ok=%d\n", nonce,
      atomic_load(&finished), features, reuse, all_ok);
  return all_ok && reuse && (features & 0x10) ? 0 : 1;
}
