#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <darling/emulation/common/base.h>
#include <darling/emulation/conversion/common_at.h>
#include <darling/emulation/conversion/errno.h>
#include <darling/emulation/linux_premigration/misc/ioctl.h>
#include <darling/emulation/linux_premigration/vchroot_expand.h>
#include <darling/emulation/xnu_syscall/bsd/helper/network/route.h>
#include <darling/emulation/xnu_syscall/bsd/impl/bsdthread/pthread_canceled.h>
#include <darling/emulation/xnu_syscall/bsd/impl/dirent/getdirentries.h>
#include <darling/emulation/xnu_syscall/bsd/impl/unistd/pread.h>
#include <darling/emulation/xnu_syscall/bsd/impl/unistd/pwrite.h>
#include <darling/emulation/xnu_syscall/bsd/impl/unistd/read.h>
#include <darling/emulation/xnu_syscall/bsd/impl/unistd/readlinkat.h>
#include <darling/emulation/xnu_syscall/bsd/impl/unistd/write.h>

long linux_syscall(long a1, long a2, long a3, long a4, long a5, long a6, int nr)
{
    long result = syscall(nr, a1, a2, a3, a4, a5, a6);
    return result < 0 ? -errno : result;
}

int errno_linux_to_bsd(int result) { return result; }
int darling_route_socket_check(int fd) { (void)fd; return 0; }
long sys_pthread_canceled(int action) { (void)action; return 1; }
long __real_ioctl(int fd, int request, void *argument)
{
    (void)fd; (void)request; (void)argument;
    return -ENOTTY;
}

long darling_route_socket_read(int fd, void *buffer, unsigned long length)
{
    (void)fd; (void)buffer; (void)length;
    abort();
}

long darling_route_socket_write(int fd, const void *buffer, unsigned long length)
{
    (void)fd; (void)buffer; (void)length;
    abort();
}

int atfd(int fd) { return fd; }
int vchroot_expand(struct vchroot_expand_args *args) { (void)args; return 0; }

static void expect_large_counts(int input, int output, int file, int dir)
{
    // The 4 GiB+1 case was truncated to a successful one-byte operation.
    const size_t sizes[] = { (size_t)INT_MAX + 1, (size_t)UINT32_MAX + 2 };
    char byte[8];
    for (size_t i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
        size_t size = sizes[i];
        assert(sys_read(input, byte, size) == -EINVAL);
        assert(sys_read_nocancel(input, byte, size) == -EINVAL);
        assert(sys_write(output, byte, size) == -EINVAL);
        assert(sys_write_nocancel(output, byte, size) == -EINVAL);
        assert(sys_pread(file, byte, size, 0) == -EINVAL);
        assert(sys_pread_nocancel(file, byte, size, 0) == -EINVAL);
        assert(sys_pwrite(file, byte, size, 0) == -EINVAL);
        assert(sys_pwrite_nocancel(file, byte, size, 0) == -EINVAL);
        assert(sys_readlinkat(dir, "link", byte, size) == -EINVAL);
    }
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    int input = open("/dev/zero", O_RDONLY);
    int output = open("/dev/null", O_WRONLY);
    int dir = open(argv[1], O_RDONLY | O_DIRECTORY);
    FILE *temporary = tmpfile();
    assert(input >= 0 && output >= 0 && dir >= 0 && temporary);
    int file = fileno(temporary);
    assert(symlinkat("target", dir, "link") == 0);
    expect_large_counts(input, output, file, dir);

    const size_t two_gib = (size_t)INT_MAX + 1;
    assert(sys_pwrite(file, "q", 1, two_gib) == 1);
    char byte = '\0';
    assert(sys_pread(file, &byte, 1, two_gib) == 1 && byte == 'q');
    assert(sys_write(output, &byte, 1) == 1);

    char link[8] = {0};
    assert(sys_readlinkat(dir, "link", link, sizeof(link)) == 6);
    assert(strcmp(link, "target") == 0);
    // The Darling converter already limits the host batch to twenty entries.
    _Alignas(8) char directory_buffer[8192];
    long position = -1;
    assert(sys_getdirentries64(dir, directory_buffer, (size_t)UINT32_MAX + 1,
                              &position) > 0);

    // XNU rejects a single 2 GiB scalar request. Stream that much with a
    // reusable buffer so the probe exercises real reads within the limit.
    const size_t chunk = 8 * 1024 * 1024;
    char *buffer = malloc(chunk);
    assert(buffer);
    size_t total = 0;
    while (total < two_gib) {
        long result = sys_read(input, buffer, chunk);
        assert(result > 0 && result <= (long)chunk);
        total += (size_t)result;
    }
    assert(total == two_gib);
    printf("PASS wide BSD I/O sizes and %zu bytes read\n", total);
    free(buffer);
    assert(fclose(temporary) == 0);
    assert(close(dir) == 0 && close(output) == 0 && close(input) == 0);
    return 0;
}
