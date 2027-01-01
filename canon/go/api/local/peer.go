// Package local is the core's unix-socket listener: kernel peer credentials and the admission table (admission.go). It decides
// who may connect, before the first byte of a call is read. What a connected principal may do is service/authz's.
package local

import (
	"bytes"
	"errors"
	"fmt"
	"net"
	"os"
	"slices"
	"strconv"
	"syscall"
	"unsafe"

	"golang.org/x/sys/unix"

	"frostline/api/wire"
	"frostline/internal/devicecg"
	"frostline/internal/procfacts"
)

const (
	soPeerPidfd = 77 // SO_PEERPIDFD, Linux 6.5
)

// procRoot is where the peer's /proc entries are read (a test points it at an empty folder: a peer hidepid hides).
var procRoot = "/proc"

// Peer is what the kernel says about the process at the other end of a connection.
type Peer struct {
	Cgroup       string // /proc/PID/cgroup as read (every hierarchy's line); read before the pidfd poll, so with Alive it names this process
	PID          int32
	UID          uint32
	GID          uint32
	NoNewPrivs   bool
	DeviceCgroup bool
	Alive        bool
}

// Hidden asks the namespace service for what /proc does not show: hidepid=invisible hides a non-dumpable process (a core step, a
// supervisor) even from its own account (#2134 B'). It answers only for the asker's own process, named by pid and pidfs inode,
// and only when all four of each of its ids are the asker's (frostline_nsd op_facts).
type Hidden func(pid int32, ino uint64) (procfacts.Facts, error)

// ReadPeer reads the peer's credentials from the kernel, in the order that defeats pid reuse: SO_PEERCRED (pid, uid, gid at
// connect), SO_PEERGROUPS, SO_PEERPIDFD; then /proc/PID (every thread's NoNewPrivs, the cgroup); then
// the pidfd is polled. A peer that exited before the poll (so PID could have named another process during the /proc reads)
// is reported not alive. Errors mean the kernel could not answer; the caller refuses the connection.
func ReadPeer(c *net.UnixConn) (Peer, error) { return readPeer(c, nil) }

