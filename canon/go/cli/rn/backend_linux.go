package rn

import (
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
)

// checkListenerOwner refuses a connection whose accepted side belongs to another account: a connection's far end reads as
// uid 0 until the listener accepts it, so a root reading is checked against every LISTEN row of the port.
func checkListenerOwner(conn net.Conn, port int) error {
	uid, known := peerUID(conn)
	self := os.Getuid()
	if known && uid == self {
		return nil
	}
	if known && uid == 0 {
		holders := listenerUIDs(port)
		ok := len(holders) > 0
		for holder := range holders {
			ok = ok && (holder == 0 || holder == self)
		}
		if ok {
			return nil
		}
	}
	return errBackendOwner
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
