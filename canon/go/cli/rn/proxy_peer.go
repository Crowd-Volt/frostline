package rn

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"os"
	"os/exec"
	"strconv"
	"syscall"
	"time"
)

// PeerSock is what the kernel's sock_diag says of the socket at the other end of a loopback TCP connection.
type PeerSock struct {
	CgroupID *uint64 // the cgroup the peer socket was created in (INET_DIAG_CGROUP_ID): its /sys/fs/cgroup folder's inode
	UID      uint32
	Inode    uint32
}

// sockDiagByFamily is SOCK_DIAG_BY_FAMILY, the netlink message type of a sock_diag request and its answers.
const sockDiagByFamily = 20

// inetDiagCgroupID is the INET_DIAG_CGROUP_ID attribute.
const inetDiagCgroupID = 21

// ParseDiag reads one inet_diag_msg answer: false when it is not one.
func ParseDiag(data []byte) (PeerSock, bool) {
	ne := binary.NativeEndian
	if len(data) < 16+72 {
		return PeerSock{}, false
	}
	n, typ := int(ne.Uint32(data[0:])), ne.Uint16(data[4:])
	if typ != sockDiagByFamily {
		return PeerSock{}, false
	}
	out := PeerSock{UID: ne.Uint32(data[16+64:]), Inode: ne.Uint32(data[16+68:])}
	off, end := 16+72, min(n, len(data))
	for off+4 <= end {
		alen, atype := int(ne.Uint16(data[off:])), ne.Uint16(data[off+2:]) //nolint:gosec // G602: the loop keeps off+4 <= end <= len(data)
		if alen < 4 {
			break
		}
		if atype == inetDiagCgroupID && alen >= 12 && off+12 <= len(data) {
			id := ne.Uint64(data[off+4:])
			out.CgroupID = &id
		}
		off += (alen + 3) &^ 3
	}
	return out, true
}

// CgroupID is the kernel's id of a cgroup folder (cgroup v2: its inode number).
func CgroupID(path string) (uint64, bool) {
	info, err := os.Stat(path)
	if err != nil {
		return 0, false
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return 0, false
	}
	return st.Ino, true
}

// UnitCgroup is the cgroup folder of a device's app unit under this user's systemd manager (uid < 0: this account).
func UnitCgroup(ctx context.Context, unit string, uid int) (string, bool) {
	if uid < 0 {
		uid = os.Getuid()
	}
	u := strconv.Itoa(uid)
	p := "/sys/fs/cgroup/user.slice/user-" + u + ".slice/user@" + u + ".service/app.slice/" + unit
	if isDir(p) {
		return p, true
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "systemctl", "--user", "show", unit, "-p", "ControlGroup", "--value").Output() // #nosec G204 -- fixed program, the unit is one argument
	var exit *exec.ExitError
	if err != nil && (!errors.As(err, &exit) || ctx.Err() != nil) {
		return "", false
	}
	cg := string(bytes.TrimSpace(out))
	if cg != "" && isDir("/sys/fs/cgroup"+cg) {
		return "/sys/fs/cgroup" + cg, true
	}
	return "", false
}

func isDir(p string) bool {
	info, err := os.Stat(p)
	if err != nil || info == nil {
		return false
	}
	return info.IsDir()
}

// PortOwner is a process that holds a listening socket.
type PortOwner struct {
	Comm string
	PID  int
}

func contains(list []string, s string) bool {
	for _, e := range list {
		if e == s {
			return true
		}
	}
	return false
}
