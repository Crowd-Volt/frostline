package main

// Process containment for the native worker (security review finding 1). The
// worker contains itself before it reads any input and refuses to continue when
// a step is unavailable: there is no unconfined fallback. This is the only jail
// around the worker: it needs no user namespace, no setuid helper and no
// AppArmor profile, so it works for any member on a stock Ubuntu 24.04 kernel
// (kernel.apparmor_restrict_unprivileged_userns=1). The launcher adds the
// systemd scope, rlimits, no_new_privs from exec and an empty environment.
//
//   - no_new_privs on every thread, and the process is not dumpable (no core
//     file, no same-uid ptrace or /proc/<pid> access from outside).
//   - Landlock ABI 4 or newer (goru re-review finding 1): every filesystem right of
//     the running ABI is handled and no rule is added, so no path can be opened,
//     listed, written, truncated, created or executed, and TCP bind and connect are
//     handled. Landlock also confines ptrace to the worker's own domain on every
//     ABI. ABI 1 and 2 cannot restrict truncation and ABI 3 has no network
//     rights, so an older ABI refuses the worker (fail closed). ABI 6 also scopes
//     signals and abstract Unix sockets to the worker's own domain; on ABI 4 and
//     5 those two rest on seccomp alone (see SECURITY.md).
//   - seccomp (all threads, native architecture only) is a strict allowlist with
//     default EPERM (allowedSyscalls and the conditional rules in seccompFilter):
//     memory, futexes, sleeping, signals to itself, the poller, read, write and
//     close on descriptors it already holds, threads, and exit. Nothing that takes
//     a path (so no stat, readlink, xattr or statfs probe of the host), no
//     sockets, processes, IPC, namespaces, mounts, scheduler, personality, sync,
//     inotify or AIO calls, and ENOSYS for every number from 450 on.
//
// The worker closes every inherited descriptor above stderr first
// (close_range), and caps its core, data, CPU and open-file limits.

import (
	"errors"
	"fmt"
	"os"
	"runtime"
	"slices"
	"strconv"
	"syscall"
	"unsafe"

	"golang.org/x/sys/unix"
)

const (
	bpfLd   = 0x00
	bpfW    = 0x00
	bpfAbs  = 0x20
	bpfJmp  = 0x05
	bpfJeq  = 0x10
	bpfJge  = 0x30
	bpfJset = 0x40
	bpfK    = 0x00
	bpfRet  = 0x06

	seccompDataNr   = 0
	seccompDataArch = 4
	seccompDataArg0 = 16 // low 32 bits of the first argument on little-endian targets
	seccompDataArg2 = 32 // low 32 bits of the third argument

	namespaceFlags = unix.CLONE_NEWNS | unix.CLONE_NEWUSER | unix.CLONE_NEWPID | unix.CLONE_NEWNET |
		unix.CLONE_NEWIPC | unix.CLONE_NEWUTS | unix.CLONE_NEWCGROUP | unix.CLONE_NEWTIME
)

// allowedSyscalls are the only system calls the contained worker makes without
// conditions: measured with strace on the real worker after seccomp() (the Go
// runtime, wazero's compiler engine, esbuild and the bridge), plus the runtime's
// exit, munmap, clock and random fallbacks. Every other number answers EPERM:
// no path lookups of any kind (stat, access, readlink, xattrs, statfs, chdir,
// open), no sockets, no new processes, no IPC, no scheduler or personality
// changes, no sync, no inotify or AIO, no new descriptors.
var allowedSyscalls = []uintptr{
	unix.SYS_READ, unix.SYS_WRITE, unix.SYS_CLOSE,
	unix.SYS_MMAP, unix.SYS_MUNMAP, unix.SYS_MPROTECT, unix.SYS_MADVISE,
	unix.SYS_FUTEX, unix.SYS_NANOSLEEP, unix.SYS_CLOCK_GETTIME, unix.SYS_SCHED_YIELD,
	unix.SYS_GETPID, unix.SYS_GETTID, unix.SYS_GETRANDOM,
	unix.SYS_RT_SIGRETURN, unix.SYS_RT_SIGPROCMASK, unix.SYS_SIGALTSTACK, unix.SYS_RESTART_SYSCALL,
	unix.SYS_EPOLL_PWAIT, unix.SYS_EPOLL_CTL,
	unix.SYS_EXIT, unix.SYS_EXIT_GROUP,
}

