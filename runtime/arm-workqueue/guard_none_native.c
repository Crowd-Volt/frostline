/* Owned Linux tests of the exact extracted native guard implementation.
 * This is not a Darwin ABI or app-qualification test. */
#define _GNU_SOURCE
#include <stdint.h>
#include <stddef.h>
#include <errno.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <sys/prctl.h>
#include <linux/futex.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <fcntl.h>
#include <signal.h>
#include <limits.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <time.h>

#include "production-guard.h"

static unsigned checks, failures;
static uintptr_t next_address = UINT64_C(0x3000000000);
static void *last_allocation, *ordinary;
static atomic_int entered, release_allocation, protector_started, protector_done;
static atomic_int protector_tid;
static long protector_result, recursive_result;

static int check(const char *name, int ok)
{
    ++checks;
    failures += !ok;
    printf("guard-native-check name=%s passed=%d\n", name, !!ok);
    return ok;
}

static void *allocate_with_protection(size_t size, int protection)
{
    for (unsigned i = 0; i < 128; ++i) {
        uintptr_t address = __atomic_fetch_add(&next_address, 0x100000, __ATOMIC_RELAXED);
        void *p = mmap((void *)address, size, protection,
            MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
        if (p != MAP_FAILED) {
            last_allocation = p;
            return p;
        }
        if (errno != EEXIST)
            break;
    }
    return MAP_FAILED;
}

static void *allocate_none(size_t size) { return allocate_with_protection(size, PROT_NONE); }
static void *allocate_rw(size_t size) { return allocate_with_protection(size, PROT_READ | PROT_WRITE); }
static void *allocate_failed(size_t size) { (void)size; return MAP_FAILED; }

static int unmapped(void *p, size_t length)
{
    unsigned char vec[16];
    errno = 0;
    return mincore(p, length, vec) == -1 && errno == ENOMEM;
}

static int child_status(pid_t child)
{
    if (child <= 0)
        return -1;
    int status = 0;
    pid_t actual;
    do { actual = waitpid(child, &status, 0); } while (actual < 0 && errno == EINTR);
    return actual == child ? status : -1;
}

static int child_read_faults(void *address)
{
    atomic_int *stage = mmap(NULL, 4096, PROT_READ | PROT_WRITE,
        MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    if (stage == MAP_FAILED) return 0;
    atomic_store(stage, 0);
    pid_t child = fork();
    if (!child) {
        atomic_store(stage, 1);
        volatile unsigned char byte = *(volatile unsigned char *)address;
        (void)byte;
        atomic_store(stage, 2);
        _exit(81);
    }
    if (child < 0) { munmap(stage, 4096); return 0; }
    int s = child_status(child);
    int observed_stage = atomic_load(stage);
    int released = munmap(stage, 4096) == 0;
    return released && observed_stage == 1 && s >= 0 && WIFSIGNALED(s)
        && WTERMSIG(s) == SIGSEGV;
}

static int fault_child(int denied_syscall)
{
    pid_t child = fork();
    if (!child) {
        struct sock_filter code[] = {
            BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
            BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (unsigned)denied_syscall, 0, 1),
            BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EIO),
            BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        };
        struct sock_fprog program = {sizeof(code) / sizeof(code[0]), code};
        if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
                || prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program)) _exit(82);
        void *out = (void *)0x1234;
        long r = vm_guard_reserve_none(4096, allocate_none, &out);
        _exit(r == -EIO && out == (void *)0x1234
            && unmapped(last_allocation, 4096) ? 0 : 83);
    }
    int s = child_status(child);
    return s >= 0 && WIFEXITED(s) && WEXITSTATUS(s) == 0;
}

static void *recursive_allocate(size_t size)
{
    recursive_result = vm_guard_mprotect(ordinary, 4096, PROT_READ);
    return allocate_none(size);
}

/* The callback models the interval after a mapping exists but before its
 * guard name has been published. Production callbacks only allocate locally. */
