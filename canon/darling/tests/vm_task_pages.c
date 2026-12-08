// Run in a Darling guest against the candidate native core (D315).
//
// duct-tape compiles XNU with 16 KiB pages (VMAPPLE, __ARM_16K_PG__), while a task's pages are the host's: 4 KiB here
// (vm_page_size 4096). darlingserver rounded a task's range with mach_vm_round_page, XNU's page, in two places:
// - mach_vm_protect of another task: a parent making page 5 of 8 read-only in its child made pages 4-7 read-only;
// - the shared mach_vm_remap (copy=FALSE) from another task: a remap of page 1 of a 16 KiB block returned page 0,
//   and shared and replaced the neighbouring pages too (upstream darlingserver#167, #169).
// Same-task 4 KiB remaps never reach darlingserver (served in the task, L4-D06/D223), so the probe uses a forked child.
// Also checked: a shared remap of new memory at an address that was shared and deallocated shares the new memory; a
// remap of one page of a range shared before shares that page (on the 4 KiB page this reached darlingserver's "complex
// remap" abort, which killed every process on the device), at its offset in the object; a range larger than the one
// shared before is shared or refused, never an abort; a remap to a fixed address that is 4 KiB- but not 16 KiB-aligned
// lands there. After each row the server must still answer (the harness also fails the probe if it exited).
// A read(2) into a page tells whether the child can write it (EFAULT = not writable); no signal handler is involved.
#include <errno.h>
#include <mach/mach.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

// the iOS SDK's mach/mach_vm.h is an #error; libsystem_kernel exports these (as in macOS's mach/mach_vm.h)
kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t*, mach_vm_size_t, int);
kern_return_t mach_vm_deallocate(vm_map_t, mach_vm_address_t, mach_vm_size_t);
kern_return_t mach_vm_protect(vm_map_t, mach_vm_address_t, mach_vm_size_t, boolean_t, vm_prot_t);
kern_return_t mach_vm_remap(vm_map_t, mach_vm_address_t*, mach_vm_size_t, mach_vm_offset_t, int, vm_map_t, mach_vm_address_t,
    boolean_t, vm_prot_t*, vm_prot_t*, vm_inherit_t);

static int child_pid, child_go[2], child_ready[2], child_done[2];
static mach_vm_address_t child_pages;   // eight pages the child tests for writability when told to

static mach_port_t start_child(void)
{
    char c;
    mach_port_t task = MACH_PORT_NULL;
    if (pipe(child_go) || pipe(child_ready) || pipe(child_done)) return MACH_PORT_NULL;
    child_pid = fork();
    if (child_pid < 0) return MACH_PORT_NULL;
    if (child_pid == 0) {
        int data[2];
        char res[9] = "????????";
        if (pipe(data)) _exit(3);
        write(child_ready[1], "r", 1);
        if (read(child_go[0], &c, 1) != 1) _exit(3);
        if (c == 't' && child_pages) {
            for (int i = 0; i < 8; i++) {
                write(data[1], "x", 1);
                ssize_t n = read(data[0], (char*)(child_pages + i * vm_page_size) + 64, 1);
                res[i] = n == 1 ? 'w' : (errno == EFAULT ? 'r' : 'e');
            }
            write(child_done[1], res, 8);
        }
        _exit(0);
    }
    if (read(child_ready[0], &c, 1) != 1) return MACH_PORT_NULL;
    if (task_for_pid(mach_task_self(), child_pid, &task) != KERN_SUCCESS) return MACH_PORT_NULL;
    return task;
}

static void end_child(const char* how, char* res)
{
    write(child_go[1], how, 1);
    if (res) {
        memset(res, 0, 9);
        read(child_done[0], res, 8);
    }
    waitpid(child_pid, NULL, 0);
    for (int i = 0; i < 2; i++) {
        close(child_go[i]);
        close(child_ready[i]);
        close(child_done[i]);
    }
}

// pages aligned to n pages inside 2n allocated ones
static mach_vm_address_t aligned(int n, mach_vm_address_t* block)
{
    *block = 0;
    if (mach_vm_allocate(mach_task_self(), block, 2 * n * vm_page_size, VM_FLAGS_ANYWHERE)) return 0;
    return (*block + n * vm_page_size - 1) & ~(mach_vm_address_t)(n * vm_page_size - 1);
}

