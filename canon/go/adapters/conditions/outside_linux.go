package conditions

import (
	"encoding/binary"
	"net/netip"
	"slices"

	"golang.org/x/sys/unix"

	"frostline/cli/rn"
)

const diagByFamily = 20 // SOCK_DIAG_BY_FAMILY

// ends are the two ends of a socket.
type ends struct{ near, far netip.AddrPort }

// outside are the far ends of the connections the device's own processes hold that do not go through the relay: opened before the
// conditions began, to an address and not a name, to this machine (localhost, a forward), or over UDP. They run at full speed, so an
// answer that leaves them out would promise what the device did not get. The kernel's socket table says each socket's cgroup.
func outside(cgroup uint64, relays func(netip.AddrPort) bool) []string {
	seen := map[string]bool{}
	for _, kind := range []struct {
		family, protocol uint8
		states           uint32
	}{
		{unix.AF_INET, unix.IPPROTO_TCP, 1 << 1}, {unix.AF_INET6, unix.IPPROTO_TCP, 1 << 1}, // established
		{unix.AF_INET, unix.IPPROTO_UDP, 1 << 1}, {unix.AF_INET6, unix.IPPROTO_UDP, 1 << 1}, // connected
	} {
		for _, far := range leaving(dump(kind.family, kind.protocol, kind.states, cgroup)) {
			if !relays(far) {
				name := far.String()
				if kind.protocol == unix.IPPROTO_UDP {
					name += "/udp"
				}
				seen[name] = true
			}
		}
	}
	out := make([]string, 0, len(seen))
	for name := range seen {
		out = append(out, name)
	}
	slices.Sort(out)
	return out
}

// leaving are the far ends of what a device holds that are not its own: an app may talk to itself, and lookups are the relay's.
func leaving(held []ends) []netip.AddrPort {
	own := map[netip.AddrPort]bool{}
	for _, s := range held {
		own[s.near] = true
	}
	var out []netip.AddrPort
	for _, s := range held {
		if !s.far.Addr().IsUnspecified() && s.far.Port() != 53 && !own[s.far] {
			out = append(out, s.far)
		}
	}
	return out
}

// dump is the ends of the box's sockets of one kind that were made in cgroup.
func dump(family, protocol uint8, states uint32, cgroup uint64) []ends {
	fd, err := unix.Socket(unix.AF_NETLINK, unix.SOCK_RAW|unix.SOCK_CLOEXEC, unix.NETLINK_SOCK_DIAG)
	if err != nil {
		return nil
	}
	defer func() { _ = unix.Close(fd) }()
	_ = unix.SetsockoptTimeval(fd, unix.SOL_SOCKET, unix.SO_RCVTIMEO, &unix.Timeval{Sec: 2})
	request := binary.NativeEndian.AppendUint32([]byte{family, protocol, 0, 0}, states)
	request = append(append(request, make([]byte, 40)...), 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff)
	message := binary.NativeEndian.AppendUint32(nil, uint32(unix.NLMSG_HDRLEN+len(request))) //nolint:gosec // 72
	message = binary.NativeEndian.AppendUint16(message, diagByFamily)
	message = binary.NativeEndian.AppendUint16(message, unix.NLM_F_REQUEST|unix.NLM_F_DUMP)
	message = append(append(message, make([]byte, 8)...), request...)
	if unix.Sendto(fd, message, 0, &unix.SockaddrNetlink{Family: unix.AF_NETLINK}) != nil {
		return nil
	}
	var out []ends
	reply := make([]byte, 256<<10)
	for {
		n, _, err := unix.Recvfrom(fd, reply, 0)
		if err != nil || n < unix.NLMSG_HDRLEN {
			return out
		}
		for b := reply[:n]; len(b) >= unix.NLMSG_HDRLEN; {
			size := int(binary.NativeEndian.Uint32(b))
			if size < unix.NLMSG_HDRLEN || size > len(b) || binary.NativeEndian.Uint16(b[4:]) != diagByFamily {
				return out // done, or an error
			}
			if peer, ok := rn.ParseDiag(b[:size]); ok && peer.CgroupID != nil && *peer.CgroupID == cgroup {
				out = append(out, ends{diagEnd(b[unix.NLMSG_HDRLEN:], 0), diagEnd(b[unix.NLMSG_HDRLEN:], 1)})
			}
			b = b[min(len(b), (size+3)&^3):]
		}
	}
}

// diagEnd reads one end of a struct inet_diag_msg: the near one (0: idiag_sport, idiag_src) or the far one (1: idiag_dport, idiag_dst).
func diagEnd(m []byte, end int) netip.AddrPort {
	port, addr := binary.BigEndian.Uint16(m[4+2*end:]), m[8+16*end:]
	if m[0] == unix.AF_INET {
		return netip.AddrPortFrom(netip.AddrFrom4([4]byte(addr[:4])), port)
	}
	return netip.AddrPortFrom(netip.AddrFrom16([16]byte(addr[:16])).Unmap(), port)
}
