//go:build linux

package agentdevice

import (
	"bytes"
	"errors"
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
	"syscall"

	"frostline/api/local"
	"frostline/cli/rn"
)

// kernelAdmission admits a loopback TCP peer the way the core admits a unix-socket caller (api/local.Admission), with the
// peer found by the kernel rather than by SO_PEERCRED, which TCP lacks:
//
//  1. sock_diag names the socket at the other end by its exact 4-tuple: its uid, inode and the cgroup it was made in.
//     No answer, another uid or no cgroup id is refused.
//  2. Every process of this account holding that socket that /proc shows (socketHolders) is read through a pidfd, and
//     each must pass Admission.Admit: same uid, no NoNewPrivs, alive, not inside a device unit. No holder is refused.
//  3. The socket's cgroup must be the cgroup of one of those holders: a socket made inside a device and handed out is
//     refused.
//  4. A holder whose command line carries the secret ends the launch (ErrSecretLeaked).
type kernelAdmission struct {
	peerSocket func(net.Conn) (rn.PeerSock, bool)
	holders    func(uid, inode uint32) ([]int32, error)
	inspect    func(pid int32, holds func() bool) (local.Peer, error)
	holds      func(pid int32, inode uint32) bool
	cgroupID   func(cgroupText string) (uint64, bool)
	cmdline    func(pid int32) ([]byte, error)
	admission  *local.Admission
	uid        uint32
}

// KernelAdmission is the admission a launch uses on Linux: the processes of this account outside every device.
func KernelAdmission() Admitter {
	uid := uint32(os.Getuid()) // #nosec G115 -- a uid
	k := &kernelAdmission{peerSocket: func(c net.Conn) (rn.PeerSock, bool) { return rn.PeerSocket(c, 0) }, holders: socketHolders,
		inspect: local.InspectProcess, holds: holdsSocket, cgroupID: unifiedCgroupID, cmdline: readCmdline,
		admission: local.NewAdmission(uid, strconv.FormatUint(uint64(uid), 10)), uid: uid}
	return k.admit
}

func (k *kernelAdmission) admit(conn net.Conn, secret string) error {
	sock, ok := k.peerSocket(conn)
	switch {
	case !ok:
		return errors.New("refused a connection: the kernel did not name its peer")
	case sock.UID != k.uid:
		return fmt.Errorf("refused a connection from uid %d", sock.UID)
	case sock.CgroupID == nil:
		return errors.New("refused a connection: the kernel did not say which cgroup its socket was made in")
	}
	pids, err := k.holders(k.uid, sock.Inode)
	if err != nil || len(pids) == 0 {
		return errors.New("refused a connection: no process of this account holds its socket")
	}
	madeByHolder := false
	for _, pid := range pids {
		peer, err := k.inspect(pid, func() bool { return k.holds(pid, sock.Inode) })
		if err != nil {
			return fmt.Errorf("refused a connection: pid %d could not be read: %w", pid, err)
		}
		if _, err := k.admission.Admit(peer); err != nil {
			return fmt.Errorf("refused a connection: %w", err)
		}
		if id, ok := k.cgroupID(peer.Cgroup); ok && id == *sock.CgroupID {
			madeByHolder = true
		}
		if secret != "" {
			if line, err := k.cmdline(pid); err == nil && bytes.Contains(line, []byte(secret)) {
				return ErrSecretLeaked
			}
		}
	}
	if !madeByHolder {
		return errors.New("refused a connection: its socket was made in another cgroup than any process holding it")
	}
	return nil
}

// socketHolders lists the processes of uid that hold socket:[inode] open. Processes of other accounts are not read.
//
// It sees only the holders whose /proc/PID/fd the account can read. A non-dumpable process of the account (an ssh client,
// the core and its launcher, a device's launcher and residents, which also have NoNewPrivs) has an fd folder the account
// cannot read, and under hidepid=invisible it is not listed at all, so such a holder is not judged (#2604). Refusing it
// instead would refuse every caller: the core's own processes are always there, and a running device's are non-dumpable
// with NoNewPrivs (MEASURED on a lab). No unprivileged route tells whether a non-dumpable process holds a socket: its fd
// folder, fdinfo, kcmp and pidfd_getfd all need ptrace access, which it denies. That is accepted, because the boundary is
// the account, the socket's cgroup and the secret: any admitted process of the account could relay bytes for anything
// without handing out its socket, and a socket a device makes is refused by step 3, since no holder that passes Admit is
// in a device's cgroup.
func socketHolders(uid, inode uint32) ([]int32, error) {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return nil, err
	}
	var pids []int32
	for _, entry := range entries {
		pid, err := strconv.ParseInt(entry.Name(), 10, 32)
		if err != nil || pid <= 0 {
			continue
		}
		info, err := entry.Info()
		if err != nil {
			continue
		}
		if st, ok := info.Sys().(*syscall.Stat_t); !ok || st.Uid != uid {
			continue
		}
		if holdsSocket(int32(pid), inode) {
			pids = append(pids, int32(pid))
		}
	}
	return pids, nil
}

// holdsSocket reports whether pid has socket:[inode] among its open files.
func holdsSocket(pid int32, inode uint32) bool {
	dir := "/proc/" + strconv.Itoa(int(pid)) + "/fd"
	fds, err := os.ReadDir(dir)
	if err != nil {
		return false
	}
	want := "socket:[" + strconv.FormatUint(uint64(inode), 10) + "]"
	for _, fd := range fds {
		if target, err := os.Readlink(dir + "/" + fd.Name()); err == nil && target == want {
			return true
		}
	}
	return false
}

// unifiedCgroupID is the id of the cgroup v2 folder a /proc/PID/cgroup text names on its 0:: line.
func unifiedCgroupID(text string) (uint64, bool) {
	for _, line := range strings.Split(text, "\n") {
		if path, ok := strings.CutPrefix(line, "0::"); ok && strings.HasPrefix(path, "/") && !strings.Contains(path, "/../") {
			return rn.CgroupID("/sys/fs/cgroup" + path)
		}
	}
	return 0, false
}

func readCmdline(pid int32) ([]byte, error) {
	return os.ReadFile("/proc/" + strconv.Itoa(int(pid)) + "/cmdline") //nolint:gosec // a holder of our own socket
}