// allowedPrctl: naming the runtime's anonymous mappings, and reading the state
// containment set. Every other option (PR_SET_PDEATHSIG, PR_SET_DUMPABLE,
// PR_SET_PTRACER, PR_SET_CHILD_SUBREAPER, ...) answers EPERM.
var allowedPrctl = []uint32{unix.PR_SET_VMA, unix.PR_GET_NO_NEW_PRIVS, unix.PR_GET_DUMPABLE, unix.PR_GET_PDEATHSIG,
	unix.PR_GET_SECCOMP}

// firstUnreviewedSyscall: this and every later number answer ENOSYS, so a later
// kernel adds no surface. The number is the same on amd64 and arm64 from 424 on.
const firstUnreviewedSyscall = 450

// minLandlockABI covers every right the worker relies on: truncation (ABI 3)
// and TCP bind and connect (ABI 4).
const minLandlockABI = 4

// maxOpenFiles caps RLIMIT_NOFILE: the bridge socket, the standard streams and
// the runtime's poller need fewer than a dozen descriptors.
const maxOpenFiles = 64

func stmt(code uint16, k uint32) unix.SockFilter { return unix.SockFilter{Code: code, K: k} }

func jump(code uint16, k uint32, jt, jf uint8) unix.SockFilter {
	return unix.SockFilter{Code: code, K: k, Jt: jt, Jf: jf}
}

// seccompFilter is a strict allowlist (default EPERM) for the worker with
// process ID pid. Conditional rules: clone only for threads; kill and tgkill only
// on itself; sched_getaffinity only on itself; prlimit64 only to read its own
// limits; prctl only for allowedPrctl; ioctl answers ENOTTY (the runtime's
// terminal probe of stderr).
func seccompFilter(pid int) []unix.SockFilter {
	eperm := uint32(unix.SECCOMP_RET_ERRNO | uint32(unix.EPERM))
	enosys := uint32(unix.SECCOMP_RET_ERRNO | uint32(unix.ENOSYS))
	allow := uint32(unix.SECCOMP_RET_ALLOW)
	ld := func(off uint32) unix.SockFilter { return stmt(bpfLd|bpfW|bpfAbs, off) }
	ret := func(action uint32) unix.SockFilter { return stmt(bpfRet|bpfK, action) }
	prog := []unix.SockFilter{
		ld(seccompDataArch),
		jump(bpfJmp|bpfJeq|bpfK, nativeAudit, 1, 0),
		ret(unix.SECCOMP_RET_KILL_PROCESS),
		ld(seccompDataNr),
	}
	if runtime.GOARCH == "amd64" {
		// The x32 ABI shares the x86_64 audit architecture.
		prog = append(prog, jump(bpfJmp|bpfJge|bpfK, 0x40000000, 0, 1), ret(eperm))
	}
	prog = append(prog, jump(bpfJmp|bpfJge|bpfK, firstUnreviewedSyscall, 0, 1), ret(enosys))
	// clone3 hides its flags behind a pointer: ENOSYS keeps Go's clone path.
	prog = append(prog, jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_CLONE3), 0, 1), ret(enosys))
	for _, nr := range allowedSyscalls {
		prog = append(prog, jump(bpfJmp|bpfJeq|bpfK, uint32(nr), 0, 1), ret(allow))
	}
	prog = append(prog, jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_IOCTL), 0, 1),
		ret(uint32(unix.SECCOMP_RET_ERRNO|uint32(unix.ENOTTY))))
	// Each conditional block below ends in a return, so the number is still in the
	// accumulator for the next block only on its "not this call" path.
	// clone: threads only (the Go runtime's CLONE_THREAD), never a namespace.
	prog = append(prog,
		jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_CLONE), 0, 5),
		ld(seccompDataArg0),
		jump(bpfJmp|bpfJset|bpfK, namespaceFlags, 2, 0),
		jump(bpfJmp|bpfJset|bpfK, unix.CLONE_THREAD, 0, 1),
		ret(allow),
		ret(eperm),
	)
	for _, nr := range []uintptr{unix.SYS_KILL, unix.SYS_TGKILL} { // itself only
		prog = append(prog,
			jump(bpfJmp|bpfJeq|bpfK, uint32(nr), 0, 4),
			ld(seccompDataArg0),
			jump(bpfJmp|bpfJeq|bpfK, uint32(pid), 0, 1),
			ret(allow),
			ret(eperm),
		)
	}
	// sched_getaffinity: 0 or its own process ID.
	prog = append(prog,
		jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_SCHED_GETAFFINITY), 0, 5),
		ld(seccompDataArg0),
		jump(bpfJmp|bpfJeq|bpfK, 0, 1, 0),
		jump(bpfJmp|bpfJeq|bpfK, uint32(pid), 0, 1),
		ret(allow),
		ret(eperm),
	)
	// prlimit64: read only (no new limit), on 0 or its own process ID.
	prog = append(prog,
		jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_PRLIMIT64), 0, 9),
		ld(seccompDataArg2),
		jump(bpfJmp|bpfJeq|bpfK, 0, 0, 6),
		ld(seccompDataArg2+4),
		jump(bpfJmp|bpfJeq|bpfK, 0, 0, 4),
		ld(seccompDataArg0),
		jump(bpfJmp|bpfJeq|bpfK, 0, 1, 0),
		jump(bpfJmp|bpfJeq|bpfK, uint32(pid), 0, 1),
		ret(allow),
		ret(eperm),
	)
	// prctl: the option is an int (the kernel reads the low 32 bits, as this does).
	prog = append(prog, jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_PRCTL), 0, uint8(len(allowedPrctl)+3)), ld(seccompDataArg0))
	for i, option := range allowedPrctl {
		prog = append(prog, jump(bpfJmp|bpfJeq|bpfK, option, uint8(len(allowedPrctl)-i), 0))
	}
	prog = append(prog, ret(eperm), ret(allow))
	return append(prog, ret(eperm))
}

