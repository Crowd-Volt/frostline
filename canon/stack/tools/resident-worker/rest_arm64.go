package main

import (
	"syscall"
	"unsafe"
)

// The wait of rest.go. Everything here runs before the runtime: on the stack that the kernel made, with no g, no heap and one thread.
// So: no function that may grow its stack, no allocation, no write of a pointer, nothing that could panic.

type restPoll struct {
	fd              int32
	events, revents int16
}

const (
	sysPpoll, sysSignalfd4  = 73, 74
	pollReadable            = 1
	prSetName, prDumpable   = 15, 4
	restMaskAt, restItemsAt = 4, 20 // in the text: after "@r" and the signal; after the mask
)

var (
	restComm  = [16]byte{'f', 'r', 'o', 's', 't', 'l', 'i', 'n', 'e', '-', 'r', 'e', 's', 'i', 'd'}
	restStart = restBeforeGo // for rest_arm64.s: a function's address as the compiler calls it
	_         = restStart    // the linter does not read assembly
)

//go:nosplit
//go:norace
func restHex(p unsafe.Pointer, n uintptr) uintptr {
	v := uintptr(0)
	for i := uintptr(0); i < n; i++ {
		c := uintptr(*(*byte)(unsafe.Add(p, i)))
		if c >= 'a' {
			c -= 'a' - 10
		} else {
			c -= '0'
		}
		v = v<<4 | c&15
	}
	return v
}

//go:nosplit
//go:norace
func restDigit(v uintptr) byte {
	if v &= 15; v >= 10 {
		return byte('a' - 10 + v)
	}
	return byte('0' + v)
}

// restSum says in one number which file is at PATH (NUL-terminated) and when it last changed; 0 for none.
//
//go:nosplit
//go:norace
func restSum(path unsafe.Pointer) uintptr {
	var st [16]uintptr // struct stat of arm64: 128 bytes
	cwd := -100        // AT_FDCWD
	if _, _, e := syscall.RawSyscall6(syscall.SYS_FSTATAT, uintptr(cwd), uintptr(path), uintptr(unsafe.Pointer(&st)), 0, 0, 0); e != 0 {
		return 0
	}
	h := uintptr(1469598103934665603)
	for i := uintptr(0); i < 15; i++ {
		if 0x7843>>i&1 != 0 { // device, inode, size, mtime, ctime
			h = (h ^ st[i]) * 1099511628211
		}
	}
	return h | 1
}

// restSignal takes the signal that a signalfd tells of, 0 for none.
//
//go:nosplit
//go:norace
func restSignal(fd uintptr) uintptr {
	var info [32]uint32 // struct signalfd_siginfo: 128 bytes, the signal first
	if got, _, e := syscall.RawSyscall6(syscall.SYS_READ, fd, uintptr(unsafe.Pointer(&info)), 128, 0, 0, 0); e != 0 || got != 128 {
		return 0
	}
	return uintptr(info[0]) //nolint:gosec // G602: info is a [32]uint32
}

// restBeforeGo waits as TEXT says (rest.go) and says in it what came.
//
//go:nosplit
//go:norace
func restBeforeGo(text unsafe.Pointer) {
	// what main.go's init does for a process that Go runs in: an exec makes it dumpable, and then /proc/PID/root of it is open
	if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, prDumpable, 0, 0, 0, 0, 0); e != 0 {
		return // Go's init tries again, and ends the process
	}
	_, _, _ = syscall.RawSyscall6(syscall.SYS_PRCTL, prSetName, uintptr(unsafe.Pointer(&restComm)), 0, 0, 0, 0)
	var fds [restMost + 1]restPoll
	n, own := uintptr(0), uintptr(0) // own: a bit for each of fds that this wait closes
	signals, before := false, uintptr(0)
	if mask := restHex(unsafe.Add(text, restMaskAt), 16); mask != 0 {
		_, _, _ = syscall.RawSyscall6(syscall.SYS_RT_SIGPROCMASK, 0 /* SIG_BLOCK */, uintptr(unsafe.Pointer(&mask)), uintptr(unsafe.Pointer(&before)), 8, 0, 0)
		fd, _, e := syscall.RawSyscall6(sysSignalfd4, ^uintptr(0), uintptr(unsafe.Pointer(&mask)), 8, syscall.O_CLOEXEC|syscall.O_NONBLOCK, 0, 0)
		if e != 0 {
			return
		}
		fds[0].fd, fds[0].events = int32(fd), pollReadable
		n, own, signals = 1, 1, true
	}
	ready, limit, every := false, uintptr(0), uintptr(0)
	var sum uintptr
	var path unsafe.Pointer
