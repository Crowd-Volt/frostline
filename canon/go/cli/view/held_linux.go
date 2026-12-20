package view

import (
	"bufio"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// procRoot is where the kernel's process and socket tables are read from.
const procRoot = "/proc"

// listening is the kernel's state number of a TCP socket that listens (include/net/tcp_states.h TCP_LISTEN).
const listening = "0A"

// heldBy says why the TCP port of listen (an IPv4 HOST:PORT) is not held by process pid running as uid, or nil when it is.
// Every listening socket that takes connections for that address (on it, or on a wildcard address of the same port, in
// tcp or tcp6) must be pid's own, by its socket inode among pid's open files, and owned by uid. No such socket at all is
// no proof either.
func heldBy(root, listen string, pid, uid int) error {
	host, portText, err := net.SplitHostPort(listen)
	if err != nil {
		return fmt.Errorf("the ready file's address %q: %w", listen, err)
	}
	ip := net.ParseIP(host).To4()
	port, err := strconv.ParseUint(portText, 10, 16)
	if ip == nil || err != nil || port == 0 {
		return fmt.Errorf("the ready file's address %q is not an IPv4 address and a port", listen)
	}
	if pid <= 0 {
		return errors.New("the view's unit has no main process")
	}
	var found []socketRow
	for _, table := range []string{"tcp", "tcp6"} {
		rows, readErr := listeners(filepath.Join(root, "net", table))
		if readErr != nil {
			if table == "tcp6" && errors.Is(readErr, os.ErrNotExist) { // a kernel without IPv6
				continue
			}
			return readErr
		}
		for _, row := range rows {
			if uint64(row.port) == port && takes(row.ip, ip) {
				found = append(found, row)
			}
		}
	}
	if len(found) == 0 {
		return fmt.Errorf("nothing listens on %s", listen)
	}
	open, err := socketsOf(root, pid)
	if err != nil {
		return err
	}
	for _, row := range found {
		switch {
		case row.uid != uid:
			return fmt.Errorf("%s is held by another account (uid %d), not by this one's server", listen, row.uid)
		case !open[row.inode]:
			return fmt.Errorf("%s is held by another process of this account, not by the view's server (pid %d)", listen, pid)
		}
	}
	return nil
}

// takes is whether a socket listening on bound gets connections to ip: the same address, a wildcard, or ip as IPv6 maps it.
func takes(bound, ip net.IP) bool {
	return bound.IsUnspecified() || bound.Equal(ip)
}

type socketRow struct {
	inode string
	ip    net.IP
	uid   int
	port  uint16
}

// listeners reads the listening sockets of one of the kernel's tables (/proc/net/tcp or tcp6).
func listeners(path string) ([]socketRow, error) {
	f, err := os.Open(path) // #nosec G304 -- the kernel's own table, under procRoot
	if err != nil {
		return nil, err
	}
	defer func() { _ = f.Close() }()
	var rows []socketRow
	lines := bufio.NewScanner(f)
	lines.Buffer(make([]byte, 0, 4096), 1<<20)
	for first := true; lines.Scan(); first = false {
		fields := strings.Fields(lines.Text())
		if first || len(fields) < 10 || fields[3] != listening {
			continue // the header, or a socket that does not listen
		}
		ip, port, ok := kernelAddress(fields[1])
		uid, uidErr := strconv.Atoi(fields[7])
		if !ok || uidErr != nil {
			return nil, fmt.Errorf("%s: a line that does not read: %q", path, lines.Text())
		}
		rows = append(rows, socketRow{ip: ip, port: port, uid: uid, inode: fields[9]})
	}
	if err := lines.Err(); err != nil {
		return nil, err
	}
	return rows, nil
}

// kernelAddress reads the table's ADDRESS:PORT: the address as 32-bit words in the machine's byte order, the port in hex.
func kernelAddress(field string) (net.IP, uint16, bool) {
	addr, portHex, found := strings.Cut(field, ":")
	raw, err := hex.DecodeString(addr)
	port, portErr := strconv.ParseUint(portHex, 16, 16)
	if !found || err != nil || portErr != nil || (len(raw) != 4 && len(raw) != 16) {
		return nil, 0, false
	}
	ip := make(net.IP, len(raw))
	for i := 0; i < len(raw); i += 4 {
		binary.BigEndian.PutUint32(ip[i:], binary.NativeEndian.Uint32(raw[i:]))
	}
	if len(ip) == net.IPv6len {
		if v4 := ip.To4(); v4 != nil && !ip.IsUnspecified() { // ::ffff:a.b.c.d is the IPv4 address
			return v4, uint16(port), true
		}
	}
	return ip, uint16(port), true
}

// socketsOf is the socket inodes among pid's open files.
func socketsOf(root string, pid int) (map[string]bool, error) {
	folder := filepath.Join(root, strconv.Itoa(pid), "fd")
	entries, err := os.ReadDir(folder)
	if err != nil {
		return nil, fmt.Errorf("the view's server (pid %d): its open files: %w", pid, err)
	}
	open := map[string]bool{}
	for _, entry := range entries {
		target, linkErr := os.Readlink(filepath.Join(folder, entry.Name()))
		if inode, ok := strings.CutPrefix(target, "socket:["); linkErr == nil && ok {
			open[strings.TrimSuffix(inode, "]")] = true
		}
	}
	return open, nil
}
