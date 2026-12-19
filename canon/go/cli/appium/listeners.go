package appium

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
)

// listenState is TCP_LISTEN in /proc/net/tcp's st column.
const listenState = "0A"

// Listener is one listening socket on a port, as /proc/net/tcp or tcp6 names it.
type Listener struct {
	Address string // the local address, in the kernel's hex
	UID     int
	Inode   uint64
}

// Listeners reads every listening socket on port from the kernel's tables (procNet is /proc/net; IPv4 and IPv6 both: an
// IPv6 wildcard socket also takes 127.0.0.1's connections).
func Listeners(procNet string, port int) ([]Listener, error) {
	var found []Listener
	for _, table := range []string{"tcp", "tcp6"} {
		f, err := os.Open(procNet + "/" + table) // #nosec G304 -- the kernel's own table
		if errors.Is(err, os.ErrNotExist) && table == "tcp6" {
			continue // a kernel without IPv6
		}
		if err != nil {
			return nil, err
		}
		got, err := parseListeners(f, port)
		_ = f.Close()
		if err != nil {
			return nil, fmt.Errorf("%s/%s: %w", procNet, table, err)
		}
		found = append(found, got...)
	}
	return found, nil
}

// parseListeners is the listening rows of one table whose local port is port.
func parseListeners(r io.Reader, port int) ([]Listener, error) {
	var found []Listener
	scan := bufio.NewScanner(io.LimitReader(r, 64<<20))
	scan.Buffer(make([]byte, 4096), 4096)
	want := fmt.Sprintf("%04X", port)
	for first := true; scan.Scan(); first = false {
		fields := strings.Fields(scan.Text())
		if first {
			continue // the header
		}
		// sl local_address rem_address st tx_queue:rx_queue tr:tm->when retrnsmt uid timeout inode ...
		if len(fields) < 10 {
			return nil, fmt.Errorf("a row of %d fields", len(fields))
		}
		addr, p, ok := strings.Cut(fields[1], ":")
		if !ok || p != want || fields[3] != listenState {
			continue
		}
		uid, uerr := strconv.Atoi(fields[7])
		inode, ierr := strconv.ParseUint(fields[9], 10, 64)
		if uerr != nil || ierr != nil {
			return nil, fmt.Errorf("a row with uid %q inode %q", fields[7], fields[9])
		}
		found = append(found, Listener{Address: addr, UID: uid, Inode: inode})
	}
	return found, scan.Err()
}

// OwnedBy is Env.Owned for the account uid: every listener on the port is uid's. No listener is no one to send commands to
// (WebDriverAgent may open its MJPEG port after it answers /status).
func OwnedBy(procNet string, uid int) func(port int) error {
	return func(port int) error {
		found, err := Listeners(procNet, port)
		if err != nil {
			return fmt.Errorf("cannot read who listens on port %d: %w", port, err)
		}
		for _, l := range found {
			if l.UID != uid {
				return fmt.Errorf("port %d is held by another account (uid %d, socket inode %d), not by this run's device", port, l.UID, l.Inode)
			}
		}
		return nil
	}
}
