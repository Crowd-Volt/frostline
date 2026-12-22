package lforward

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"
)

// Root's listeners are accepted for Docker's published ports; every other account's are refused, also behind a root reading.
func TestOwnerAllowed(t *testing.T) {
	const self, other = 1000, 1001
	for _, test := range []struct {
		listeners map[int]bool
		name      string
		peer      int
		known     bool
		published bool // where Docker publishes the address
		system    bool // a root port Docker does not publish (sshd)
	}{
		{nil, "own accepted connection", self, true, true, true},
		{map[int]bool{other: true}, "another account's accepted connection", other, true, false, false},
		{map[int]bool{self: true}, "no table row", 0, false, false, false},
		{map[int]bool{0: true}, "root listens", 0, true, true, false},
		{map[int]bool{self: true}, "own listener not yet accepted", 0, true, true, true},
		{map[int]bool{other: true}, "another account's listener not yet accepted", 0, true, false, false},
		{map[int]bool{0: true, other: true}, "another account beside root on the port", 0, true, false, false},
		{map[int]bool{0: true, self: true}, "own beside root on the port", 0, true, true, false},
		{map[int]bool{}, "root reading with no listener", 0, true, false, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			listeners := func() map[int]bool { return test.listeners }
			if got := ownerAllowed(self, test.peer, test.known, listeners, func() bool { return true }); got != test.published {
				t.Errorf("published: allowed = %v, want %v", got, test.published)
			}
			if got := ownerAllowed(self, test.peer, test.known, listeners, func() bool { return false }); got != test.system {
				t.Errorf("unpublished: allowed = %v, want %v", got, test.system)
			}
		})
	}
}

func TestOnlyDockerProxyPublishesAPort(t *testing.T) {
	proxy := func(host string) []string {
		return []string{"/usr/bin/docker-proxy", "-proto", "tcp", "-host-ip", host, "-host-port", "18990", "-container-port", "22"}
	}
	for _, c := range []struct {
		to   string
		argv []string
		want bool
	}{
		{"127.0.0.1:18990", proxy("127.0.0.1"), true},
		{"[::ffff:127.0.0.1]:18990", proxy("127.0.0.1"), true},
		{"[::1]:18990", proxy("127.0.0.1"), false}, // a root service there is not the container
		{"127.0.0.2:18990", proxy("127.0.0.1"), false},
		{"127.0.0.1:18990", proxy("0.0.0.0"), true},
		{"[::1]:18990", proxy("0.0.0.0"), false},
		{"[::1]:18990", proxy("::"), true},
		{"127.0.0.1:18990", proxy("::"), false},
		{"[::1]:18990", proxy("::1"), true},
		{"127.0.0.1:22", proxy("127.0.0.1"), false},
		{"127.0.0.1:18990", []string{"/usr/bin/docker-proxy", "-host-port", "18990"}, false},
		{"127.0.0.1:22", []string{"/usr/sbin/sshd", "-host-ip", "0.0.0.0", "-host-port", "22"}, false},
		{"127.0.0.1:22", nil, false},
	} {
		if got := publishedBy(c.argv, netip.MustParseAddrPort(c.to)); got != c.want {
			t.Errorf("%v to %s: %v, want %v", c.argv, c.to, got, c.want)
		}
	}
}

// A root listener Docker does not publish is refused. The tables are the test's own, since it is not root.
func TestForwardRefusesAnUnpublishedRootListener(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("needs an account that is not root")
	}
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	conn, err := (&net.Dialer{}).DialContext(t.Context(), "tcp4", listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	ours, ok := conn.LocalAddr().(*net.TCPAddr)
	theirs, also := conn.RemoteAddr().(*net.TCPAddr)
	if !ok || !also {
		t.Fatal("not a TCP connection")
	}
	table := filepath.Join(t.TempDir(), "tcp")
	rows := "header\n" +
		fmt.Sprintf("0: %s 00000000:0000 0A 0 0 0 0\n", tableAddresses(theirs)[0]) +
		fmt.Sprintf("1: %s %s 01 0 0 0 0\n", tableAddresses(theirs)[0], tableAddresses(ours)[0])
	if err = os.WriteFile(table, []byte(rows), 0o600); err != nil {
		t.Fatal(err)
	}
	kernel := tcpTables
	tcpTables = []string{table}
	defer func() { tcpTables = kernel }()
	if uid, known := acceptedBy(conn); !known || uid != 0 {
		t.Fatalf("the table does not show a root listener: uid %d known %v", uid, known)
	}
	if err = CheckOwner(t.Context(), conn); !errors.Is(err, ErrOwner) {
		t.Errorf("%v, want ErrOwner", err)
	}
}

// This account's own server is forwardable over each way a loopback connection shows in the tables.
func TestForwardReachesOwnListeners(t *testing.T) {
	for _, c := range []struct{ network, listen, dial string }{
		{"tcp4", "127.0.0.1:0", "127.0.0.1"}, {"tcp", "[::]:0", "127.0.0.1"}, {"tcp6", "[::1]:0", "[::1]"},
	} {
		listener, err := (&net.ListenConfig{}).Listen(t.Context(), c.network, c.listen)
		if err != nil {
			t.Logf("%s %s: %v", c.network, c.listen, err)
			continue
		}
		address, ok := listener.Addr().(*net.TCPAddr)
		if !ok {
			t.Fatalf("%s: %v is no TCP address", c.network, listener.Addr())
		}
		port := address.Port
		conn, err := dialForward(t.Context(), c.dial+":"+strconv.Itoa(port), time.Second)
		if err != nil {
			t.Errorf("%s %s dialled as %s: %v", c.network, c.listen, c.dial, err)
		} else {
			_ = conn.Close()
		}
		_ = listener.Close()
	}
}

// The system's sshd is not this account's to hand to a device.
func TestForwardRefusesSSHD(t *testing.T) {
	if os.Getuid() == 0 || !listenerUIDs(22)[0] {
		t.Skip("needs a system listener on port 22 and an account that is not root")
	}
	for _, target := range []string{"127.0.0.1:22", "localhost:22", "[::1]:22"} {
		if err := CheckTarget(context.Background(), target); !errors.Is(err, ErrOwner) {
			t.Errorf("%s: %v, want ErrOwner", target, err)
		}
	}
}

// The kernel's tables name the account that listens on a port, for that port and only while it listens.
func TestListenerUIDsNameWhoListens(t *testing.T) {
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	address, ok := listener.Addr().(*net.TCPAddr)
	if !ok {
		t.Fatalf("%v is no TCP address", listener.Addr())
	}
	if got := listenerUIDs(address.Port); !got[os.Getuid()] {
		t.Fatalf("this account listens on port %d, the tables say %v", address.Port, got)
	}
	if got := listenerUIDs(0); len(got) != 0 {
		t.Fatalf("somebody listens on port 0: %v", got)
	}
}
