/* D393 guest probe: what a program is told about its own memory. Crash reporters, performance libraries and apps themselves read these
 * figures. The footprint is XNU's name for the memory of a program's own that is resident or compressed (osfmk/kern/task.c, TASK_VM_INFO).
 * Needs no network. Exits 0 when every check holds. */
#include <fcntl.h>
#include <mach/mach.h>
#include <os/proc.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

enum { MB = 1 << 20 };
static int failed;

static void row(const char *name, bool ok, const char *detail)
{
    printf("ROW %-66s %s %s\n", name, ok ? "ok" : "FAIL", detail);
    fflush(stdout);
    failed += !ok;
}

static task_vm_info_data_t now(void)
{
    task_vm_info_data_t v = { 0 };
    mach_msg_type_number_t n = TASK_VM_INFO_COUNT;
    if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&v, &n))
        memset(&v, 0, sizeof(v));
    return v;
}

static double mb(int64_t bytes) { return bytes / (double)MB; }
static bool about(int64_t bytes, int want) { return mb(bytes) > want * 0.95 && mb(bytes) < want * 1.05 + 1; }

static char *touched(size_t size)
{
    char *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    for (size_t i = 0; p != MAP_FAILED && i < size; i += 4096)
        p[i] = (char)(i >> 12 | 1);
    return p;
}

int main(void)
{
    char d[300], path[] = "/tmp/memory_figures.XXXXXX";
    task_vm_info_data_t a = now(), b, c, e, f;

    snprintf(d, sizeof(d), "footprint %.1f, own %.1f, of files %.1f, resident %.1f MB", mb(a.phys_footprint), mb(a.internal), mb(a.external), mb(a.resident_size));
    row("a footprint is given, and is less than all that is resident", a.phys_footprint > MB / 4 && a.phys_footprint < a.resident_size &&
        a.phys_footprint == a.internal + a.compressed, d);

    char *big = touched(64 * MB);
    b = now();
    snprintf(d, sizeof(d), "grew by %.1f MB", mb(b.phys_footprint - a.phys_footprint));
    row("64 MB written: the footprint follows", about(b.phys_footprint - a.phys_footprint, 64), d);
    munmap(big, 64 * MB);
    c = now();
    snprintf(d, sizeof(d), "fell by %.1f MB, the highest stays at %.1f of %.1f", mb(b.phys_footprint - c.phys_footprint), mb(c.ledger_phys_footprint_peak), mb(b.phys_footprint));
    row("given back: it falls, and the highest one stays", about(b.phys_footprint - c.phys_footprint, 64) && c.ledger_phys_footprint_peak >= (int64_t)b.phys_footprint &&
        c.resident_size_peak + 2 * MB >= b.resident_size, d);   /* (Linux keeps the two counts apart, and either can be some pages behind) */

    int fd = mkstemp(path);
    char *block = calloc(1, MB);
    for (int i = 0; fd >= 0 && i < 32; i++)
        if (write(fd, block, MB) != MB)
            break;
    free(block);
    c = now();
    volatile char sum = 0;
    char *file = mmap(NULL, 32 * MB, PROT_READ, MAP_PRIVATE, fd, 0);
    for (size_t i = 0; file != MAP_FAILED && i < 32 * MB; i += 4096)
        sum += file[i];
    e = now();
    snprintf(d, sizeof(d), "of files %.1f MB more, footprint %.1f MB more", mb(e.external - c.external), mb(e.phys_footprint - c.phys_footprint));
    row("32 MB of a file read through a mapping: not in the footprint", about(e.external - c.external, 32) && mb(e.phys_footprint - c.phys_footprint) < 1, d);
    munmap(file, 32 * MB);
    close(fd);
    unlink(path);

    struct { task_vm_info_data_t v; char after[64]; } small;
    memset(&small, 0x5a, sizeof(small));
    mach_msg_type_number_t n = TASK_VM_INFO_REV0_COUNT;
    kern_return_t kr = task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&small.v, &n);
    unsigned char next = ((unsigned char *)&small.v)[TASK_VM_INFO_REV0_COUNT * sizeof(natural_t)];
    snprintf(d, sizeof(d), "answer %d, %u words, the byte behind it 0x%x", kr, n, next);
    row("a caller of the first form, without a footprint, gets that form", !kr && n == TASK_VM_INFO_REV0_COUNT && next == 0x5a, d);

    struct rusage u = { 0 };
    int g = getrusage(RUSAGE_SELF, &u);
    f = now();
    snprintf(d, sizeof(d), "%.1f MB, task_info says %.1f", mb(u.ru_maxrss), mb(f.resident_size_peak));
    row("getrusage(): the most memory it had is in bytes", !g && mb(u.ru_maxrss) > 0.9 * mb(f.resident_size_peak) && mb(u.ru_maxrss) < 1.1 * mb(f.resident_size_peak), d);

    pid_t child = fork();
    if (child == 0) {
        touched(32 * MB);
        _exit(0);
    }
    int status = -1;
    memset(&u, 0, sizeof(u));
    pid_t got = wait4(child, &status, 0, &u);
    snprintf(d, sizeof(d), "%.1f MB", mb(u.ru_maxrss));
    row("wait4(): so is that of a child that wrote 32 MB", got == child && !status && mb(u.ru_maxrss) > 32 && mb(u.ru_maxrss) < 4096, d);

    size_t left = os_proc_available_memory();
    snprintf(d, sizeof(d), "%zu", left);
    row("os_proc_available_memory(): 0, a simulator's app has no limit", left == 0 && f.limit_bytes_remaining == 0, d);
    printf("%s memory_figures: %d failed\n", failed ? "FAIL" : "PASS", failed);
    return failed ? 1 : 0;
}
