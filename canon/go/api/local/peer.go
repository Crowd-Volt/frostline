// Package local is the box service's unix-socket listener: kernel peer credentials, the caller policy written as data
// (/etc/frostline/callers.json) and the admission table of design §3. It decides who may connect, before the first byte of
// a call is read. What a connected principal may do is service/authz's.
package local

import (
	"bytes"
	"errors"
	"fmt"
	"net"
	"os"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"unsafe"

	"frostline/api/wire"
)

const (
	soPeerGroups = 59 // SO_PEERGROUPS, asm-generic/socket.h
	soPeerPidfd  = 77 // SO_PEERPIDFD, Linux 6.5
	maxGroups    = 65536
)

// Peer is what the kernel says about the process at the other end of a connection.
type Peer struct {
	Cgroup       string // /proc/PID/cgroup as read (every hierarchy's line); read before the pidfd poll, so with Alive it names this process
	Groups       []uint32
	PID          int32
	UID          uint32
	GID          uint32
	NoNewPrivs   bool
	SameMountNS  bool
	DeviceCgroup bool
	Alive        bool
}

// DeviceUnitPrefix names the cgroup of every device launch unit (frostline_cgroup.UNIT_PREFIX).
const DeviceUnitPrefix = "ios-linux-app-"

// ReadPeer reads the peer's credentials from the kernel, in the order that defeats pid reuse: SO_PEERCRED (pid, uid, gid at
// connect), SO_PEERGROUPS, SO_PEERPIDFD; then /proc/PID (every thread's NoNewPrivs, the mount namespace, the cgroup); then
// the pidfd is polled. A peer that exited before the poll (so PID could have named another process during the /proc reads)
// is reported not alive. Errors mean the kernel could not answer; the caller refuses the connection.
func ReadPeer(c *net.UnixConn) (Peer, error) {
	raw, err := c.SyscallConn()
	if err != nil {
		return Peer{}, err
	}
	var p Peer
	var inner error
	err = raw.Control(func(fd uintptr) {
		cred, e := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
		if e != nil {
			inner = fmt.Errorf("SO_PEERCRED: %w", e)
			return
		}
		p.PID, p.UID, p.GID = cred.Pid, cred.Uid, cred.Gid
		if p.Groups, e = peerGroups(int(fd)); e != nil {
			inner = fmt.Errorf("SO_PEERGROUPS: %w", e)
			return
		}
		pidfd, e := peerPidfd(int(fd))
		if e != nil {
			inner = fmt.Errorf("SO_PEERPIDFD: %w", e)
			return
		}
		defer func() { _ = syscall.Close(pidfd) }()
		if p.PID <= 0 {
			inner = errors.New("peer has no pid")
			return
		}
		if e := inspect(&p, pidfd); e != nil {
			inner = e
			return
		}
	})
	if err != nil {
		return Peer{}, err
	}
	return p, inner
}

// PeerUID is the connection's kernel uid (SO_PEERCRED): one getsockopt, for accounting before any other admission work.
func PeerUID(c *net.UnixConn) (uint32, error) {
	raw, err := c.SyscallConn()
	if err != nil {
		return 0, fmt.Errorf("peer uid: %w", err)
	}
	var uid uint32
	var inner error
	if err := raw.Control(func(fd uintptr) {
		cred, e := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
		if e != nil {
			inner = e
			return
		}
		uid = cred.Uid
	}); err != nil {
		return 0, fmt.Errorf("peer uid: %w", err)
	}
	if inner != nil {
		return 0, fmt.Errorf("peer uid: %w", inner)
	}
	return uid, nil
}

// inspect reads the process p.PID names through /proc, then polls pidfd (the same process, for certain): every thread's
// NoNewPrivs, the mount namespace and the cgroup, and whether it was still alive after those reads.
func inspect(p *Peer, pidfd int) error {
	proc := "/proc/" + strconv.Itoa(int(p.PID))
	var err error
	if p.NoNewPrivs, err = anyThreadNoNewPrivs(proc); err != nil {
		return err // the process is gone or /proc is unreadable: refuse
	}
	// The mount-table fallback is only for this process's own uid (the legacy CLI the core runs is not dumpable); any
	// other uid it cannot read is simply "not the same", with no table reads (REVIEW-1663-r2 note).
	if p.SameMountNS, err = sameMountNS(proc, p.UID == uint32(os.Getuid())); err != nil { //nolint:gosec // a uid
		return err
	}
	if p.Cgroup, err = readCgroup(proc); err != nil {
		return err
	}
	p.DeviceCgroup = DeviceCgroupPath(p.Cgroup)
	p.Alive = !exited(pidfd)
	return nil
}

