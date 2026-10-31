/* Coherence of share-mode Mach memory entries with replaced and untracked shared memory.
 * Sol review of 0095 (h80-memory-entry-sol-review R1/R2): a different MAP_SHARED mapping at a
 * recorded address and offset, even one replacing only the last page, passed the start-only reuse
 * check and exported the old pages; the first export of an untracked MAP_SHARED range copied it
 * into a new memfd and remapped it, disconnecting the aliases it already had. Darwin reference: an
 * entry names the pages mapped at export time, and exporting never changes existing mappings.
 * Cases, all always run: whole and tail-only shared-anonymous replacement of an exported range
 * (reviewer control: the new export either names the replacement's pages with two-way aliasing or
 * is refused with KERN_NOT_SUPPORTED, and the old alias keeps the old pages); and an untracked
 * MAP_SHARED file range with two aliases, whose export must be refused leaving both aliases
 * coherent (root candidate control). Adapted from the reviewer and root proposals to this
 * controller: nonce argument, each case reported, exit 1 if any case fails. */
#include <fcntl.h>
#include <mach/mach.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);
extern kern_return_t mach_vm_deallocate(vm_map_t, mach_vm_address_t, mach_vm_size_t);
extern kern_return_t mach_vm_map(vm_map_t, mach_vm_address_t *, mach_vm_size_t,
    mach_vm_offset_t, int, mem_entry_name_port_t, memory_object_offset_t,
    boolean_t, vm_prot_t, vm_prot_t, vm_inherit_t);

static kern_return_t export_range(mach_vm_address_t base, mach_vm_size_t length,
    mach_port_t *port)
{
    memory_object_size_t size = length;
    kern_return_t kr = mach_make_memory_entry_64(mach_task_self(), &size, base,
        VM_PROT_READ | VM_PROT_WRITE | MAP_MEM_VM_SHARE, port, MACH_PORT_NULL);
    if (kr == KERN_SUCCESS && size != length) return KERN_FAILURE;
    return kr;
}

static kern_return_t import_range(mach_port_t port, mach_vm_size_t length,
    mach_vm_address_t *address)
{
    *address = 0;
    return mach_vm_map(mach_task_self(), address, length, 0, VM_FLAGS_ANYWHERE,
        port, 0, FALSE, VM_PROT_READ | VM_PROT_WRITE,
        VM_PROT_READ | VM_PROT_WRITE, VM_INHERIT_NONE);
}

static int check_replacement(int tail_only, const char **result)
{
    *result = "none";
    const mach_vm_size_t page = (mach_vm_size_t)vm_page_size;
    const mach_vm_size_t total = 3 * page;
    mach_vm_address_t base = 0, old_alias = 0, new_alias = 0;
    mach_port_t old_port = MACH_PORT_NULL, new_port = MACH_PORT_NULL;
    if (mach_vm_allocate(mach_task_self(), &base, total, VM_FLAGS_ANYWHERE)) return 10;
    memset((void *)base, 0x31, total);
    if (export_range(base, total, &old_port)) return 11;
    if (import_range(old_port, total, &old_alias)) return 12;

    mach_vm_address_t replaced = base + (tail_only ? 2 * page : 0);
    mach_vm_size_t replaced_size = tail_only ? page : total;
    if (mmap((void *)replaced, replaced_size, PROT_READ | PROT_WRITE,
        MAP_SHARED | MAP_ANON | MAP_FIXED, -1, 0) != (void *)replaced) return 13;
    memset((void *)replaced, 0x72, replaced_size);

    kern_return_t kr = export_range(replaced, replaced_size, &new_port);
    if (kr != KERN_SUCCESS && kr != KERN_NOT_SUPPORTED) return 14;
    volatile unsigned char *source = (volatile unsigned char *)replaced;
    volatile unsigned char *old = (volatile unsigned char *)(old_alias + replaced - base);
    for (mach_vm_size_t i = 0; i < replaced_size; ++i)
        if (source[i] != 0x72 || old[i] != 0x31) return 15;

    if (kr == KERN_SUCCESS) {
        if (import_range(new_port, replaced_size, &new_alias)) return 16;
        volatile unsigned char *alias = (volatile unsigned char *)new_alias;
        for (mach_vm_size_t i = 0; i < replaced_size; ++i)
            if (alias[i] != 0x72) return 17;
        alias[5] = 0xa5;
        source[replaced_size - 1] = 0x5a;
        if (source[5] != 0xa5 || alias[replaced_size - 1] != 0x5a) return 18;
        if (old[5] != 0x31 || old[replaced_size - 1] != 0x31) return 19;
    }
    if (tail_only) {
        volatile unsigned char *prefix = (volatile unsigned char *)base;
        volatile unsigned char *old_prefix = (volatile unsigned char *)old_alias;
        prefix[1] = 0x47;
        if (old_prefix[1] != 0x47) return 20;
    }
    *result = kr == KERN_SUCCESS ? "correct-alias" : "explicit-refusal";
    if (new_alias && mach_vm_deallocate(mach_task_self(), new_alias, replaced_size)) return 21;
    if (new_port && mach_port_deallocate(mach_task_self(), new_port)) return 22;
    if (mach_vm_deallocate(mach_task_self(), old_alias, total)) return 23;
    if (mach_port_deallocate(mach_task_self(), old_port)) return 24;
    if (mach_vm_deallocate(mach_task_self(), base, total)) return 25;
    return 0;
}

