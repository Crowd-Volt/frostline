/* Genuine Mach VM allocations in the measured ARM64 Linux 4 KiB lane.
 * No fabricated mappings or Swift/library patches. The bounded runner owns
 * compilation/execution against an explicitly pinned emulation core. */
#include <mach/mach.h>
#include <stdint.h>
#include <stdio.h>

/* The pinned iOS SDK deliberately rejects mach_vm.h. These genuine libSystem
 * interfaces use the exact declarations in the matching Mac SDK's MIG header;
 * strict linking and the real runtime remain the authority for availability. */
extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);
extern kern_return_t mach_vm_deallocate(vm_map_t, mach_vm_address_t, mach_vm_size_t);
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
    unsigned cases = 0, aligned_maps = 0, occupied_hint = 0, fixed_hole = 0;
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
        /* The public wrapper takes MIG for a non-default maximum. That path
         * is not implemented: it must refuse, never echo a success hint. */
        mach_vm_address_t address = hints[0];
        kern_return_t kr = mach_vm_map(mach_task_self(), &address, UINT64_C(0x10001),
            0, VM_FLAGS_ANYWHERE, MACH_PORT_NULL, 0, FALSE,
            VM_PROT_READ | VM_PROT_WRITE, VM_PROT_READ | VM_PROT_WRITE,
            VM_INHERIT_DEFAULT);
        printf("vm-range-unsupported-map nonce=%s max=%d kr=%d address=%llx\n",
            nonce, VM_PROT_READ | VM_PROT_WRITE, kr, (unsigned long long)address);
        check("unimplemented-mig-map-refuses-without-false-success",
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
        "aligned-maps=%u occupied-hint=%u fixed-hole=%u deallocated=%u\n",
        nonce, checks, failed, cases, cases, aligned_maps, occupied_hint,
        fixed_hole, deallocated);
    return failed ? 3 : 0;
}
