/* Genuine Mach VM allocations in the measured ARM64 Linux 4 KiB lane.
 * No fabricated mappings or Swift/library patches. The bounded runner owns
 * compilation/execution against an explicitly pinned emulation core. */
#include <mach/mach.h>
#include <errno.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

/* The pinned iOS SDK deliberately rejects mach_vm.h. These genuine libSystem
 * interfaces use the exact declarations in the matching Mac SDK's MIG header;
 * strict linking and the real runtime remain the authority for availability. */
extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);
extern kern_return_t mach_vm_deallocate(vm_map_t, mach_vm_address_t, mach_vm_size_t);
extern kern_return_t mach_vm_protect(vm_map_t, mach_vm_address_t, mach_vm_size_t,
        boolean_t, vm_prot_t);
extern kern_return_t mach_vm_map(vm_map_t, mach_vm_address_t *, mach_vm_size_t,
        mach_vm_offset_t, int, mem_entry_name_port_t, memory_object_offset_t,
        boolean_t, vm_prot_t, vm_prot_t, vm_inherit_t);

#define VM_LOW UINT64_C(0x100000000)
#define VM_LIMIT UINT64_C(0x800000000000)
#define VM_RANGE_PAGE_MASK UINT64_C(0xfff)
#define CASES 12
#define CAPACITY (CASES + 1)

struct region {
    mach_vm_address_t address;
    mach_vm_size_t size, span;
    unsigned tag;
};
static struct region regions[CAPACITY];
static const char *nonce;
static unsigned checks, failed, held, deallocated;

static int check(const char *name, int ok)
{
    ++checks;
    failed += !ok;
    printf("vm-range-check nonce=%s name=%s passed=%d\n", nonce, name, !!ok);
    return ok;
}

static unsigned char byte_at(unsigned tag, mach_vm_size_t offset)
{
    return (unsigned char)(1 + (tag * 37 + offset) % 251);
}

static int content_matches(const struct region *region)
{
    const volatile unsigned char *bytes = (const void *)(uintptr_t)region->address;
    for (mach_vm_size_t i = 0; i < region->span; ++i)
        if (bytes[i] != byte_at(region->tag, i))
            return 0;
    return 1;
}

static int held_content_matches(void)
{
    for (unsigned i = 0; i < held; ++i)
        if (!content_matches(&regions[i]))
            return 0;
    return 1;
}

static int add_region(mach_vm_address_t address, mach_vm_size_t size,
        mach_vm_offset_t mask)
{
    mach_vm_size_t span = (size + VM_RANGE_PAGE_MASK) & ~VM_RANGE_PAGE_MASK;
    int bounded = address >= VM_LOW && address < VM_LIMIT
        && span <= VM_LIMIT - address;
    if (!check("whole-page-rounded-range", bounded)
            || !check("native-page-alignment", (address & VM_RANGE_PAGE_MASK) == 0)
            || !check("requested-mask", (address & mask) == 0)) {
        if (check("deallocate-refused-result", mach_vm_deallocate(
                mach_task_self(), address, size) == KERN_SUCCESS))
            ++deallocated;
        return 0;
    }
    int disjoint = held < CAPACITY;
    for (unsigned i = 0; i < held; ++i)
        if (address < regions[i].address + regions[i].span
                && regions[i].address < address + span)
            disjoint = 0;
    if (!check("live-spans-disjoint", disjoint))
        return 0; /* A broken overlap cannot be safely treated as new ownership. */
    if (!check("prior-writes-survive-allocation", held_content_matches())) {
        if (check("deallocate-after-prior-write-failure", mach_vm_deallocate(
                mach_task_self(), address, size) == KERN_SUCCESS))
            ++deallocated;
        return 0;
    }
    struct region region = {address, size, span, held + 1};
    regions[held++] = region;
    volatile unsigned char *bytes = (void *)(uintptr_t)address;
    int zero = 1;
    for (mach_vm_size_t i = 0; i < span; ++i) {
        if (bytes[i] != 0)
            zero = 0;
        bytes[i] = byte_at(region.tag, i);
    }
    return check("anonymous-zero-fill", zero)
        && check("real-reads-writes-isolated", held_content_matches());
}

static kern_return_t map_region(mach_vm_address_t *address,
        mach_vm_size_t size, mach_vm_offset_t mask, int flags)
{
    return mach_vm_map(mach_task_self(), address, size, mask, flags,
        MACH_PORT_NULL, 0, FALSE, VM_PROT_READ | VM_PROT_WRITE,
        VM_PROT_ALL, VM_INHERIT_DEFAULT);
}

