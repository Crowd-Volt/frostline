package rn

import (
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
)

// checkListenerOwner refuses a connection whose accepted side belongs to another account.
func checkListenerOwner(conn net.Conn, port int) error {
	uid, known := peerUID(conn)
	if backendOwnerAllowed(os.Getuid(), uid, known, func() map[int]bool { return listenerUIDs(port) }) {
		return nil
	}
	return errBackendOwner
}

// backendOwnerAllowed accepts this account's listeners and root's. Root's are accepted because the root Docker daemon holds
// every published container port in docker-proxy, which is how many backends run. This does not tell whose container it
// is: a container another account published through that daemon passes too. Whoever can publish there is already root on
// this machine, so the check is no boundary against them; it is one against every account without root.
//
// A connection's far end reads as uid 0 until the listener accepts it, so a root reading counts only when every LISTEN row
// of the port is root's or this account's.
func backendOwnerAllowed(self, peer int, known bool, listeners func() map[int]bool) bool {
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
	return len(holders) > 0
}

// tcpRows is the /proc/net/tcp and tcp6 rows: local, remote, state, uid.
type tcpRow struct {
	local, remote, state string
	uid                  int
}

func readTCPRows() []tcpRow {
	var rows []tcpRow
	for _, name := range []string{"/proc/net/tcp", "/proc/net/tcp6"} {
		data, err := readProcFile(name)
		if err != nil {
			continue
		}
		lines := strings.Split(string(data), "\n")
		for _, line := range lines[min(1, len(lines)):] {
			fields := strings.Fields(line)
			if len(fields) < 8 {
				continue
			}
			uid, _ := strconv.Atoi(fields[7])
			rows = append(rows, tcpRow{local: fields[1], remote: fields[2], state: fields[3], uid: uid})
		}
	}
	return rows
}

// readProcFile reads a /proc table of this host (the caller's view of its own sockets).
func readProcFile(name string) ([]byte, error) {
	data, err := os.ReadFile(name) // #nosec G304 -- a fixed /proc table
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	return data, nil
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

// peerUID is the owner of the accepted side of a loopback connection: the table row whose local address is our remote
// one and whose remote address is our local one.
func peerUID(conn net.Conn) (int, bool) {
	local, lok := conn.LocalAddr().(*net.TCPAddr)
	remote, rok := conn.RemoteAddr().(*net.TCPAddr)
	if !lok || !rok {
		return 0, false
	}
	want := func(a *net.TCPAddr) string {
		ip := a.IP.To4()
		if ip == nil {
			return ""
		}
		return fmt.Sprintf("%02X%02X%02X%02X:%04X", ip[3], ip[2], ip[1], ip[0], a.Port)
	}
	ours, theirs := want(local), want(remote)
	for _, row := range readTCPRows() {
		if row.local == theirs && row.remote == ours {
			return row.uid, true
		}
	}
	return 0, false
}
