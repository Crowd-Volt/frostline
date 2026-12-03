package lforward

import (
	"bytes"
	"context"
	"encoding/binary"
	"fmt"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
)

// ownerAllowed judges a connection by who accepted it. self's own pass and another account's never do. A root reading is the
// far end before the listener accepts, or a root listener: it passes when every LISTEN row of the port is root's or self's,
// and, where one is root's, root says that root's listener on this port is one to reach.
func ownerAllowed(self, peer int, known bool, listeners func() map[int]bool, root func() bool) bool {
	if !known || (peer != self && peer != 0) {
		return false
	}
	if peer == self {
		return true
	}
	holders := listeners()
	for holder := range holders {
		if holder != 0 && holder != self {
			return false
		}
	}
	return len(holders) > 0 && (!holders[0] || root())
}

// publishedBy reports that argv is Docker's proxy for the host address and port that was dialled. 0.0.0.0 covers every
// IPv4 address and :: every IPv6 one, as the sockets Docker opens do.
func publishedBy(argv []string, to netip.AddrPort) bool {
	if len(argv) == 0 || argv[0][strings.LastIndex(argv[0], "/")+1:] != "docker-proxy" {
		return false
	}
	value := func(flag string) string {
		if at := slices.Index(argv, flag); at > 0 && at+1 < len(argv) {
			return argv[at+1]
		}
		return ""
	}
	host, err := netip.ParseAddr(value("-host-ip"))
	if err != nil || value("-host-port") != strconv.Itoa(int(to.Port())) {
		return false
	}
	dialled := to.Addr().Unmap()
	if host.IsUnspecified() {
		return host.Is4() == dialled.Is4()
	}
	return host.Unmap() == dialled
}

// CheckOwner judges a connection to a server on this machine before a device's bytes go to it, for `net forward` and for
// `rn up` alike: this account's own listeners, and root's only where Docker's proxy publishes that address and port (the
// root daemon holds every published container port, which is how many backends run). This does not tell whose container
// it is: a container another account published through that daemon passes too. Whoever can publish there is already root
// on this machine, so the check is no boundary against them; it is one against every account without root.
func CheckOwner(_ context.Context, conn net.Conn) error {
	remote, ok := conn.RemoteAddr().(*net.TCPAddr)
	if !ok {
		return ErrOwner
	}
	uid, known := acceptedBy(conn)
	if ownerAllowed(os.Getuid(), uid, known, func() map[int]bool { return listenerUIDs(remote.Port) },
		func() bool { return dockerPublishes(remote.AddrPort()) }) {
		return nil
	}
	return ErrOwner
}

// dockerPublishes reports a docker-proxy of root's for the address. Another account's process naming itself so does not count.
func dockerPublishes(to netip.AddrPort) bool {
	found, err := filepath.Glob("/proc/[0-9]*/cmdline")
	if err != nil {
		return false
	}
	for _, path := range found {
		data, err := os.ReadFile(path) // #nosec G304 -- a /proc entry
		if err != nil || !publishedBy(strings.Split(string(bytes.TrimRight(data, "\x00")), "\x00"), to) {
			continue
		}
		info, err := os.Stat(filepath.Dir(path))
		if err != nil {
			continue
		}
		if owner, ok := info.Sys().(*syscall.Stat_t); ok && owner.Uid == 0 {
			return true
		}
	}
	return false
}

// tcpTables are the kernel's socket tables; a test names its own.
var tcpTables = []string{"/proc/net/tcp", "/proc/net/tcp6"}

// tcpRow is a row of /proc/net/tcp or tcp6.
type tcpRow struct {
	local, remote, state string
	uid                  int
}

func readTCPRows() []tcpRow {
	var rows []tcpRow
	for _, name := range tcpTables {
		data, err := os.ReadFile(name) // #nosec G304 -- a fixed /proc table
		if err != nil {
			continue
		}
		lines := strings.Split(string(data), "\n")
		for _, line := range lines[min(1, len(lines)):] {
			fields := strings.Fields(line)
			if len(fields) < 8 {
				continue
			}
			uid, err := strconv.Atoi(fields[7])
			if err != nil {
				continue
			}
			rows = append(rows, tcpRow{local: fields[1], remote: fields[2], state: fields[3], uid: uid})
		}
	}
	return rows
}

func listenerUIDs(port int) map[int]bool {
	out := map[int]bool{}
	for _, row := range readTCPRows() {
		_, hexPort, _ := strings.Cut(row.local, ":")
		if value, err := strconv.ParseInt(hexPort, 16, 32); err == nil && row.state == "0A" && int(value) == port {
			out[row.uid] = true
		}
	}
	return out
}

// tableAddresses are the ways the tables write an address: IPv4 in tcp (and as ::ffff:a.b.c.d in tcp6, where a dual-stack
// listener's side of an IPv4 connection appears), IPv6 in tcp6. Each 32-bit word is printed in host byte order.
func tableAddresses(a *net.TCPAddr) []string {
	words := func(ip []byte) string {
		var text strings.Builder
		for i := 0; i < len(ip); i += 4 {
			fmt.Fprintf(&text, "%08X", binary.NativeEndian.Uint32(ip[i:]))
		}
		return fmt.Sprintf("%s:%04X", text.String(), a.Port)
	}
	if v4 := a.IP.To4(); v4 != nil {
		return []string{words(v4), words(v4.To16())}
	}
	return []string{words(a.IP.To16())}
}

// acceptedBy is the owner of the accepted side of a loopback connection: the table row whose local address is our remote
// one and whose remote address is our local one.
func acceptedBy(conn net.Conn) (int, bool) {
	local, lok := conn.LocalAddr().(*net.TCPAddr)
	remote, rok := conn.RemoteAddr().(*net.TCPAddr)
	if !lok || !rok {
		return 0, false
	}
	ours, theirs := tableAddresses(local), tableAddresses(remote)
	for _, row := range readTCPRows() {
		for i, theirAddress := range theirs {
			if row.local == theirAddress && i < len(ours) && row.remote == ours[i] {
				return row.uid, true
			}
		}
	}
	return 0, false
}