static int check_untracked(void) {
    const size_t page = (size_t)vm_page_size;
    /* A fresh directory inside this run's private prefix, removed again. The probe prefix has no
     * /tmp (h80 mecoherence-h80-20261031T230923Z-340616: mkdtemp failed, code 9); /private/var exists. */
    char dir[] = "/private/var/memory-entry-coherence-XXXXXX";
    if (!mkdtemp(dir)) return 9;
    char path[sizeof(dir) + 8];
    snprintf(path, sizeof(path), "%s/backing", dir);
    int fd = open(path, O_RDWR | O_CREAT | O_EXCL, 0600);
    if (fd < 0) return 10;
    unlink(path);
    rmdir(dir);
    if (ftruncate(fd, (off_t)page) < 0) return 11;
    volatile unsigned char *a = mmap(NULL, page, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    volatile unsigned char *b = mmap(NULL, page, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if ((void *)a == MAP_FAILED || (void *)b == MAP_FAILED) return 12;
    a[0] = 0x31;
    b[page - 1] = 0x72;
    if (b[0] != 0x31 || a[page - 1] != 0x72) return 13;
    mach_port_t port = MACH_PORT_NULL;
    memory_object_size_t size = page;
    kern_return_t kr = mach_make_memory_entry_64(mach_task_self(), &size,
        (memory_object_offset_t)a, VM_PROT_READ | VM_PROT_WRITE | MAP_MEM_VM_SHARE,
        &port, MACH_PORT_NULL);
    if (kr != KERN_NOT_SUPPORTED) return 14;
    if (b[0] != 0x31 || a[page - 1] != 0x72) return 15;
    a[1] = 0xa5;
    b[page - 2] = 0x5a;
    if (b[1] != 0xa5 || a[page - 2] != 0x5a) return 16;
    if (munmap((void *)a, page) || munmap((void *)b, page)) return 17;
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 3) return 2;
    const char *nonce = argv[2];
    setbuf(stdout, NULL);
    alarm(20);
    int failures = 0;
    for (int tail = 0; tail <= 1; ++tail) {
        const char *result;
        int code = check_replacement(tail, &result);
        printf("memory-coherence-case nonce=%s case=%s code=%d result=%s\n", nonce, tail ? "tail" : "whole", code, result);
        failures += code != 0;
    }
    int code = check_untracked();
    printf("memory-coherence-case nonce=%s case=untracked code=%d result=%s\n", nonce, code, code ? "none" : "explicit-refusal");
    failures += code != 0;
    printf("memory-coherence-complete nonce=%s cases=3 failures=%d\n", nonce, failures);
    return failures ? 1 : 0;
}
