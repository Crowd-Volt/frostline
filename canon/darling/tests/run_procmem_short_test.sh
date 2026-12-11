#!/usr/bin/env bash
# D333: Process::readMemory()/writeMemory() move the whole range or fail with EFAULT. process_vm_readv/writev stop at the first
# page they cannot access and return the bytes moved so far without an error, and a short transfer counted as success, so
# a caller used a buffer whose tail was never written. The real Process::_readOrWriteMemory() is cut from the tree's
# darlingserver/src/process.cpp and run on the host against this process's own memory with the real system calls, over a
# range whose tail page is unmapped. The real copyinmap()/copyoutmap() are cut from duct-tape/src/memory.c and must answer
# a failed transfer with KERN_INVALID_ADDRESS, as XNU's do.
set -euo pipefail
darling=$(realpath "${1:?usage: run_procmem_short_test.sh DARLING_TREE}")
root=$darling/src/external/darlingserver

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

awk '
    /^bool DarlingServer::Process::_readOrWriteMemory\(/ { grab = 1 }
    grab { print }
    grab && /^};?$/ { exit }
' "$root/src/process.cpp" >"$work/extracted.inc"
[[ -s $work/extracted.inc ]] || { echo "FAIL: Process::_readOrWriteMemory not found in $root/src/process.cpp"; exit 2; }

cat >"$work/harness.cpp" <<'CPP'
#include <sys/mman.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <unistd.h>

#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ios>

namespace DarlingServer {
	struct Log {
		struct Sink {
			template<class T> Sink& operator<<(const T&) { return *this; }
			Sink& operator<<(std::ios_base& (*)(std::ios_base&)) { return *this; }
		};
		static constexpr int endLog = 0;
		explicit Log(const char*) {}
		Sink error() { return Sink(); }
		Sink debug() { return Sink(); }
	};

	class Process {
	public:
		bool _readOrWriteMemory(bool isWrite, uintptr_t remoteAddress, void* localBuffer, size_t length, int* errorCode) const;
		bool isDead() const { return false; }
		pid_t id() const { return getpid(); }
		pid_t nsid() const { return getpid(); }
	};
}

#include "extracted.inc"

static int failures;
#define CHECK(name, cond) do { bool ok_ = (cond); std::printf("%s %s\n", ok_ ? "ok" : "FAIL", name); if (!ok_) failures++; } while (0)

int main() {
	const size_t page = (size_t)sysconf(_SC_PAGESIZE);
	DarlingServer::Process process;

	// two pages, the second unmapped: [mapped | unmapped]
	char* region = (char*)mmap(nullptr, 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (region == MAP_FAILED || munmap(region + page, page) != 0) {
		std::perror("mmap");
		return 2;
	}
	std::memset(region, 'G', page);
	uintptr_t straddle = (uintptr_t)(region + page - 100);

	char buffer[200];
	int code = 0;
	bool read = process._readOrWriteMemory(false, straddle, buffer, sizeof(buffer), &code);
	std::printf("read over [mapped 100 | unmapped 100]: %s, code %d\n", read ? "success" : "failure", code);
	CHECK("a read that runs into an unmapped page fails", !read);
	CHECK("its error is EFAULT", !read && code == EFAULT);

	char out[200];
	std::memset(out, 'W', sizeof(out));
	code = 0;
	bool wrote = process._readOrWriteMemory(true, straddle, out, sizeof(out), &code);
	CHECK("a write that runs into an unmapped page fails", !wrote);
	CHECK("its error is EFAULT", !wrote && code == EFAULT);

	char in[100];
	code = -1;
	CHECK("a read inside the mapping succeeds", process._readOrWriteMemory(false, straddle, in, sizeof(in), &code) && code == 0);
	CHECK("and returns the task's bytes", std::memcmp(in, region + page - 100, sizeof(in)) == 0);
	code = 0;
	CHECK("a read that starts unmapped fails", !process._readOrWriteMemory(false, (uintptr_t)(region + page), in, 16, &code)
		&& code == EFAULT);
	CHECK("an empty read succeeds", process._readOrWriteMemory(false, straddle, in, 0, &code));

	if (failures) {
		std::printf("FAIL: %d check(s)\n", failures);
		return 1;
	}
	std::puts("PASS: short process_vm_readv/writev transfers fail with EFAULT");
	return 0;
}
CPP

"${CXX:-c++}" -std=gnu++17 -O1 -Wall -I "$work" "$work/harness.cpp" -o "$work/harness"
"$work/harness"

awk '
    /^kern_return_t copy(in|out)map\(/ { grab = 1 }
    grab { print }
    grab && /^};?$/ { grab = 0 }
' "$root/duct-tape/src/memory.c" >"$work/copymap.inc"
[[ $(grep -c '^kern_return_t copy' "$work/copymap.inc") == 2 ]] || { echo "FAIL: copyinmap/copyoutmap not found in memory.c"; exit 2; }
cat >"$work/copymap.c" <<'C'
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef int kern_return_t;
typedef uint64_t vm_map_offset_t, vm_map_address_t, vm_size_t;
#define KERN_SUCCESS 0
#define KERN_INVALID_ADDRESS 1
#define KERN_FAILURE 5
struct dtape_task { void* context; };
typedef struct vm_map { struct dtape_task* dtape_task; } *vm_map_t;
static struct vm_map kernel_map_storage;
#define kernel_map (&kernel_map_storage)
struct hooks {
	bool (*task_read_memory)(void*, uintptr_t, void*, size_t);
	bool (*task_write_memory)(void*, uintptr_t, const void*, size_t);
};
static bool refuse_read(void* c, uintptr_t a, void* b, size_t l) { (void)c; (void)a; (void)b; (void)l; return false; }
static bool refuse_write(void* c, uintptr_t a, const void* b, size_t l) { (void)c; (void)a; (void)b; (void)l; return false; }
static const struct hooks hooks = { refuse_read, refuse_write };
static const struct hooks* dtape_hooks = &hooks;
#include "copymap.inc"
int main(void) {
	struct dtape_task task = { NULL };
	struct vm_map map = { &task };
	char buffer[8];
	kern_return_t in = copyinmap(&map, 0x1000, buffer, sizeof(buffer));
	kern_return_t out = copyoutmap(&map, buffer, 0x1000, sizeof(buffer));
	printf("%s copyinmap of a failed read: %d (want KERN_INVALID_ADDRESS %d)\n", in == KERN_INVALID_ADDRESS ? "ok" : "FAIL", in,
		KERN_INVALID_ADDRESS);
	printf("%s copyoutmap of a failed write: %d\n", out == KERN_INVALID_ADDRESS ? "ok" : "FAIL", out);
	return in == KERN_INVALID_ADDRESS && out == KERN_INVALID_ADDRESS ? 0 : 1;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Werror=implicit-function-declaration -I "$work" "$work/copymap.c" -o "$work/copymap"
"$work/copymap"
