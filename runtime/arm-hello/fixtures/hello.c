/*
 * arm-hello fixture: create and join one pthread whose return value main checks.
 *
 * argv[1] is a nonce the harness chooses for each invocation. The marker line repeats it, so the
 * output of an earlier run cannot satisfy a later one. The marker also carries kern.osrelease as
 * this process reads it with sysctlbyname, the value the runtime's host check reads too.
 *
 * With argv[2] == "observe" the program stops twice on stdin so the harness can read Linux /proc
 * state of the live process: once while the worker thread is running, and once after main has
 * printed the marker and every image dyld reports as loaded (header address, slide, path and the
 * LC_UUID read from the header in memory). Each stop waits for one newline.
 *
 * Exit status: 0 only when the worker ran on another thread and returned 42; 1 otherwise; 3 or 4
 * when pthread_create or pthread_join fails.
 */
#include <errno.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>

#ifndef HELLO_WORKER_RESULT
#define HELLO_WORKER_RESULT 42
#endif

struct job {
  pthread_t creator;
  int observe;
  int other_thread;
  uint64_t tid;
};

static int wait_for_newline(void) {
  char c;
  while (read(STDIN_FILENO, &c, 1) == 1)
    if (c == '\n') return 0;
  return -1;
}

__attribute__((noinline)) static void *worker(void *arg) {
  struct job *job = arg;
  job->other_thread = !pthread_equal(pthread_self(), job->creator);
  pthread_threadid_np(NULL, &job->tid);
  if (job->observe) {
    printf("arm-hello-worker tid=%llu\n", (unsigned long long)job->tid);
    fflush(stdout);
    if (wait_for_newline()) return NULL;
  }
  return (void *)(intptr_t)HELLO_WORKER_RESULT;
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

int main(int argc, char **argv) {
  struct job job = {pthread_self(), argc > 2 && strcmp(argv[2], "observe") == 0, 0, 0};
  uint64_t main_tid = 0;
  pthread_t thread;
  void *result = NULL;
  pthread_threadid_np(NULL, &main_tid);
  int rc = pthread_create(&thread, NULL, worker, &job);
  if (rc) {
    fprintf(stderr, "arm-hello: pthread_create failed: %d\n", rc);
    return 3;
  }
  rc = pthread_join(thread, &result);
  if (rc) {
    fprintf(stderr, "arm-hello: pthread_join failed: %d\n", rc);
    return 4;
  }
  long value = (long)(intptr_t)result;
  char osrelease[64];
  size_t osrelease_len = sizeof(osrelease);
  if (sysctlbyname("kern.osrelease", osrelease, &osrelease_len, NULL, 0) != 0)
    snprintf(osrelease, sizeof(osrelease), "error-%d", errno);
  printf("arm-hello nonce=%s worker=%ld other_thread=%d main_tid=%llu worker_tid=%llu osrelease=%s\n",
         argc > 1 ? argv[1] : "", value, job.other_thread, (unsigned long long)main_tid,
         (unsigned long long)job.tid, osrelease);
  if (job.observe) {
    print_images();
    printf("arm-hello-ready\n");
    fflush(stdout);
    wait_for_newline();
  }
  fflush(stdout);
  return value == 42 && job.other_thread && main_tid != job.tid ? 0 : 1;
}
