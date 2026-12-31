// Run in a Darling guest against the candidate native core (D473).
//
// Memory that calloc hands out is zero, also where a large copy lay before. The phone's allocator clears a large block,
// gives its pages back with madvise(MADV_FREE_REUSABLE) and hands the block out as cleared. The core answers a large
// vm_copy by mapping its own sealed file over the buffer (D99); when it let Linux drop such pages (D453), the file's
// bytes came back, and a cleared block held the old copy.
//   - calloc after a large copy into a block that was freed, over the sizes that programs use for pictures and pages;
//   - the same by hand: copy, clear, madvise with each of the two advices, read;
//   - a copy that nobody gave back keeps its bytes, and so does its source.
// Exits 0 when every row holds.
#include <mach/mach.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

enum { ROUNDS = 40, MARK = 0xa5 };

// volatile: a compiler knows that calloc's memory is zero and leaves the reading out
static size_t not_zero(const volatile unsigned char *at, size_t length)
{
    size_t count = 0;
    for (size_t i = 0; i < length; i++) count += at[i] != 0;
    return count;
}

static int row(const char *name, int ok)
{
    printf("ROW %s %s\n", ok ? "PASS" : "FAIL", name);
    fflush(stdout);
    return !ok;
}

int main(void)
{
    static const size_t copies[] = {80, 128, 256, 1024, 4096}, blocks[] = {48, 64, 128, 512, 2048};   // KiB
    const size_t most = 4096 * 1024;
    int failed = 0, copied = 1;
    vm_address_t source = 0;
    if (vm_allocate(mach_task_self(), &source, most, VM_FLAGS_ANYWHERE)) return 2;
    memset((void *)source, MARK, most);

    for (size_t c = 0; c < sizeof copies / sizeof *copies; c++) {
        size_t old = 0, taken = 0;
        for (int round = 0; round < ROUNDS; round++) {
            size_t length = copies[c] * 1024;
            unsigned char *copy = malloc(length);
            if (!copy || vm_copy(mach_task_self(), source, length, (vm_address_t)copy)) return 2;
            copied &= copy[0] == MARK && copy[length - 1] == MARK;
            free(copy);
            unsigned char *cleared[sizeof blocks / sizeof *blocks];
            for (size_t b = 0; b < sizeof blocks / sizeof *blocks; b++) {
                if (!(cleared[b] = calloc(1, blocks[b] * 1024))) return 2;
                old += not_zero(cleared[b], blocks[b] * 1024);
                taken++;
            }
            for (size_t b = 0; b < sizeof blocks / sizeof *blocks; b++) free(cleared[b]);
        }
        char name[120];
        snprintf(name, sizeof name, "calloc after a copy of %zu KiB: %zu bytes that are not zero in %zu blocks", copies[c], old, taken);
        failed |= row(name, old == 0);
    }
    failed |= row("every copy held the bytes of its source", copied);

    static const int advices[] = {MADV_FREE, MADV_FREE_REUSABLE};
    for (int a = 0; a < 2; a++) {
        const size_t length = 256 * 1024;
        vm_address_t buffer = 0;
        if (vm_allocate(mach_task_self(), &buffer, length, VM_FLAGS_ANYWHERE)
            || vm_copy(mach_task_self(), source, length, buffer)) return 2;
        memset((void *)(buffer + length / 4), 0, length / 2);   // the middle half cleared and given back, as the allocator does
        if (madvise((void *)(buffer + length / 4), length / 2, advices[a])) return 2;
        const unsigned char *at = (const unsigned char *)buffer;
        char name[120];
        size_t old = not_zero(at + length / 4, length / 2);
        snprintf(name, sizeof name, "cleared and given back with advice %d: %zu bytes that are not zero", advices[a], old);
        failed |= row(name, old == 0);
        failed |= row("the rest of that copy keeps its bytes",
            not_zero(at, length / 4) == length / 4 && not_zero(at + length * 3 / 4, length / 4) == length / 4);
        vm_deallocate(mach_task_self(), buffer, length);
    }
    failed |= row("the source keeps its bytes", not_zero((const unsigned char *)source, most) == most);
    return failed;
}