static void *held_allocate(size_t size)
{
    void *p = allocate_none(size);
    atomic_store(&entered, 1);
    while (!atomic_load(&release_allocation)) sched_yield();
    return p;
}

static void *reserve_thread(void *argument)
{
    void **out = argument;
    long r = vm_guard_reserve_none(4096, held_allocate, out);
    return (void *)(intptr_t)r;
}

static void *protect_thread(void *argument)
{
    atomic_store(&protector_tid, (int)syscall(SYS_gettid));
    atomic_store(&protector_started, 1);
    protector_result = vm_guard_mprotect(argument, 4096, PROT_READ);
    atomic_store(&protector_done, 1);
    return NULL;
}

static int observe_protector_wait(void)
{
    char path[96], text[512];
    snprintf(path, sizeof(path), "/proc/self/task/%d/syscall", atomic_load(&protector_tid));
    struct timespec begin, now;
    if (clock_gettime(CLOCK_MONOTONIC, &begin)) return 0;
    do {
        if (atomic_load(&protector_done)) return 0;
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            ssize_t length = read(fd, text, sizeof(text) - 1);
            close(fd);
            if (length > 0) {
                text[length] = 0;
                long number = -1;
                if (sscanf(text, "%ld", &number) == 1 && number == SYS_futex)
                    return 1;
            }
        }
        usleep(1000);
        if (clock_gettime(CLOCK_MONOTONIC, &now)) return 0;
    } while (now.tv_sec - begin.tv_sec < 2);
    return 0;
}