// readPeer is ReadPeer that asks hidden for a peer /proc hides (nil: refused, as an unreadable /proc).
func readPeer(c *net.UnixConn, hidden Hidden) (Peer, error) {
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
		if e := inspect(&p, pidfd, hidden); e != nil {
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
// NoNewPrivs and the cgroup, and whether it was still alive after those reads. A process /proc hides is read by hidden.
func inspect(p *Peer, pidfd int, hidden Hidden) error {
	proc := procRoot + "/" + strconv.Itoa(int(p.PID))
	nnp, err := anyThreadNoNewPrivs(proc)
	cgroup := ""
	if err == nil {
		cgroup, err = readCgroup(proc)
	}
	if err != nil {
		f, ferr := hiddenFacts(p, pidfd, hidden)
		if ferr != nil {
			return errors.Join(err, ferr) // the process is gone or cannot be read: refuse
		}
		p.takeHidden(&f, pidfd)
		return nil
	}
	p.take(nnp, cgroup, pidfd)
	return nil
}

// take puts what was read of the peer into p, and only then asks pidfd whether the peer lived through the reads.
func (p *Peer) take(nnp bool, cgroup string, pidfd int) {
	p.NoNewPrivs, p.Cgroup = nnp, cgroup
	p.DeviceCgroup = devicecg.ActsForDevice(p.Cgroup)
	p.Alive = !exited(pidfd)
}

func (p *Peer) takeHidden(f *procfacts.Facts, pidfd int) {
	p.take(f.NoNewPrivs, "0::"+f.Cgroup+"\n", pidfd)
}

// hiddenFacts asks hidden about a peer /proc did not show: only while the peer lives, named by its pidfd's inode, and only when
// every id the service read is the kernel's credential for the peer.
func hiddenFacts(p *Peer, pidfd int, hidden Hidden) (procfacts.Facts, error) {
	if hidden == nil || exited(pidfd) {
		return procfacts.Facts{}, errors.New("the peer is not visible")
	}
	var st syscall.Stat_t
	if err := syscall.Fstat(pidfd, &st); err != nil {
		return procfacts.Facts{}, fmt.Errorf("peer pidfd: %w", err)
	}
	f, err := hidden(p.PID, st.Ino)
	if err != nil {
		return procfacts.Facts{}, fmt.Errorf("namespace service facts: %w", err)
	}
	if f.UIDs != [4]uint32{p.UID, p.UID, p.UID, p.UID} || f.GIDs != [4]uint32{p.GID, p.GID, p.GID, p.GID} {
		return procfacts.Facts{}, errors.New("the hidden peer's ids are not its credentials")
	}
	return f, nil
}

// InspectSender checks the process that wrote a call (its kernel-attached credentials and pidfd) the way ReadPeer checks
// the connector, with the sender's group vector read from its status now. The service runs it when the call arrives and
// again right before the call runs, so a connection handed to another process, a process that sandboxed itself, exec'd
// into something else or exited, is refused. A sender /proc hides is read by hidden (nil: refused).
func InspectSender(s *wire.Sender, hidden Hidden) (Peer, error) {
	if s == nil || s.Pidfd == nil || s.PID <= 0 {
		return Peer{}, errors.New("call without a sender")
	}
	p := Peer{PID: s.PID, UID: s.UID, GID: s.GID}
	ids, err := statusIdentity(procRoot+"/"+strconv.Itoa(int(s.PID))+"/status", "sender")
	if err != nil { // hidden: one answer, read now, says its ids (all the credentials, or refused) and what inspect reads
		f, ferr := hiddenFacts(&p, int(s.Pidfd.Fd()), hidden)
		if ferr != nil {
			return Peer{}, errors.Join(err, ferr)
		}
		p.takeHidden(&f, int(s.Pidfd.Fd()))
		return p, nil
	}
	// The kernel's credentials were attached when the call was written; the process's credentials now must still be
	// those (a setuid exec or a setresuid since then is refused).
	if ids[0] != s.UID || ids[1] != s.UID || ids[2] != s.GID || ids[3] != s.GID {
		return Peer{}, errors.New("the sender's credentials changed since it wrote the call")
	}
	if err := inspect(&p, int(s.Pidfd.Fd()), hidden); err != nil {
		return Peer{}, err
	}
	return p, nil
}

// statusIdentity reads the process's real and effective uid and gid, now.
func statusIdentity(path, what string) (ids [4]uint32, err error) {
	b, err := os.ReadFile(path) //nolint:gosec // /proc/PID/status of the sender or the front's TCP holder
	if err != nil {
		return ids, fmt.Errorf("%s status: %w", what, err)
	}
	seen := 0
	for _, line := range bytes.Split(b, []byte("\n")) {
		switch {
		case bytes.HasPrefix(line, []byte("Uid:")), bytes.HasPrefix(line, []byte("Gid:")):
			f := bytes.Fields(line)
			if len(f) < 3 {
				return ids, fmt.Errorf("%s status: bad ids", what)
			}
			realID, err1 := strconv.ParseUint(string(f[1]), 10, 32)
			effID, err2 := strconv.ParseUint(string(f[2]), 10, 32)
			if err1 != nil || err2 != nil {
				return ids, fmt.Errorf("%s status: bad ids", what)
			}
			if bytes.HasPrefix(line, []byte("Uid:")) {
				ids[0], ids[1] = uint32(realID), uint32(effID)
				seen |= 1
			} else {
				ids[2], ids[3] = uint32(realID), uint32(effID)
				seen |= 2
			}
		}
	}
	if seen != 3 {
		return ids, fmt.Errorf("%s status is incomplete", what)
	}
	return ids, nil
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

func readCgroup(proc string) (string, error) {
	b, err := os.ReadFile(proc + "/cgroup") //nolint:gosec // /proc/PID of the peer
	if err != nil {
		return "", fmt.Errorf("peer cgroup: %w", err)
	}
	return string(b), nil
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

// InspectProcess reads a process that no unix socket's credentials name, the way ReadPeer reads a connector: the holder of a
// loopback TCP socket the front's agent-device listener accepted (cli/agentdevice). It opens a pidfd first, so every read
// below names this process; then holds says whether the process still holds what the caller found it by (its socket); then
// its real and effective ids, every thread's NoNewPrivs and the cgroup are read, and the pidfd is polled. The caller passes
// the result to Admission.Admit, the same table as the core socket's. Errors mean the kernel could not answer: refuse.
func InspectProcess(pid int32, holds func() bool) (Peer, error) {
	if pid <= 0 {
		return Peer{}, errors.New("peer has no pid")
	}
	pidfd, err := unix.PidfdOpen(int(pid), 0)
	if err != nil {
		return Peer{}, fmt.Errorf("pidfd_open: %w", err)
	}
	defer func() { _ = unix.Close(pidfd) }()
	if !holds() {
		return Peer{}, errors.New("the process no longer holds the connection")
	}
	ids, err := statusIdentity(procRoot+"/"+strconv.Itoa(int(pid))+"/status", "process") // hidden by hidepid: refused here
	if err != nil {
		return Peer{}, err
	}
	if ids[0] != ids[1] || ids[2] != ids[3] {
		return Peer{}, errors.New("the peer's real and effective ids differ")
	}
	p := Peer{PID: pid, UID: ids[0], GID: ids[2]}
	if err := inspect(&p, pidfd, nil); err != nil { // the front has no facts link: a process /proc hides is refused
		return Peer{}, err
	}
	return p, nil
}