// InspectSender checks the process that wrote a call (its kernel-attached credentials and pidfd) the way ReadPeer checks
// the connector, with the sender's group vector read from its status now. The service runs it when the call arrives and
// again right before the call runs, so a connection handed to another process, a process that sandboxed itself, exec'd
// into something else or exited, is refused.
func InspectSender(s *wire.Sender) (Peer, error) {
	if s == nil || s.Pidfd == nil || s.PID <= 0 {
		return Peer{}, errors.New("call without a sender")
	}
	p := Peer{PID: s.PID, UID: s.UID, GID: s.GID}
	groups, ids, err := statusIdentity("/proc/" + strconv.Itoa(int(s.PID)) + "/status")
	if err != nil {
		return Peer{}, err
	}
	// The kernel's credentials were attached when the call was written; the process's credentials now must still be
	// those (a setuid exec or a setresuid since then is refused).
	if ids[0] != s.UID || ids[1] != s.UID || ids[2] != s.GID || ids[3] != s.GID {
		return Peer{}, errors.New("the sender's credentials changed since it wrote the call")
	}
	p.Groups = groups
	if err := inspect(&p, int(s.Pidfd.Fd())); err != nil {
		return Peer{}, err
	}
	return p, nil
}

// statusIdentity reads the process's supplementary groups and its real and effective uid and gid, now.
func statusIdentity(path string) (groups []uint32, ids [4]uint32, err error) {
	b, err := os.ReadFile(path) //nolint:gosec // /proc/PID/status of the sender
	if err != nil {
		return nil, ids, fmt.Errorf("sender status: %w", err)
	}
	seen := 0
	for _, line := range bytes.Split(b, []byte("\n")) {
		switch {
		case bytes.HasPrefix(line, []byte("Groups:")):
			for _, f := range bytes.Fields(line[len("Groups:"):]) {
				g, err := strconv.ParseUint(string(f), 10, 32)
				if err != nil {
					return nil, ids, errors.New("sender status: bad group")
				}
				groups = append(groups, uint32(g))
			}
			seen |= 1
		case bytes.HasPrefix(line, []byte("Uid:")), bytes.HasPrefix(line, []byte("Gid:")):
			f := bytes.Fields(line)
			if len(f) < 3 {
				return nil, ids, errors.New("sender status: bad ids")
			}
			realID, err1 := strconv.ParseUint(string(f[1]), 10, 32)
			effID, err2 := strconv.ParseUint(string(f[2]), 10, 32)
			if err1 != nil || err2 != nil {
				return nil, ids, errors.New("sender status: bad ids")
			}
			if bytes.HasPrefix(line, []byte("Uid:")) {
				ids[0], ids[1] = uint32(realID), uint32(effID)
				seen |= 2
			} else {
				ids[2], ids[3] = uint32(realID), uint32(effID)
				seen |= 4
			}
		}
	}
	if seen != 7 {
		return nil, ids, errors.New("sender status is incomplete")
	}
	return groups, ids, nil
}

func peerGroups(fd int) ([]uint32, error) {
	n := 64
	for n <= maxGroups {
		buf := make([]uint32, n)
		size := uint32(n * 4) //nolint:gosec // n ≤ maxGroups
		// getsockopt with a buffer the kernel fills up to size
		_, _, e := syscall.Syscall6(syscall.SYS_GETSOCKOPT, uintptr(fd), syscall.SOL_SOCKET, soPeerGroups,
			uintptr(unsafe.Pointer(&buf[0])), uintptr(unsafe.Pointer(&size)), 0) //nolint:gosec // see above
		if e == syscall.ERANGE {
			n = int(size/4) + 1
			continue
		}
		if e != 0 {
			return nil, e
		}
		return buf[:size/4], nil
	}
	return nil, syscall.ERANGE
}

func peerPidfd(fd int) (int, error) {
	var pidfd int32 = -1
	size := uint32(4)
	_, _, e := syscall.Syscall6(syscall.SYS_GETSOCKOPT, uintptr(fd), syscall.SOL_SOCKET, soPeerPidfd,
		uintptr(unsafe.Pointer(&pidfd)), uintptr(unsafe.Pointer(&size)), 0) //nolint:gosec // getsockopt into an int
	if e != 0 {
		return -1, e
	}
	if pidfd < 0 {
		return -1, syscall.EBADF
	}
	return int(pidfd), nil
}

// exited polls a pidfd: it is readable once the process has exited. EINTR (the Go runtime's own preemption signals) is
// retried; any other error counts as exited.
func exited(pidfd int) bool {
	for {
		fds := []pollFd{{fd: int32(pidfd), events: pollIn}} //nolint:gosec // a descriptor number
		timeout := syscall.Timespec{}
		n, _, e := syscall.Syscall6(syscall.SYS_PPOLL, uintptr(unsafe.Pointer(&fds[0])), 1, //nolint:gosec // ppoll on one pidfd
			uintptr(unsafe.Pointer(&timeout)), 0, 0, 0) //nolint:gosec // a zero timeout
		switch {
		case e == syscall.EINTR:
			continue
		case e != 0:
			return true
		}
		return n > 0 && fds[0].revents != 0
	}
}

const pollIn = 0x1

type pollFd struct {
	fd      int32
	events  int16
	revents int16
}

