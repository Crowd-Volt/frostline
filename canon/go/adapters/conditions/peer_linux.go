package conditions

import (
	"encoding/binary"
	"net"
	"net/netip"

	"golang.org/x/sys/unix"
)

// The device's address answers any process of the box (the guard is on the listener, not on who dials), so the relay asks the kernel
// who holds the other end, as a forward's agent does (frostline_forward.peer_socket): the same account, in the device's own cgroup.

const (
	diagByFamily  = 20 // SOCK_DIAG_BY_FAMILY
	diagCgroupID  = 21 // INET_DIAG_CGROUP_ID
	diagMessage   = 72 // struct inet_diag_msg
	diagUIDOffset = 64
)

// cgroupID is the kernel's id of a cgroup folder: its inode (0: not there).
func cgroupID(folder string) uint64 {
	var st unix.Stat_t
	if unix.Stat(folder, &st) != nil {
		return 0
	}
	return st.Ino
}

// peerOf is the account and the cgroup of the socket that dialled port on the address c was accepted at.
func peerOf(c net.Conn, port int) (uid uint32, cgroup uint64, ok bool) {
	here, err := netip.ParseAddrPort(c.LocalAddr().String())
	there, terr := netip.ParseAddrPort(c.RemoteAddr().String())
	if err != nil || terr != nil || !here.Addr().Unmap().Is4() || !there.Addr().Unmap().Is4() {
		return 0, 0, false
	}
	fd, err := unix.Socket(unix.AF_NETLINK, unix.SOCK_RAW|unix.SOCK_CLOEXEC, unix.NETLINK_SOCK_DIAG)
	if err != nil {
		return 0, 0, false
	}
	defer func() { _ = unix.Close(fd) }()
	_ = unix.SetsockoptTimeval(fd, unix.SOL_SOCKET, unix.SO_RCVTIMEO, &unix.Timeval{Sec: 2})
	request := []byte{unix.AF_INET, unix.IPPROTO_TCP, 0, 0, 0xff, 0xff, 0xff, 0xff}
	request = binary.BigEndian.AppendUint16(request, there.Port())
	request = binary.BigEndian.AppendUint16(request, uint16(port)) //nolint:gosec // a port
	for _, a := range []netip.Addr{there.Addr().Unmap(), here.Addr().Unmap()} {
		four := a.As4()
		request = append(append(request, four[:]...), make([]byte, 12)...)
	}
	request = append(request, 0, 0, 0, 0, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff)
	message := binary.NativeEndian.AppendUint32(nil, uint32(unix.NLMSG_HDRLEN+len(request))) //nolint:gosec // 72
	message = binary.NativeEndian.AppendUint16(message, diagByFamily)
	message = binary.NativeEndian.AppendUint16(message, unix.NLM_F_REQUEST)
	message = append(append(message, make([]byte, 8)...), request...)
	if unix.Sendto(fd, message, 0, &unix.SockaddrNetlink{Family: unix.AF_NETLINK}) != nil {
		return 0, 0, false
	}
	reply := make([]byte, 64<<10)
	n, _, err := unix.Recvfrom(fd, reply, 0)
	if err != nil {
		return 0, 0, false
	}
	return parseDiag(reply[:n])
}

func parseDiag(b []byte) (uid uint32, cgroup uint64, ok bool) {
	if len(b) < unix.NLMSG_HDRLEN+diagMessage || binary.NativeEndian.Uint16(b[4:]) != diagByFamily {
		return 0, 0, false
	}
	uid = binary.NativeEndian.Uint32(b[unix.NLMSG_HDRLEN+diagUIDOffset:])
	rest := b[unix.NLMSG_HDRLEN+diagMessage : max(unix.NLMSG_HDRLEN+diagMessage, min(len(b), int(binary.NativeEndian.Uint32(b))))]
	for len(rest) >= 4 {
		size := int(binary.NativeEndian.Uint16(rest))
		if size < 4 || size > len(rest) {
			break
		}
		if binary.NativeEndian.Uint16(rest[2:]) == diagCgroupID && size >= 12 {
			return uid, binary.NativeEndian.Uint64(rest[4:]), true
		}
		rest = rest[min(len(rest), (size+3)&^3):]
	}
	return uid, 0, false
}