static int check_protect(vm_prot_t prot, const char* want)
{
    mach_vm_address_t block, pages = aligned(8, &block);
    char res[9];
    if (!pages) { printf("FAIL protect: allocate\n"); return 0; }
    memset((void*)pages, 1, 8 * vm_page_size);
    child_pages = pages;
    mach_port_t child = start_child();
    if (!child) { printf("FAIL protect: no child task\n"); end_child("g", NULL); return 0; }
    kern_return_t kr = mach_vm_protect(child, pages + 5 * vm_page_size, vm_page_size, FALSE, prot);
    end_child("t", res);
    mach_vm_deallocate(mach_task_self(), block, 16 * vm_page_size);
    int ok = kr == KERN_SUCCESS && strcmp(res, want) == 0;
    printf("ROW protect prot=%d kr=%d child_pages=%s want=%s\n", prot, kr, res, want);
    if (!ok) printf("FAIL page 5 of 8 set to %d in a child: the child can write %s (want %s)\n", prot, res, want);
    return ok;
}

static int check_remap_second(void)
{
    mach_vm_address_t block, pages = aligned(4, &block), copy = 0;
    vm_prot_t cur, max;
    if (!pages) { printf("FAIL remap: allocate\n"); return 0; }
    for (int i = 0; i < 4; i++) *(volatile long*)(pages + i * vm_page_size) = 20 + i;
    child_pages = 0;
    mach_port_t child = start_child();
    if (!child) { printf("FAIL remap: no child task\n"); end_child("g", NULL); return 0; }
    kern_return_t kr = mach_vm_remap(mach_task_self(), &copy, vm_page_size, 0, VM_FLAGS_ANYWHERE, child,
        pages + vm_page_size, FALSE, &cur, &max, VM_INHERIT_NONE);
    long seen = kr == KERN_SUCCESS ? *(volatile long*)copy : -1;
    end_child("g", NULL);
    if (kr == KERN_SUCCESS) mach_vm_deallocate(mach_task_self(), copy, vm_page_size);
    mach_vm_deallocate(mach_task_self(), block, 8 * vm_page_size);
    printf("ROW remap_second kr=%d seen=%ld want=21\n", kr, seen);
    if (seen != 21) printf("FAIL a remap of a child's page 1 reads %ld (want 21; page 0 holds 20)\n", seen);
    return seen == 21;
}

static int check_remap_reuse(void)
{
    // in a child: allocate a page, share it here, write 1 through the copy, deallocate both; allocate new memory at the
    // same address and share that: the copy must show the new (zero) memory, not the old object's 1
    child_pages = 0;
    mach_port_t child = start_child();
    if (!child) { printf("FAIL reuse: no child task\n"); end_child("g", NULL); return 0; }
    mach_vm_address_t page = 0, copy = 0;
    vm_prot_t cur, max;
    kern_return_t kr = mach_vm_allocate(child, &page, vm_page_size, VM_FLAGS_ANYWHERE);
    if (!kr) kr = mach_vm_remap(mach_task_self(), &copy, vm_page_size, 0, VM_FLAGS_ANYWHERE, child, page, FALSE, &cur, &max, VM_INHERIT_NONE);
    if (!kr) {
        *(volatile long*)copy = 1;
        mach_vm_deallocate(mach_task_self(), copy, vm_page_size);
        mach_vm_deallocate(child, page, vm_page_size);
        kr = mach_vm_allocate(child, &page, vm_page_size, VM_FLAGS_FIXED);
    }
    copy = 0;
    if (!kr) kr = mach_vm_remap(mach_task_self(), &copy, vm_page_size, 0, VM_FLAGS_ANYWHERE, child, page, FALSE, &cur, &max, VM_INHERIT_NONE);
    long seen = kr == KERN_SUCCESS ? *(volatile long*)copy : -1;
    end_child("g", NULL);
    printf("ROW remap_reuse kr=%d seen=%ld want=0\n", kr, seen);
    if (seen != 0) printf("FAIL a remap of new memory at a reused address of a child reads %ld (want 0)\n", seen);
    return seen == 0;
}

