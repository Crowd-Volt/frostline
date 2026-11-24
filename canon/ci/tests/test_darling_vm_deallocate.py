"""Exercise the shipped Mach deallocation paths with Linux memfd mappings."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SERIES = ROOT / 'canon/darling/series'
TRAP_PATCH = SERIES / '0245-D265-round-self-vm-deallocate-to-host-pages.patch'
SERVER_PATCH = SERIES / '0246-D266-round-server-vm-deallocate-to-host-pages.patch'
CC = shutil.which('cc')
DEVICE = os.environ.get('FROSTLINE_MEMORY_TEST_DEVICE')
CGROUP = os.environ.get('FROSTLINE_MEMORY_TEST_CGROUP')

COMMON_PREAMBLE = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

enum { KERN_SUCCESS = 0, KERN_FAILURE = 5, KERN_INVALID_ARGUMENT = 4 };

"""

TRAP_PREAMBLE = COMMON_PREAMBLE + r"""
/* Select the ARM64 trap in a native Linux harness. */
#ifndef __aarch64__
#define __arm64__ 1
#endif
typedef int kern_return_t;
typedef unsigned mach_port_name_t;
typedef uint64_t mach_vm_address_t;
typedef uint64_t mach_vm_size_t;
typedef uint64_t mach_vm_offset_t;
static mach_port_name_t mach_task_self(void) { return 1; }
static int dserver_rpc_mach_vm_deallocate(mach_port_name_t target,
                                         mach_vm_address_t address,
                                         mach_vm_size_t size) {
    (void)target;
    (void)address;
    (void)size;
    return KERN_INVALID_ARGUMENT;
}
#define __simple_printf(...) ((void)0)
#define __simple_abort() abort()
#define deallocate(address, size) _kernelrpc_mach_vm_deallocate_trap_impl(mach_task_self(), address, size)
"""

SERVER_PREAMBLE = COMMON_PREAMBLE + r"""
typedef int kern_return_t;
typedef void *vm_map_t;
typedef uintptr_t vm_offset_t;
typedef uintptr_t vm_size_t;
#define deallocate(address, size) vm_deallocate(NULL, address, size)
"""

HARNESS = r"""
int main(void) {
    const size_t page = sysconf(_SC_PAGESIZE);
    const size_t bytes = 1412376;
    const size_t offsets[] = {page / 8, page / 4, page / 2, 5 * page / 8, 3 * page / 4, 7 * page / 8, 0};
    unsigned char residency;
    for (size_t iteration = 0; iteration < 200; iteration++) {
        size_t offset = offsets[iteration % (sizeof(offsets) / sizeof(offsets[0]))];
        size_t length = (offset + bytes + page - 1) & ~(page - 1);
        unsigned char *reserved = mmap(NULL, length + 2 * page, PROT_NONE,
                                       MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (reserved == MAP_FAILED)
            return 2;
        int fd = memfd_create("darling-ool-regression", MFD_CLOEXEC);
        if (fd == -1 || ftruncate(fd, (off_t)length) != 0)
            return 3;
        unsigned char *mapped = mmap(reserved + page, length, PROT_READ | PROT_WRITE,
                                     MAP_PRIVATE | MAP_FIXED, fd, 0);
        if (mapped == MAP_FAILED || close(fd) != 0)
            return 4;
        for (size_t index = 0; index < length; index += page)
            mapped[index] = 1;
        if (deallocate((uintptr_t)mapped + offset, bytes) != KERN_SUCCESS)
            return 5;
        for (size_t index = 0; index < length; index += page) {
            if (mincore(mapped + index, page, &residency) != -1 || errno != ENOMEM)
                return 6;
        }
        if (mincore(reserved, page, &residency) != 0 ||
            mincore(mapped + length, page, &residency) != 0)
            return 7;
        if (munmap(reserved, length + 2 * page) != 0)
            return 8;
    }
    if (deallocate(0, 0) != KERN_SUCCESS ||
        deallocate(UINTPTR_MAX, 2) != KERN_INVALID_ARGUMENT)
        return 1;
    if (deallocate(UINTPTR_MAX - page + 1, page - 1) != KERN_FAILURE)
        return 9;
    return 0;
}
"""


def function_from_patch(patch, after):
    first_hunk = re.split(r'^@@ .* @@.*$', patch.read_text(), flags=re.M)[1]
    prefixes = (' ', '+') if after else (' ', '-')
    return '\n'.join(line[1:] for line in first_hunk.splitlines() if line.startswith(prefixes))


@unittest.skipUnless(sys.platform == 'linux' and CC, 'requires a Linux C compiler')
class MachDeallocateTests(unittest.TestCase):
    def test_unaligned_ool_deallocation_releases_all_pages(self):
        if os.sysconf('SC_PAGE_SIZE') != 4096:
            self.skipTest('the ARM64 kit uses 4 KiB host pages')
        self.check_deallocation(TRAP_PATCH, TRAP_PREAMBLE, before_result=5)

    def test_server_deallocation_releases_all_pages_and_returns_mach_status(self):
        self.check_deallocation(SERVER_PATCH, SERVER_PREAMBLE, before_result=6)

    def check_deallocation(self, patch, preamble, before_result):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'deallocate.c'
            binary = Path(temp) / 'deallocate'
            for after, expected in ((False, before_result), (True, 0)):
                with self.subTest(after=after):
                    source.write_text(preamble + function_from_patch(patch, after) + HARNESS)
                    subprocess.run(
                        [CC, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', str(source), '-o', str(binary)],
                        check=True, capture_output=True, text=True, timeout=15,
                    )
                    result = subprocess.run([str(binary)], check=False, timeout=15)
                    self.assertEqual(result.returncode, expected)


@unittest.skipUnless(DEVICE and CGROUP, 'requires a live LocalSend fixture and its cgroup')
class LocalSendMemoryTests(unittest.TestCase):
    """Run on a dedicated Lab 3 LocalSend device with a 402x874 logical screen."""

    def test_shared_memory_stays_bounded_across_ui_verified_taps(self):
        cgroup = Path(CGROUP)
        self.assertTrue(cgroup.name.startswith('ios-linux-app-'))

        def shmem():
            stats = dict(line.split() for line in (cgroup / 'memory.stat').read_text().splitlines())
            return int(stats['shmem'])

        baseline_shmem = shmem()
        memory_current = cgroup / 'memory.current'
        baseline_total = int(memory_current.read_text())
        for _ in range(20):
            for x, label in ((67, 'Receive via link'), (201, 'Selection')):
                result = subprocess.run(
                    ['frostline', '--device', DEVICE, 'tap', str(x), '800',
                     '--expect-visible', label, '--json'],
                    capture_output=True, text=True, timeout=45,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertLessEqual(shmem() - baseline_shmem, 512 * 1024**2)
            self.assertLessEqual(int(memory_current.read_text()) - baseline_total, 1024**3)


if __name__ == '__main__':
    unittest.main()