int main(void)
{
    setbuf(stdout, NULL);
    alarm(15);
    if (!check("measured-4k-lane", sysconf(_SC_PAGESIZE) == 4096)) return 1;
    uint64_t old_mask = 0, after_mask = 0;
    check("read-initial-signal-mask", syscall(SYS_rt_sigprocmask,
        SIG_SETMASK, NULL, &old_mask, sizeof(old_mask)) == 0);
    ordinary = allocate_rw(4096);
    if (!check("ordinary-owned-page", ordinary != MAP_FAILED)) return 1;
    void *guard = (void *)0x1234;
    if (!check("real-none-reservation", vm_guard_reserve_none(
            12288, allocate_none, &guard) == 0)) return 1;
    unsigned char vec[3];
    check("real-none-pages-mapped", mincore(guard, 12288, vec) == 0);
    check("real-none-read-fault", child_read_faults(guard));
    check("read-elevation-refused", vm_guard_mprotect(guard, 4096, PROT_READ) == -EACCES);
    check("write-elevation-refused", vm_guard_mprotect(guard, 4096, PROT_WRITE) == -EACCES);
    check("execute-elevation-refused", vm_guard_mprotect(guard, 4096, PROT_EXEC) == -EACCES);
    check("none-protection-allowed", vm_guard_mprotect(guard, 12288, PROT_NONE) == 0);
    check("guard-remap-refused", vm_guard_mremap(guard, 12288, 16384,
        MREMAP_MAYMOVE, NULL) == -EACCES);
    check("guard-remap-refusal-retains-pages", mincore(guard, 12288, vec) == 0);
    check("partial-unmap", munmap((char *)guard + 4096, 4096) == 0);
    void *middle = mmap((char *)guard + 4096, 4096, PROT_READ | PROT_WRITE,
        MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (!check("reuse-own-middle", middle == (char *)guard + 4096)) return 1;
    check("reuse-has-no-stale-maximum", vm_guard_mprotect(middle, 4096, PROT_READ) == 0
        && vm_guard_mprotect(middle, 4096, PROT_READ | PROT_WRITE) == 0);
    check("cross-vma-refused-before-change", vm_guard_mprotect(middle, 8192, PROT_READ) == -EACCES);
    *(volatile unsigned char *)middle = 0x6a;
    check("ordinary-prefix-still-writable", *(volatile unsigned char *)middle == 0x6a);
    check("left-fragment-retained", vm_guard_mprotect(guard, 4096, PROT_READ) == -EACCES);
    check("right-fragment-retained", vm_guard_mprotect((char *)guard + 8192, 4096, PROT_READ) == -EACCES);
    check("release-guard-fixture", munmap(guard, 12288) == 0);
    void *again = mmap(guard, 12288, PROT_NONE,
        MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (!check("reuse-entire-address", again == guard)) return 1;
    check("whole-reuse-has-no-stale-maximum", vm_guard_mprotect(again, 12288,
        PROT_READ | PROT_WRITE) == 0);
    check("release-reuse", munmap(again, 12288) == 0);
    void *out = (void *)0x1234;
    check("allocation-failure-not-published", vm_guard_reserve_none(
        4096, allocate_failed, &out) == -ENOMEM && out == (void *)0x1234);
    check("wrong-initial-protection-refused", vm_guard_reserve_none(
        4096, allocate_rw, &out) == -EACCES && out == (void *)0x1234);
    check("wrong-protection-rolled-back", unmapped(last_allocation, 4096));
    check("name-failure-rolled-back", fault_child(SYS_prctl));
    check("query-failure-rolled-back", fault_child(SYS_ioctl));
    check("same-thread-recursion-refused", vm_guard_reserve_none(
        4096, recursive_allocate, &out) == 0 && recursive_result == -EDEADLK);
    check("release-recursion-fixture", munmap(out, 4096) == 0);
    void *published_guard = NULL;
    if (!check("publish-before-fork", vm_guard_reserve_none(
            4096, allocate_none, &published_guard) == 0)) return 1;
    atomic_store(&entered, 0); atomic_store(&release_allocation, 0);
    pthread_t reserver, protector;
    out = (void *)0x1234;
    if (!check("start-reservation-thread", pthread_create(&reserver, NULL, reserve_thread, &out) == 0)) return 1;
    while (!atomic_load(&entered)) sched_yield();
    pid_t child = fork();
    if (!child) _exit(vm_guard_mprotect(ordinary, 4096, PROT_READ) == 0
        && vm_guard_mprotect(published_guard, 4096, PROT_READ) == -EACCES ? 0 : 84);
    int status = child_status(child);
    check("fork-resets-inherited-held-gate", status >= 0 && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    if (!check("start-protection-thread", pthread_create(&protector, NULL,
            protect_thread, last_allocation) == 0)) return 1;
    while (!atomic_load(&protector_started)) sched_yield();
    /* Observe actual kernel waiting, rather than letting an unscheduled
     * protection thread impersonate serialization during a timed sleep. */
    check("protection-waits-for-unpublished-guard", observe_protector_wait());
    atomic_store(&release_allocation, 1);
    void *reserved_result = NULL;
    check("reservation-thread-joined", pthread_join(reserver, &reserved_result) == 0);
    check("protection-thread-joined", pthread_join(protector, NULL) == 0);
    check("creation-and-protection-serialized", reserved_result == NULL
        && out != (void *)0x1234 && protector_result == -EACCES);
    check("release-concurrency-fixture", munmap(out, 4096) == 0);
    check("release-published-fork-fixture", munmap(published_guard, 4096) == 0);
    *(volatile unsigned char *)ordinary = 0x37;
    long remapped = vm_guard_mremap(ordinary, 4096, 8192, MREMAP_MAYMOVE, NULL);
    if (check("ordinary-remap-still-works", remapped > 0)) {
        check("ordinary-remap-keeps-bytes", *(volatile unsigned char *)(uintptr_t)remapped == 0x37);
        check("release-ordinary", munmap((void *)(uintptr_t)remapped, 8192) == 0);
    }
    check("read-final-signal-mask", syscall(SYS_rt_sigprocmask,
        SIG_SETMASK, NULL, &after_mask, sizeof(after_mask)) == 0);
    check("signal-mask-restored", old_mask == after_mask);
    printf("guard-native-complete checks=%u failed=%u Apple-execution=0\n", checks, failures);
    return failures ? 1 : 0;
}