items:
	for p := unsafe.Add(text, restItemsAt); *(*byte)(p) != 0; p = unsafe.Add(p, 9) {
		v := restHex(unsafe.Add(p, 1), 8)
		switch *(*byte)(p) {
		case 's':
			every, sum, path = v, restHex(unsafe.Add(p, 9), 16), unsafe.Add(p, 25)
			break items
		case 't':
			limit = v
			ready = ready || v == 0
			continue
		case 'l':
			for {
				if _, _, e := syscall.RawSyscall6(syscall.SYS_FLOCK, v, syscall.LOCK_EX, 0, 0, 0, 0); e != syscall.EINTR {
					break
				}
			}
			ready = true
			continue
		case 'p':
			fd, _, e := syscall.RawSyscall6(sysPidfdOpen, v, 0, 0, 0, 0, 0)
			if e != 0 {
				ready = true // it is gone: Go finds that too
				continue
			}
			v, own = fd, own|1<<n
		case 'x':
			own |= 1 << n
		case 'f':
		default:
			ready = true
		}
		if n >= uintptr(len(fds)) {
			ready = true
			break
		}
		fds[n].fd, fds[n].events = int32(v), pollReadable //nolint:gosec // G602: n was looked at just above
		n++
	}
	var now, left [2]uintptr
	_, _, _ = syscall.RawSyscall6(syscall.SYS_CLOCK_GETTIME, 1 /* MONOTONIC */, uintptr(unsafe.Pointer(&now)), 0, 0, 0, 0)
	end := now[0] + limit
	for !ready {
		wait := every
		if limit != 0 {
			_, _, _ = syscall.RawSyscall6(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&now)), 0, 0, 0, 0)
			if now[0] >= end {
				break
			}
			if wait == 0 || end-now[0] < wait {
				wait = end - now[0]
			}
		}
		left[0], left[1] = wait, 0
		until := uintptr(unsafe.Pointer(&left))
		if wait == 0 {
			until = 0
		}
		r, _, e := syscall.RawSyscall6(sysPpoll, uintptr(unsafe.Pointer(&fds)), n, until, 0, 8, 0)
		switch {
		case e == syscall.EINTR:
		case r != 0: // something is there, or a wait that fails: that one is Go's to wait
			ready = true
		case every != 0:
			ready = restSum(path) != sum
		}
	}
	if signals && fds[0].revents != 0 {
		sig := restSignal(uintptr(fds[0].fd))
		*(*byte)(unsafe.Add(text, 2)) = restDigit(sig >> 4)
		*(*byte)(unsafe.Add(text, 3)) = restDigit(sig)
	}
	for i := uintptr(0); i < uintptr(len(fds)); i++ {
		if own>>i&1 != 0 {
			_, _, _ = syscall.RawSyscall6(syscall.SYS_CLOSE, uintptr(fds[i].fd), 0, 0, 0, 0, 0)
		}
	}
	if signals { // as the process was started: Go gives its first mask to every program it starts
		_, _, _ = syscall.RawSyscall6(syscall.SYS_RT_SIGPROCMASK, 2 /* SIG_SETMASK */, uintptr(unsafe.Pointer(&before)), 0, 8, 0, 0)
	}
	*(*byte)(unsafe.Add(text, 1)) = 'w'
}