// the server still answers a Mach call that it serves itself (another task's allocate)
static int server_alive(const char* after)
{
    child_pages = 0;
    mach_port_t child = start_child();
    mach_vm_address_t page = 0;
    kern_return_t kr = child ? mach_vm_allocate(child, &page, vm_page_size, VM_FLAGS_ANYWHERE) : KERN_FAILURE;
    end_child("g", NULL);
    printf("ROW server_alive after=%s kr=%d\n", after, kr);
    if (kr) printf("FAIL the server does not answer after %s (kr=%d)\n", after, kr);
    return kr == KERN_SUCCESS;
}

static int check_remap_subrange(void)
{
    // share a child's four pages here, then its page 1 alone: the second remap must share page 1 of the same object (a
    // write through it shows in the first copy); then share that one-page copy into the child and back: still page 1
    mach_vm_address_t block, pages = aligned(4, &block), all = 0, one = 0, there = 0, back = 0;
    vm_prot_t cur, max;
    if (!pages) { printf("FAIL subrange: allocate\n"); return 0; }
    for (int i = 0; i < 4; i++) *(volatile long*)(pages + i * vm_page_size) = 20 + i;
    child_pages = 0;
    mach_port_t child = start_child();
    if (!child) { printf("FAIL subrange: no child task\n"); end_child("g", NULL); return 0; }
    kern_return_t kr_all = mach_vm_remap(mach_task_self(), &all, 4 * vm_page_size, 0, VM_FLAGS_ANYWHERE, child, pages, FALSE,
        &cur, &max, VM_INHERIT_NONE);
    kern_return_t kr_one = kr_all ? -1 : mach_vm_remap(mach_task_self(), &one, vm_page_size, 0, VM_FLAGS_ANYWHERE, child,
        pages + vm_page_size, FALSE, &cur, &max, VM_INHERIT_NONE);
    long seen = -1, shared = -1, offset = -1;
    kern_return_t kr_there = -1, kr_back = -1;
    if (!kr_one) {
        seen = *(volatile long*)one;
        *(volatile long*)one = 77;
        shared = *(volatile long*)(all + vm_page_size);
        kr_there = mach_vm_remap(child, &there, vm_page_size, 0, VM_FLAGS_ANYWHERE, mach_task_self(), one, FALSE, &cur, &max,
            VM_INHERIT_NONE);
        if (!kr_there) kr_back = mach_vm_remap(mach_task_self(), &back, vm_page_size, 0, VM_FLAGS_ANYWHERE, child, there, FALSE,
            &cur, &max, VM_INHERIT_NONE);
        if (!kr_back) offset = *(volatile long*)back;
    }
    end_child("g", NULL);
    if (!kr_all) mach_vm_deallocate(mach_task_self(), all, 4 * vm_page_size);
    if (!kr_one) mach_vm_deallocate(mach_task_self(), one, vm_page_size);
    if (!kr_back) mach_vm_deallocate(mach_task_self(), back, vm_page_size);
    mach_vm_deallocate(mach_task_self(), block, 8 * vm_page_size);
    int ok = !kr_all && !kr_one && seen == 21 && shared == 77 && !kr_there && !kr_back && offset == 77;
    printf("ROW remap_subrange kr_all=%d kr_one=%d seen=%ld shared=%ld kr_there=%d kr_back=%d offset=%ld want=0,0,21,77,0,0,77\n",
        kr_all, kr_one, seen, shared, kr_there, kr_back, offset);
    if (!ok) printf("FAIL a remap of page 1 of a child's shared four pages (want page 1 of the same object, at its offset)\n");
    return server_alive("remap_subrange") && ok;
}