const (
	maxThreads      = 8192
	maxThreadPasses = 8
)

// anyThreadNoNewPrivs reports whether any thread of the process has NoNewPrivs set. A sandboxed thread of an otherwise
// native process counts: the flag is per thread, and /proc/PID/status shows only the thread-group leader's.
func anyThreadNoNewPrivs(proc string) (bool, error) {
	// Each thread is read once, and the list is read again until it names no thread that has not been read, so a thread
	// created during the check is checked too. A peer that is busy (a Go program starts threads under load) settles after
	// a pass or two, since only the new threads are read; one that has a new thread at every pass is refused.
	read := map[string]bool{}
	for range maxThreadPasses {
		tasks, err := taskIDs(proc)
		if err != nil {
			return false, err
		}
		unread := false
		for _, task := range tasks {
			if read[task] {
				continue
			}
			read[task], unread = true, true
			nnp, serr := noNewPrivs(proc + "/task/" + task + "/status")
			if errors.Is(serr, os.ErrNotExist) {
				continue // a thread that exited meanwhile
			}
			if serr != nil || nnp {
				return true, serr
			}
		}
		if !unread {
			return false, nil
		}
	}
	return true, errors.New("peer threads keep changing during the check")
}

func taskIDs(proc string) ([]string, error) {
	tasks, err := os.ReadDir(proc + "/task")
	if err != nil {
		return nil, fmt.Errorf("peer threads: %w", err)
	}
	if len(tasks) == 0 || len(tasks) > maxThreads {
		return nil, fmt.Errorf("peer has %d threads", len(tasks))
	}
	ids := make([]string, len(tasks))
	for i, t := range tasks {
		ids[i] = t.Name()
	}
	slices.Sort(ids)
	return ids, nil
}

func sameMountNS(proc string, ownUID bool) (bool, error) {
	mine, err := os.Readlink("/proc/self/ns/mnt")
	if err != nil {
		return false, fmt.Errorf("own mount namespace: %w", err)
	}
	theirs, err := os.Readlink(proc + "/ns/mnt")
	if err != nil {
		// The link is unreadable without ptrace access: another uid's, or a same-uid process that is not dumpable. The
		// legacy CLI the core runs for a call is deliberately not dumpable (frostline_core.main), and it asks the core
		// for ownership: its link is hidden, so the mount tables decide. Anyone else it cannot read is "not the same".
		if errors.Is(err, os.ErrPermission) {
			return ownUID && sameMountTable(proc), nil
		}
		return false, fmt.Errorf("peer mount namespace: %w", err)
	}
	return mine == theirs, nil
}

// sameMountTable reports whether a process the core cannot ptrace-read has this process's mount table, mount ids
// included. /proc/PID/mountinfo of a non-dumpable process stays readable, and kernel mount ids differ in every cloned
// namespace (an nsguard tree, an unshare) even when the mounts look alike, so equal text means the same namespace. A
// mount that appears between the two reads makes the texts differ: that is refused, not guessed at, after three tries.
func sameMountTable(proc string) bool {
	for range 3 {
		mine, err := os.ReadFile("/proc/self/mountinfo")
		if err != nil {
			return false
		}
		theirs, err := os.ReadFile(proc + "/mountinfo") //nolint:gosec // /proc/PID of the peer
		if err != nil {
			return false
		}
		if len(mine) > 0 && bytes.Equal(mine, theirs) {
			return true
		}
	}
	return false
}

func readCgroup(proc string) (string, error) {
	b, err := os.ReadFile(proc + "/cgroup") //nolint:gosec // /proc/PID of the peer
	if err != nil {
		return "", fmt.Errorf("peer cgroup: %w", err)
	}
	return string(b), nil
}

// DeviceCgroupPath reports whether a /proc/PID/cgroup text places the process under a device launch unit: any path
// component of any hierarchy that starts with DeviceUnitPrefix.
func DeviceCgroupPath(text string) bool {
	for _, line := range strings.Split(text, "\n") {
		_, path, ok := strings.Cut(line, "::")
		if !ok {
			parts := strings.SplitN(line, ":", 3)
			if len(parts) != 3 {
				continue
			}
			path = parts[2]
		}
		for _, part := range strings.Split(path, "/") {
			if strings.HasPrefix(part, DeviceUnitPrefix) {
				return true
			}
		}
	}
	return false
}

func noNewPrivs(statusPath string) (bool, error) {
	b, err := os.ReadFile(statusPath) //nolint:gosec // /proc/PID/task/TID/status of the peer
	if err != nil {
		return false, fmt.Errorf("peer status: %w", err)
	}
	for _, line := range bytes.Split(b, []byte("\n")) {
		f := bytes.Fields(line)
		if len(f) == 2 && string(f[0]) == "NoNewPrivs:" {
			switch string(f[1]) {
			case "0":
				return false, nil
			case "1":
				return true, nil
			}
		}
	}
	return false, errors.New("peer status has no NoNewPrivs line")
}