static int fixed_owned_hole(void)
{
    const mach_vm_size_t span = UINT64_C(0x10000);
    mach_vm_address_t outer = 0;
    kern_return_t kr = mach_vm_allocate(mach_task_self(), &outer, 3 * span,
        VM_FLAGS_ANYWHERE);
    if (!check("fixed-fixture-owned-reservation", kr == KERN_SUCCESS))
        return 0;
    if (!check("fixed-fixture-whole-range", outer >= VM_LOW
            && outer < VM_LIMIT && 3 * span <= VM_LIMIT - outer)) {
        check("deallocate-invalid-fixed-fixture", mach_vm_deallocate(
            mach_task_self(), outer, 3 * span) == KERN_SUCCESS);
        return 0;
    }
    volatile unsigned char *bytes = (void *)(uintptr_t)outer;
    bytes[0] = 0xa7;
    bytes[3 * span - 1] = 0x6d;
    int ok = check("fixed-fixture-free-own-middle", mach_vm_deallocate(
        mach_task_self(), outer + span, span) == KERN_SUCCESS);
    if (ok) {
        mach_vm_address_t address = outer + span;
        kr = mach_vm_allocate(mach_task_self(), &address, span, VM_FLAGS_FIXED);
        printf("vm-range-fixed nonce=%s kr=%d requested=%llx address=%llx\n",
            nonce, kr, (unsigned long long)(outer + span),
            (unsigned long long)address);
        ok = check("explicit-fixed-exact-own-hole",
            kr == KERN_SUCCESS && address == outer + span);
        if (ok) {
            volatile unsigned char *middle = (void *)(uintptr_t)address;
            middle[0] = 0x35;
            middle[span - 1] = 0xc8;
            ok = check("fixed-real-writes-preserve-own-neighbors",
                middle[0] == 0x35 && middle[span - 1] == 0xc8
                && bytes[0] == 0xa7 && bytes[3 * span - 1] == 0x6d);
        } else if (kr == KERN_SUCCESS) {
            check("deallocate-misplaced-fixed-result", mach_vm_deallocate(
                mach_task_self(), address, span) == KERN_SUCCESS);
        }
    }
    if (check("deallocate-entire-owned-fixed-fixture", mach_vm_deallocate(
            mach_task_self(), outer, 3 * span) == KERN_SUCCESS))
        ++deallocated;
    else
        ok = 0;
    return ok;
}

static int guard_read_faults(mach_vm_address_t address)
{
    atomic_int *stage = mmap(NULL, 4096, PROT_READ | PROT_WRITE,
        MAP_ANON | MAP_SHARED, -1, 0);
    if (stage == MAP_FAILED)
        return 0;
    atomic_store(stage, 0);
    pid_t child = fork();
    if (child == 0) {
        /* No runtime call lies between the two shared stage stores. A fork
         * fault leaves 0; a successful read leaves 2, even if _exit faults. */
        atomic_store(stage, 1);
        volatile unsigned char value = *(const volatile unsigned char *)(uintptr_t)address;
        (void)value;
        atomic_store(stage, 2);
        _exit(81);
    }
    if (child < 0) {
        munmap(stage, 4096);
        return 0;
    }
    int status = 0;
    pid_t reaped;
    do {
        reaped = waitpid(child, &status, 0);
    } while (reaped < 0 && errno == EINTR);
    int observed_stage = atomic_load(stage);
    int released = munmap(stage, 4096) == 0;
    return released && observed_stage == 1 && reaped == child
        && WIFSIGNALED(status)
        && (WTERMSIG(status) == SIGSEGV || WTERMSIG(status) == SIGBUS);
}

