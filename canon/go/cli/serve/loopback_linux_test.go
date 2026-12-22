package serve

import (
	"crypto/tls"
	"fmt"
	"net"
	"os"
	"os/exec"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/cli/rn"
)

// The kernel names this account as the owner of a loopback peer that runs as it, over IPv4 and IPv6, also through the TLS
// wrapper serve's requests carry.
func TestLoopbackOwnNamesThisAccountsPeer(t *testing.T) {
	accepted := func(network, addr string) net.Conn {
		var lc net.ListenConfig
		ln, err := lc.Listen(t.Context(), network, addr)
		if err != nil {
			t.Skipf("no %s loopback: %v", network, err)
		}
		t.Cleanup(func() { _ = ln.Close() })
		var d net.Dialer
		client, err := d.DialContext(t.Context(), network, ln.Addr().String())
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = client.Close() })
		server, err := ln.Accept()
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = server.Close() })
		return server
	}
	server := accepted("tcp4", "127.0.0.1:0")
	if !loopbackOwn(server) || !loopbackOwn(tls.Server(server, &tls.Config{MinVersion: tls.VersionTLS13})) {
		t.Fatal("a loopback peer of this account was not named as its own")
	}
	if !loopbackOwn(accepted("tcp6", "[::1]:0")) {
		t.Fatal("an IPv6 loopback peer of this account was not named as its own")
	}
}

// A peer is the account's own only when it runs as the account and its socket was made outside every device launch unit: a
// device app runs as the account too. A socket whose cgroup is unknown is not.
func TestOwnPeerLeavesOutDeviceApps(t *testing.T) {
	paths := map[uint64]string{
		1: "/user.slice/user-1000.slice/session-4.scope",
		2: "/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-h85-I-20261214T000000Z-abcdef.service",
		3: "/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-x.service/runner",
		4: "/",
		5: "/user.slice/user-1000.slice/user@1000.service/app.slice/app-frostline.slice/frostline-conditions-7a0f9f86ee64.service",
	}
	lookup := func(id uint64) (string, bool) { p, ok := paths[id]; return p, ok }
	id := func(v uint64) *uint64 { return &v }
	for name, c := range map[string]struct {
		peer rn.PeerSock
		want bool
	}{
		"an ssh session":           {rn.PeerSock{UID: 1000, CgroupID: id(1)}, true},
		"the root cgroup":          {rn.PeerSock{UID: 1000, CgroupID: id(4)}, true},
		"a device app":             {rn.PeerSock{UID: 1000, CgroupID: id(2)}, false},
		"inside a device unit":     {rn.PeerSock{UID: 1000, CgroupID: id(3)}, false},
		"a conditions keeper":      {rn.PeerSock{UID: 1000, CgroupID: id(5)}, false},
		"an unknown cgroup":        {rn.PeerSock{UID: 1000, CgroupID: id(9)}, false},
		"no cgroup named":          {rn.PeerSock{UID: 1000}, false},
		"another account's socket": {rn.PeerSock{UID: 1001, CgroupID: id(1)}, false},
	} {
		if got := ownPeer(c.peer, 1000, lookup); got != c.want {
			t.Errorf("%s: own %t, want %t", name, got, c.want)
		}
	}
}

// The configuration Run serves with asks the kernel about a loopback peer: without it every loopback peer would share one
// source.
func TestFrontConfigAsksTheKernelAboutLoopbackPeers(t *testing.T) {
	own := frontConfig(&https.Config{}).LoopbackOwn
	if own == nil {
		t.Fatal("Run's front configuration has no LoopbackOwn")
	}
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp4", "127.0.0.1:0")
	if err != nil {
		t.Skipf("no loopback: %v", err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	var d net.Dialer
	client, err := d.DialContext(t.Context(), "tcp4", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = client.Close() })
	server, err := ln.Accept()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = server.Close() })
	if !own(server) {
		t.Fatal("Run's LoopbackOwn did not name this account's own loopback peer")
	}
}

// A connection made from inside a device launch unit is not the account's own, though the kernel names the account as its owner:
// the real kernel's cgroup answer goes through loopbackOwn.
func TestLoopbackOwnRefusesAPeerInADeviceUnit(t *testing.T) {
	if _, err := exec.LookPath("systemd-run"); err != nil {
		t.Skip("no systemd-run")
	}
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	unit := fmt.Sprintf("ios-linux-app-servetest-%d-%d", os.Getpid(), time.Now().UnixNano())
	addr, ok := ln.Addr().(*net.TCPAddr)
	if !ok {
		t.Fatalf("listener address %v", ln.Addr())
	}
	dial := fmt.Sprintf("exec 3<>/dev/tcp/127.0.0.1/%d; read -r -t 20 _ <&3", addr.Port)
	cmd := exec.CommandContext(t.Context(), "systemd-run", "--user", "--scope", "--quiet", "--unit", unit, "bash", "-c", dial) //nolint:gosec // G204: the test's own unit name and port
	if err := cmd.Start(); err != nil {
		t.Skipf("no user scope: %v", err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	type accepted struct {
		c   net.Conn
		err error
	}
	got := make(chan accepted, 1)
	go func() { c, err := ln.Accept(); got <- accepted{c, err} }()
	select {
	case a := <-got:
		if a.err != nil {
			t.Fatal(a.err)
		}
		t.Cleanup(func() { _ = a.c.Close() })
		if loopbackOwn(a.c) {
			t.Fatalf("a peer in %s was named as this account's own", unit)
		}
	case <-time.After(15 * time.Second):
		_ = ln.Close()
		t.Skip("the user manager made no scope (no user session)")
	}
}