func landlockRights(abi int) (fs, net, scoped uint64, size uintptr) {
	fs = 1<<13 - 1 // execute .. make_sym (ABI 1)
	size = 8
	if abi >= 2 {
		fs |= unix.LANDLOCK_ACCESS_FS_REFER
	}
	if abi >= 3 {
		fs |= unix.LANDLOCK_ACCESS_FS_TRUNCATE
	}
	if abi >= 4 {
		net = unix.LANDLOCK_ACCESS_NET_BIND_TCP | unix.LANDLOCK_ACCESS_NET_CONNECT_TCP
		size = 16
	}
	if abi >= 5 {
		fs |= unix.LANDLOCK_ACCESS_FS_IOCTL_DEV
	}
	if abi >= 6 {
		scoped = unix.LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET | unix.LANDLOCK_SCOPE_SIGNAL
		size = 24
	}
	return
}

// queryLandlockABI asks the kernel for its Landlock ABI (a test replaces it to
// stand in for an older kernel).
var queryLandlockABI = func() (int, error) {
	abi, _, e := unix.Syscall(unix.SYS_LANDLOCK_CREATE_RULESET, 0, 0, unix.LANDLOCK_CREATE_RULESET_VERSION)
	if e != 0 {
		return 0, e
	}
	return int(abi), nil
}

// landlockABI returns the running ABI, or the reason the worker must refuse.
func landlockABI() (int, error) {
	abi, err := queryLandlockABI()
	if err != nil || abi < 1 {
		return 0, fmt.Errorf("containment: Landlock is unavailable (%v); the goru engine needs Landlock ABI %d: "+
			"Linux 6.7 or newer with landlock in the boot lsm= list", err, minLandlockABI)
	}
	if abi < minLandlockABI {
		return 0, fmt.Errorf("containment: this kernel has Landlock ABI %d; the goru engine needs ABI %d "+
			"(Linux 6.7 or newer) to restrict truncation and TCP", abi, minLandlockABI)
	}
	return abi, nil
}

// contain applies the containment to every thread of this process. Nothing it
// restricts can be undone, and a failure is returned for the caller to exit on.
func contain() error {
	// The ABI is checked before anything is applied: a refused kernel leaves the
	// process as it was, and the caller exits.
	if _, err := landlockABI(); err != nil {
		return err
	}
	if err := restrictPrivileges(); err != nil {
		return err
	}
	if err := restrictLandlock(); err != nil {
		return err
	}
	return restrictSyscalls()
}