static int maximum_none_guard(void)
{
    const mach_vm_size_t page = VM_RANGE_PAGE_MASK + 1;
    mach_vm_address_t address = 0;
    unsigned char resident[3] = {0};
    kern_return_t kr = mach_vm_map(mach_task_self(), &address, 3 * page, 0,
        VM_FLAGS_ANYWHERE, MACH_PORT_NULL, 0, FALSE, VM_PROT_NONE,
        VM_PROT_NONE, VM_INHERIT_DEFAULT);
    printf("vm-range-guard nonce=%s kr=%d address=%llx size=%llu\n",
        nonce, kr, (unsigned long long)address, (unsigned long long)(3 * page));
    if (!check("guard-none-real-reservation", kr == KERN_SUCCESS))
        return 0;
    int ok = check("guard-none-whole-range", address >= VM_LOW
        && address < VM_LIMIT && 3 * page <= VM_LIMIT - address);
    if (!ok)
        goto release;
    /* mincore distinguishes a real inaccessible mapping from a success reply
     * naming an unmapped hole. It neither reads nor writes the guard pages. */
    ok &= check("guard-none-pages-mapped",
        mincore((void *)(uintptr_t)address, 3 * page, (char *)resident) == 0);
    if (!ok)
        goto release;
    ok &= check("guard-none-actual-read-faults", guard_read_faults(address));
    errno = 0;
    int rc = mprotect((void *)(uintptr_t)address, page, PROT_READ);
    ok &= check("guard-none-bsd-elevation-refused", rc == -1 && errno == EACCES);
    ok &= check("guard-none-mach-elevation-refused", mach_vm_protect(
        mach_task_self(), address, page, FALSE, VM_PROT_READ) == KERN_PROTECTION_FAILURE);
    ok &= check("guard-none-maximum-elevation-refused", mach_vm_protect(
        mach_task_self(), address, page, TRUE, VM_PROT_READ) == KERN_PROTECTION_FAILURE);
    ok &= check("guard-none-protection-remains-allowed", mach_vm_protect(
        mach_task_self(), address, 3 * page, FALSE, VM_PROT_NONE) == KERN_SUCCESS);
    if (!ok)
        goto release;
    ok &= check("guard-none-release-owned-middle", mach_vm_deallocate(
        mach_task_self(), address + page, page) == KERN_SUCCESS);
    if (!ok)
        goto release;
    mach_vm_address_t middle = address + page;
    kr = mach_vm_allocate(mach_task_self(), &middle, page, VM_FLAGS_FIXED);
    ok &= check("guard-none-reuse-owned-middle",
        kr == KERN_SUCCESS && middle == address + page);
    if (!ok) {
        if (kr == KERN_SUCCESS && middle != address + page)
            check("guard-none-release-misplaced-middle", mach_vm_deallocate(
                mach_task_self(), middle, page) == KERN_SUCCESS);
        goto release;
    }
    volatile unsigned char *bytes = (void *)(uintptr_t)middle;
    bytes[0] = 0x62;
    ok &= check("guard-none-reuse-has-no-stale-maximum", mprotect(
        (void *)(uintptr_t)middle, page, PROT_READ) == 0
        && mprotect((void *)(uintptr_t)middle, page, PROT_READ | PROT_WRITE) == 0);
    if (!ok)
        goto release;
    bytes[page - 1] = 0xb4;
    errno = 0;
    rc = mprotect((void *)(uintptr_t)middle, 2 * page, PROT_READ);
    ok &= check("guard-none-cross-vma-elevation-refused", rc == -1 && errno == EACCES);
    /* A refusal must leave the ordinary first page writable too. */
    bytes[0] = 0xa5;
    ok &= check("guard-none-refusal-does-not-partially-protect",
        bytes[0] == 0xa5 && bytes[page - 1] == 0xb4);
    errno = 0;
    rc = mprotect((void *)(uintptr_t)address, page, PROT_WRITE);
    ok &= check("guard-none-left-fragment-retains-maximum", rc == -1 && errno == EACCES);
    errno = 0;
    rc = mprotect((void *)(uintptr_t)(address + 2 * page), page, PROT_READ);
    ok &= check("guard-none-right-fragment-retains-maximum", rc == -1 && errno == EACCES);
release:
    if (check("guard-none-release-entire-owned-fixture", mach_vm_deallocate(
            mach_task_self(), address, 3 * page) == KERN_SUCCESS))
        ++deallocated;
    else
        ok = 0;
    return ok;
}

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    nonce = argv[2];
    setbuf(stdout, NULL);
    const mach_vm_address_t hints[] = {
        UINT64_C(0x10010000), UINT64_C(0x60010000), UINT64_C(0xf0010000)
    };
    const mach_vm_offset_t masks[] = {0, UINT64_C(0xffff), UINT64_C(0x3ffffff)};
    unsigned cases = 0, aligned_maps = 0, occupied_hint = 0, fixed_hole = 0, guard_none = 0;
    for (unsigned i = 0; i < CASES; ++i) {
        int allocate = i < 3;
        mach_vm_address_t hint = hints[i % 3], address = hint;
        mach_vm_offset_t mask = allocate ? 0 : masks[(i - 3) / 3];
        mach_vm_size_t size = UINT64_C(0x10001) + i;
        kern_return_t kr = allocate
            ? mach_vm_allocate(mach_task_self(), &address, size, VM_FLAGS_ANYWHERE)
            : map_region(&address, size, mask, VM_FLAGS_ANYWHERE);
        printf("vm-range-allocation nonce=%s case=%u api=%s hint=%llx mask=%llx "
            "kr=%d address=%llx size=%llu\n", nonce, i,
            allocate ? "allocate" : "map", (unsigned long long)hint,
            (unsigned long long)mask, kr, (unsigned long long)address,
            (unsigned long long)size);
        if (!check("actual-mach-vm-call", kr == KERN_SUCCESS))
            goto cleanup;
        if (!add_region(address, size, mask))
            goto cleanup;
        ++cases;
        aligned_maps += mask != 0;
    }
    {
        mach_vm_address_t address = regions[0].address;
        mach_vm_size_t size = UINT64_C(0x10007);
        kern_return_t kr = map_region(&address, size, 0, VM_FLAGS_ANYWHERE);
        if (!check("occupied-anywhere-hint-call", kr == KERN_SUCCESS)
                || !check("occupied-anywhere-hint-not-replaced",
                    address != regions[0].address))
            goto cleanup;
        if (!add_region(address, size, 0))
            goto cleanup;
        occupied_hint = 1;
    }
    if (!fixed_owned_hole())
        goto cleanup;
    fixed_hole = 1;
    if (!maximum_none_guard())
        goto cleanup;
    guard_none = 1;
    {
        mach_vm_address_t address = hints[0];
        kern_return_t kr = mach_vm_allocate(mach_task_self(), &address,
            UINT64_MAX, VM_FLAGS_ANYWHERE);
        check("overflow-size-refused", kr != KERN_SUCCESS && address == hints[0]);
        address = hints[0];
        kr = map_region(&address, UINT64_C(0x10001), UINT64_MAX, VM_FLAGS_ANYWHERE);
        check("overflow-mask-refused", kr != KERN_SUCCESS && address == hints[0]);
    }
    {
        /* The public wrapper takes MIG for maximum RW. That case remains
         * unsupported: it must refuse, never echo a success hint. */
        mach_vm_address_t address = hints[0];
        kern_return_t kr = mach_vm_map(mach_task_self(), &address, UINT64_C(0x10001),
            0, VM_FLAGS_ANYWHERE, MACH_PORT_NULL, 0, FALSE,
            VM_PROT_READ | VM_PROT_WRITE, VM_PROT_READ | VM_PROT_WRITE,
            VM_INHERIT_DEFAULT);
        printf("vm-range-unsupported-map nonce=%s max=%d kr=%d address=%llx\n",
            nonce, VM_PROT_READ | VM_PROT_WRITE, kr, (unsigned long long)address);
        check("unimplemented-mig-map-refuses-without-false-success",
            kr == KERN_NOT_SUPPORTED && address == hints[0]);
        address = hints[0];
        kr = mach_vm_map(mach_task_self(), &address, UINT64_C(0x3000),
            0, VM_FLAGS_ANYWHERE, MACH_PORT_NULL, 0, FALSE,
            VM_PROT_NONE, VM_PROT_NONE, VM_INHERIT_DEFAULT);
        printf("vm-range-unsupported-guard-hint nonce=%s kr=%d address=%llx\n",
            nonce, kr, (unsigned long long)address);
        check("nonzero-guard-hint-not-silently-discarded",
            kr == KERN_NOT_SUPPORTED && address == hints[0]);
    }
    check("all-live-bytes-survive-fixtures", held_content_matches());
cleanup:
    while (held) {
        struct region region = regions[--held];
        if (check("deallocate-live-span", mach_vm_deallocate(mach_task_self(),
                region.address, region.size) == KERN_SUCCESS))
            ++deallocated;
    }
    printf("vm-range-complete nonce=%s checks=%u failed=%u cases=%u low-hints=%u "
        "aligned-maps=%u occupied-hint=%u fixed-hole=%u guard-none=%u deallocated=%u\n",
        nonce, checks, failed, cases, cases, aligned_maps, occupied_hint,
        fixed_hole, guard_none, deallocated);
    return failed ? 3 : 0;
}
