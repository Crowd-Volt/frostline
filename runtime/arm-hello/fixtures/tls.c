/*
 * arm-hello TLS fixture: two threads, each with its own instance of one __thread variable. Mach-O
 * reaches it through a thread-local variable descriptor whose thunk is libdyld's __tlv_get_addr.
 *
 * argv[1] is a nonce the harness chooses for each invocation; the marker line repeats it. Main
 * and one worker each take the variable's address and store a value derived from the nonce and
 * the thread's role (1 for main, 2 for the worker). Each then waits until the other has stored
 * its value and yields 64 times, taking the address again after every yield. The address must
 * stay the same and must still hold that thread's own value. Every address is taken through a
 * volatile function pointer, so each one is a fresh __tlv_get_addr call. The marker reports both
 * threads' Linux tids, pthread_self values, addresses, final values and whether every re-read
 * matched.
 *
 * With argv[2] == "observe" the program stops once on stdin, after both threads have made every
 * one of those calls and while both are still alive (the worker waits for main to release it):
 * main prints every image dyld reports as loaded (header address, slide, path and the LC_UUID read
 * from the header in memory), then "arm-hello-ready", and waits for one newline. The harness reads
 * the Linux task list and /proc/<pid>/maps there.
 *
 * Exit status: 0 only when both threads saw stable, distinct addresses holding their own
 * values; 1 otherwise; 3 or 4 when pthread_create or pthread_join fails.
 */
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#define REREADS 64

static __thread uint64_t tls_value;

struct view {
  uint64_t tid;
  uint64_t self;
  uint64_t addr;
  uint64_t value;
  int stable;
};

struct job {
  const char *nonce;
  int observe;
  struct view view;
};

static _Atomic int stored;
static _Atomic int worker_done;
static _Atomic int released;

__attribute__((noinline)) static uint64_t *tls_address(void) { return &tls_value; }
static uint64_t *(*volatile get_address)(void) = tls_address;

/* FNV-1a over the nonce, then the role; hello.py computes the same */
static uint64_t seed(const char *nonce, int role) {
  uint64_t h = 1469598103934665603ull;
  for (const char *p = nonce; *p; p++) h = (h ^ (unsigned char)*p) * 1099511628211ull;
  return (h ^ (uint64_t)role) * 1099511628211ull;
}

static int wait_for_newline(void) {
  char c;
  while (read(STDIN_FILENO, &c, 1) == 1)
    if (c == '\n') return 0;
  return -1;
}

static void print_images(void) {
  uint32_t count = _dyld_image_count();
  for (uint32_t i = 0; i < count; i++) {
    const struct mach_header *mh = _dyld_get_image_header(i);
    const char *name = _dyld_get_image_name(i);
    char uuid[33] = "none";
    if (mh && mh->magic == MH_MAGIC_64) {
      const struct load_command *lc = (const void *)((const char *)mh + sizeof(struct mach_header_64));
      for (uint32_t c = 0; c < mh->ncmds; c++) {
        if (lc->cmd == LC_UUID) {
          const uint8_t *u = ((const struct uuid_command *)lc)->uuid;
          for (int k = 0; k < 16; k++) snprintf(uuid + 2 * k, 3, "%02x", u[k]);
          break;
        }
        lc = (const void *)((const char *)lc + lc->cmdsize);
      }
    }
    printf("arm-hello-image %u %s 0x%llx 0x%llx %s\n", i, uuid, (unsigned long long)(uintptr_t)mh,
           (unsigned long long)_dyld_get_image_vmaddr_slide(i), name ? name : "(null)");
  }
  printf("arm-hello-images %u\n", count);
}

static void run_role(const char *nonce, int role, struct view *v) {
  uint64_t want = seed(nonce, role);
  uint64_t *first = get_address();
  pthread_threadid_np(NULL, &v->tid);
  v->self = (uint64_t)(uintptr_t)pthread_self();
  *first = want;
  atomic_fetch_add(&stored, 1);
  while (atomic_load(&stored) < 2) sched_yield();
  v->stable = 1;
  for (int i = 0; i < REREADS; i++) {
    sched_yield();
    uint64_t *again = get_address();
    if (again != first || *again != want) v->stable = 0;
  }
  v->addr = (uint64_t)(uintptr_t)first;
  v->value = *get_address();
}

static void *worker(void *arg) {
  struct job *job = arg;
  run_role(job->nonce, 2, &job->view);
  atomic_store(&worker_done, 1);
  while (job->observe && !atomic_load(&released)) usleep(1000);
  return NULL;
}

int main(int argc, char **argv) {
  const char *nonce = argc > 1 ? argv[1] : "";
  struct job job = {nonce, argc > 2 && strcmp(argv[2], "observe") == 0, {0, 0, 0, 0, 0}};
  struct view mine = {0, 0, 0, 0, 0};
  pthread_t thread;
  int rc = pthread_create(&thread, NULL, worker, &job);
  if (rc != 0) {
    fprintf(stderr, "arm-hello-tls: pthread_create failed: %d\n", rc);
    return 3;
  }
  run_role(nonce, 1, &mine);
  if (job.observe) {
    while (!atomic_load(&worker_done)) sched_yield();
    print_images();
    printf("arm-hello-ready\n");
    fflush(stdout);
    wait_for_newline();
  }
  atomic_store(&released, 1);
  rc = pthread_join(thread, NULL);
  if (rc != 0) {
    fprintf(stderr, "arm-hello-tls: pthread_join failed: %d\n", rc);
    return 4;
  }
  int ok = mine.stable && job.view.stable && mine.tid != job.view.tid && mine.addr != job.view.addr &&
           mine.value == seed(nonce, 1) && job.view.value == seed(nonce, 2);
  printf("arm-hello-tls nonce=%s main_tid=%llu worker_tid=%llu main_self=0x%llx worker_self=0x%llx "
         "main_addr=0x%llx worker_addr=0x%llx main_value=0x%016llx worker_value=0x%016llx main_stable=%d "
         "worker_stable=%d rereads=%d\n",
         nonce, (unsigned long long)mine.tid, (unsigned long long)job.view.tid, (unsigned long long)mine.self,
         (unsigned long long)job.view.self, (unsigned long long)mine.addr, (unsigned long long)job.view.addr,
         (unsigned long long)mine.value, (unsigned long long)job.view.value, mine.stable, job.view.stable, REREADS);
  fflush(stdout);
  return ok ? 0 : 1;
}