static int check_remap_larger(void)
{
    // share a child's page 0, then its pages 0-1: XNU shares both; refusing (KERN_NOT_SUPPORTED) is allowed, aborting is not
    mach_vm_address_t block, pages = aligned(4, &block), first = 0, both = 0;
    vm_prot_t cur, max;
    if (!pages) { printf("FAIL larger: allocate\n"); return 0; }
    for (int i = 0; i < 2; i++) *(volatile long*)(pages + i * vm_page_size) = 20 + i;
    child_pages = 0;
    mach_port_t child = start_child();
    if (!child) { printf("FAIL larger: no child task\n"); end_child("g", NULL); return 0; }
    kern_return_t kr_first = mach_vm_remap(mach_task_self(), &first, vm_page_size, 0, VM_FLAGS_ANYWHERE, child, pages, FALSE,
        &cur, &max, VM_INHERIT_NONE);
    kern_return_t kr_both = kr_first ? -1 : mach_vm_remap(mach_task_self(), &both, 2 * vm_page_size, 0, VM_FLAGS_ANYWHERE, child,
        pages, FALSE, &cur, &max, VM_INHERIT_NONE);
    long seen0 = kr_both ? -1 : *(volatile long*)both, seen1 = kr_both ? -1 : *(volatile long*)(both + vm_page_size);
    end_child("g", NULL);
    if (!kr_first) mach_vm_deallocate(mach_task_self(), first, vm_page_size);
    if (!kr_both) mach_vm_deallocate(mach_task_self(), both, 2 * vm_page_size);
    mach_vm_deallocate(mach_task_self(), block, 8 * vm_page_size);
    int ok = !kr_first && (kr_both == KERN_NOT_SUPPORTED || (!kr_both && seen0 == 20 && seen1 == 21));
    printf("ROW remap_larger kr_first=%d kr_both=%d seen=%ld,%ld want=0,(%d or 0 with 20,21)\n", kr_first, kr_both, seen0, seen1,
        KERN_NOT_SUPPORTED);
    if (!ok) printf("FAIL a remap of a child's pages 0-1 after its page 0 alone\n");
    return server_alive("remap_larger") && ok;
}

static int check_remap_fixed(void)
{
    // a child's page to a fixed free address here that is 4 KiB- but not 16 KiB-aligned, between two pages of ours: it lands
    // there and leaves the neighbours alone (XNU's 16 KiB page put it at the block's start, which is ours: KERN_NO_SPACE)
    mach_vm_address_t block, pages = aligned(4, &block), src_block, src = aligned(4, &src_block);
    vm_prot_t cur, max;
    if (!pages || !src) { printf("FAIL fixed: allocate\n"); return 0; }
    *(volatile long*)(src + vm_page_size) = 31;
    *(volatile long*)pages = 55;
    *(volatile long*)(pages + 2 * vm_page_size) = 57;
    mach_vm_address_t target = pages + vm_page_size, got = target;
    mach_vm_deallocate(mach_task_self(), target, vm_page_size);
    child_pages = 0;
    mach_port_t child = start_child();
    if (!child) { printf("FAIL fixed: no child task\n"); end_child("g", NULL); return 0; }
    kern_return_t kr = mach_vm_remap(mach_task_self(), &got, vm_page_size, 0, VM_FLAGS_FIXED, child, src + vm_page_size, FALSE,
        &cur, &max, VM_INHERIT_NONE);
    long seen = kr == KERN_SUCCESS && got == target ? *(volatile long*)got : -1;
    long before = *(volatile long*)pages, after = *(volatile long*)(pages + 2 * vm_page_size);
    end_child("g", NULL);
    mach_vm_deallocate(mach_task_self(), block, 8 * vm_page_size);
    mach_vm_deallocate(mach_task_self(), src_block, 8 * vm_page_size);
    int ok = kr == KERN_SUCCESS && got == target && seen == 31 && before == 55 && after == 57;
    printf("ROW remap_fixed kr=%d at=+0x%llx seen=%ld neighbours=%ld,%ld want=0,+0x%llx,31,55,57\n", kr,
        (unsigned long long)(got - pages), seen, before, after, (unsigned long long)vm_page_size);
    if (!ok) printf("FAIL a child's page remapped to a fixed 4 KiB-aligned address\n");
    return server_alive("remap_fixed") && ok;
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);   // rows reach guest.log even when a call hangs and the harness kills the probe
    printf("ROW vm_page_size=%lu\n", (unsigned long)vm_page_size);
    int ok = check_protect(VM_PROT_READ | VM_PROT_WRITE, "wwwwwwww");
    ok &= check_protect(VM_PROT_READ, "wwwwwrww");
    ok &= check_remap_second();
    ok &= check_remap_reuse();
    ok &= check_remap_subrange();
    ok &= check_remap_larger();
    ok &= check_remap_fixed();
    ok &= server_alive("end");
    printf(ok ? "VERDICT vm_task_pages PASS\n" : "VERDICT vm_task_pages FAIL\n");
    return !ok;
}
