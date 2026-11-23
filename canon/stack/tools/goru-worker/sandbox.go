package main

// Process containment for the native worker and its connector (security review
// finding 1). Both processes contain themselves before they read any input and
// refuse to continue when a step is unavailable: there is no unconfined fallback.
//
// - no_new_privs on every thread.
// - Landlock ABI 4 or newer (goru re-review finding 1): every filesystem right of
//   the running ABI is handled and no rule is added, so no path can be opened,
//   listed, written, truncated, created or executed, and TCP bind and connect are
//   handled. ABI 1 and 2 cannot restrict truncation and ABI 3 has no network
//   rights, so an older ABI refuses the worker (fail closed). ABI 6 also scopes
//   signals and abstract Unix sockets to the worker's own domain.
// - seccomp (all threads, native architecture only): no new sockets of any family,
//   no connect, bind or listen, no exec, no new processes (clone without
//   CLONE_THREAD, fork, vfork), no file metadata changes Landlock cannot mediate
//   (mode, owner, times, extended attributes, size), no signals or process access
//   to other processes, no namespaces or mounts, none of the kernel interfaces a
//   computation does not need, and ENOSYS for every system call newer than this
//   policy (number 450 onward) so a later kernel adds no surface.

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

	namespaceFlags = unix.CLONE_NEWNS | unix.CLONE_NEWUSER | unix.CLONE_NEWPID | unix.CLONE_NEWNET |
		unix.CLONE_NEWIPC | unix.CLONE_NEWUTS | unix.CLONE_NEWCGROUP | unix.CLONE_NEWTIME
)

// deniedSyscalls answer EPERM whatever their arguments.
var deniedSyscalls = []uintptr{
	unix.SYS_SOCKET, unix.SYS_SOCKETPAIR, unix.SYS_CONNECT, unix.SYS_BIND, unix.SYS_LISTEN,
	unix.SYS_EXECVE, unix.SYS_EXECVEAT,
	unix.SYS_TKILL, unix.SYS_RT_SIGQUEUEINFO, unix.SYS_RT_TGSIGQUEUEINFO,
	unix.SYS_PIDFD_OPEN, unix.SYS_PIDFD_SEND_SIGNAL, unix.SYS_PIDFD_GETFD,
	unix.SYS_PTRACE, unix.SYS_PROCESS_VM_READV, unix.SYS_PROCESS_VM_WRITEV, unix.SYS_PROCESS_MADVISE,
	unix.SYS_KCMP, unix.SYS_SETPRIORITY, unix.SYS_IOPRIO_SET, unix.SYS_SCHED_SETAFFINITY,
	unix.SYS_SCHED_SETSCHEDULER, unix.SYS_SCHED_SETPARAM, unix.SYS_MIGRATE_PAGES, unix.SYS_MOVE_PAGES,
	unix.SYS_UNSHARE, unix.SYS_SETNS, unix.SYS_MOUNT, unix.SYS_UMOUNT2, unix.SYS_PIVOT_ROOT,
	unix.SYS_OPEN_TREE, unix.SYS_MOVE_MOUNT, unix.SYS_FSOPEN, unix.SYS_FSCONFIG, unix.SYS_FSMOUNT,
	unix.SYS_FSPICK, unix.SYS_MOUNT_SETATTR, unix.SYS_CHROOT,
	unix.SYS_BPF, unix.SYS_IO_URING_SETUP, unix.SYS_IO_URING_ENTER, unix.SYS_IO_URING_REGISTER,
	unix.SYS_KEYCTL, unix.SYS_ADD_KEY, unix.SYS_REQUEST_KEY, unix.SYS_USERFAULTFD,
	unix.SYS_PERF_EVENT_OPEN, unix.SYS_NAME_TO_HANDLE_AT, unix.SYS_OPEN_BY_HANDLE_AT,
	unix.SYS_FANOTIFY_INIT, unix.SYS_INOTIFY_INIT1, unix.SYS_MEMFD_CREATE, unix.SYS_MEMFD_SECRET,
	unix.SYS_LANDLOCK_CREATE_RULESET, unix.SYS_LANDLOCK_ADD_RULE,
	// File metadata that Landlock does not mediate (goru re-review finding 1).
	unix.SYS_FCHMOD, unix.SYS_FCHMODAT, unix.SYS_FCHOWN, unix.SYS_FCHOWNAT, unix.SYS_UTIMENSAT,
	unix.SYS_SETXATTR, unix.SYS_LSETXATTR, unix.SYS_FSETXATTR,
	unix.SYS_REMOVEXATTR, unix.SYS_LREMOVEXATTR, unix.SYS_FREMOVEXATTR,
	unix.SYS_TRUNCATE, unix.SYS_FTRUNCATE, unix.SYS_FALLOCATE,
}

// firstUnreviewedSyscall: this and every later number answer ENOSYS. The Go
// runtime, wazero and esbuild use none of them; newer metadata calls such as
// fchmodat2, setxattrat, removexattrat and file_setattr are among them. The
// number is the same on amd64 and arm64 from 424 onward.
const firstUnreviewedSyscall = 450