// restrictPrivileges sets no_new_privs on every thread and makes the process not
// dumpable: no core file, and no ptrace or /proc/<pid> access from other
// processes of the same user.
func restrictPrivileges() error {
	if _, _, e := syscall.AllThreadsSyscall(syscall.SYS_PRCTL, unix.PR_SET_NO_NEW_PRIVS, 1, 0); e != 0 {
		return fmt.Errorf("containment: no_new_privs: %w", e)
	}
	if err := unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0); err != nil {
		return fmt.Errorf("containment: dumpable: %w", err)
	}
	return nil
}

// restrictLandlock enforces a ruleset that handles every right of the running ABI
// and grants none (no_new_privs must already be set).
func restrictLandlock() error {
	abi, err := landlockABI()
	if err != nil {
		return err
	}
	fs, net, scoped, size := landlockRights(abi)
	attr := unix.LandlockRulesetAttr{Access_fs: fs, Access_net: net, Scoped: scoped}
	ruleset, _, e := unix.Syscall(unix.SYS_LANDLOCK_CREATE_RULESET, uintptr(unsafe.Pointer(&attr)), size, 0)
	if e != 0 {
		return fmt.Errorf("containment: Landlock ruleset: %w", e)
	}
	_, _, e = syscall.AllThreadsSyscall(unix.SYS_LANDLOCK_RESTRICT_SELF, ruleset, 0, 0)
	_ = unix.Close(int(ruleset))
	if e != 0 {
		return fmt.Errorf("containment: Landlock restrict: %w", e)
	}
	return nil
}

// restrictSyscalls loads the seccomp filter on every thread.
func restrictSyscalls() error {
	filter := seccompFilter(os.Getpid())
	prog := unix.SockFprog{Len: uint16(len(filter)), Filter: &filter[0]}
	r, _, e := unix.Syscall(unix.SYS_SECCOMP, unix.SECCOMP_SET_MODE_FILTER, unix.SECCOMP_FILTER_FLAG_TSYNC,
		uintptr(unsafe.Pointer(&prog)))
	runtime.KeepAlive(filter)
	if e != 0 {
		return fmt.Errorf("containment: seccomp: %w", e)
	}
	if r != 0 {
		return errors.New("containment: seccomp did not reach every thread")
	}
	return nil
}

// closeInherited closes every descriptor above stderr except the Go runtime
// poller's own epoll and eventfd (isRuntimePoller), which package initialization
// can already have opened (wazero reads /sys through os on arm64): closing those
// would break the broker socket's registration. The descriptors are listed with raw system calls
// (no os.File, so the listing opens no poller of its own); an unreadable list is
// an error, and everything that is not the poller goes in close_range calls.
func closeInherited() error {
	dir, err := unix.Open("/proc/self/fd", unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		return err
	}
	var names []string
	buf := make([]byte, 16<<10)
	for {
		n, err := unix.Getdents(dir, buf)
		if err != nil {
			_ = unix.Close(dir)
			return err
		}
		if n == 0 {
			break
		}
		_, _, names = unix.ParseDirent(buf[:n], -1, names)
	}
	var keep []int
	link := make([]byte, 64)
	for _, name := range names {
		fd, err := strconv.Atoi(name)
		if err != nil || fd <= 2 || fd == dir {
			continue
		}
		n, linkErr := unix.Readlink("/proc/self/fd/"+name, link)
		flags, flagsErr := unix.FcntlInt(uintptr(fd), unix.F_GETFD, 0)
		if isRuntimePoller(string(link[:max(n, 0)]), linkErr, flags, flagsErr) {
			keep = append(keep, fd)
		}
	}
	_ = unix.Close(dir)
	slices.Sort(keep)
	next := 3
	for _, fd := range keep {
		if fd > next {
			if err := unix.CloseRange(uint(next), uint(fd-1), 0); err != nil {
				return err
			}
		}
		next = fd + 1
	}
	return unix.CloseRange(uint(next), ^uint(0), 0)
}

// isRuntimePoller is true only for the Go runtime's own poller descriptors: an
// epoll or an eventfd with close-on-exec set. The runtime opens both with
// EPOLL_CLOEXEC and EFD_CLOEXEC; a descriptor inherited across exec has the flag
// clear (or it would not have survived the exec), so an inherited epoll or
// eventfd closes like everything else. An unreadable link or flag set closes too.
func isRuntimePoller(link string, linkErr error, flags int, flagsErr error) bool {
	if linkErr != nil || flagsErr != nil || flags&unix.FD_CLOEXEC == 0 {
		return false
	}
	return link == "anon_inode:[eventpoll]" || link == "anon_inode:[eventfd]"
}