// minLandlockABI covers every right the worker relies on: truncation (ABI 3)
// and TCP bind and connect (ABI 4).
const minLandlockABI = 4

// selfOnlySyscalls are allowed only when their first argument is the worker's own
// process ID (the Go runtime signals its own threads and itself).
var selfOnlySyscalls = []uintptr{unix.SYS_KILL, unix.SYS_TGKILL}

func stmt(code uint16, k uint32) unix.SockFilter { return unix.SockFilter{Code: code, K: k} }

func jump(code uint16, k uint32, jt, jf uint8) unix.SockFilter {
	return unix.SockFilter{Code: code, K: k, Jt: jt, Jf: jf}
}

func seccompFilter(pid int) []unix.SockFilter {
	deny := uint32(unix.SECCOMP_RET_ERRNO | uint32(unix.EPERM))
	allow := uint32(unix.SECCOMP_RET_ALLOW)
	prog := []unix.SockFilter{
		stmt(bpfLd|bpfW|bpfAbs, seccompDataArch),
		jump(bpfJmp|bpfJeq|bpfK, nativeAudit, 1, 0),
		stmt(bpfRet|bpfK, unix.SECCOMP_RET_KILL_PROCESS),
		stmt(bpfLd|bpfW|bpfAbs, seccompDataNr),
	}
	if runtime.GOARCH == "amd64" {
		// The x32 ABI shares the x86_64 audit architecture.
		prog = append(prog, jump(bpfJmp|bpfJge|bpfK, 0x40000000, 0, 1), stmt(bpfRet|bpfK, deny))
	}
	prog = append(prog, jump(bpfJmp|bpfJge|bpfK, firstUnreviewedSyscall, 0, 1),
		stmt(bpfRet|bpfK, uint32(unix.SECCOMP_RET_ERRNO|uint32(unix.ENOSYS))))
	for _, nr := range append(slices.Clone(deniedSyscalls), archDeniedSyscalls...) {
		prog = append(prog, jump(bpfJmp|bpfJeq|bpfK, uint32(nr), 0, 1), stmt(bpfRet|bpfK, deny))
	}
	// clone3 hides its flags behind a pointer: ENOSYS keeps Go's clone fallback.
	prog = append(prog, jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_CLONE3), 0, 1),
		stmt(bpfRet|bpfK, uint32(unix.SECCOMP_RET_ERRNO|uint32(unix.ENOSYS))))
	// clone: threads only (the Go runtime's CLONE_THREAD), never a namespace.
	prog = append(prog,
		jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_CLONE), 0, 4),
		stmt(bpfLd|bpfW|bpfAbs, seccompDataArg0),
		jump(bpfJmp|bpfJset|bpfK, namespaceFlags, 1, 0),
		jump(bpfJmp|bpfJset|bpfK, unix.CLONE_THREAD, 1, 0),
		stmt(bpfRet|bpfK, deny),
	)
	// Reload the number: the clone branch may have replaced it with an argument.
	prog = append(prog, stmt(bpfLd|bpfW|bpfAbs, seccompDataNr))
	for _, nr := range selfOnlySyscalls {
		prog = append(prog,
			jump(bpfJmp|bpfJeq|bpfK, uint32(nr), 0, 4),
			stmt(bpfLd|bpfW|bpfAbs, seccompDataArg0),
			jump(bpfJmp|bpfJeq|bpfK, uint32(pid), 0, 1),
			stmt(bpfRet|bpfK, allow),
			stmt(bpfRet|bpfK, deny),
		)
	}
	// prlimit64 only on the worker itself (pid 0 or its own).
	prog = append(prog,
		jump(bpfJmp|bpfJeq|bpfK, uint32(unix.SYS_PRLIMIT64), 0, 5),
		stmt(bpfLd|bpfW|bpfAbs, seccompDataArg0),
		jump(bpfJmp|bpfJeq|bpfK, 0, 2, 0),
		jump(bpfJmp|bpfJeq|bpfK, uint32(pid), 1, 0),
		stmt(bpfRet|bpfK, deny),
		stmt(bpfRet|bpfK, allow),
	)
	return append(prog, stmt(bpfRet|bpfK, allow))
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
	if _, _, e := syscall.AllThreadsSyscall(syscall.SYS_PRCTL, unix.PR_SET_NO_NEW_PRIVS, 1, 0); e != 0 {
		return fmt.Errorf("containment: no_new_privs: %w", e)
	}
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
	unix.Close(int(ruleset))
	if e != 0 {
		return fmt.Errorf("containment: Landlock restrict: %w", e)
	}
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

// closeInheritedFiles closes every inherited descriptor above stderr that is not
// in KEEP and not one of the Go runtime's own (sockets, pipes and anonymous
// inodes stay; files such as the executable the launcher ran this from close).
func closeInheritedFiles(keep ...int) {
	entries, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		return
	}
	for _, entry := range entries {
		fd, err := strconv.Atoi(entry.Name())
		if err != nil || fd <= 2 || slices.Contains(keep, fd) {
			continue
		}
		var info unix.Stat_t
		if unix.Fstat(fd, &info) == nil && info.Mode&unix.S_IFMT == unix.S_IFREG {
			unix.Close(fd)
		}
	}
}
