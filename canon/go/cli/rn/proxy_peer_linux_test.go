//go:build linux

package rn

import (
	"net"
	"os"
	"strings"
	"testing"
)

// loopbackPair is the accepted end of a loopback TCP connection over network ("tcp4" or "tcp6"); the test is skipped when the
// box has no such loopback.
func loopbackPair(t *testing.T, network, addr string) net.Conn {
	t.Helper()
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

// sock_diag names the peer of an IPv6 loopback connection as it does an IPv4 one: its account and the cgroup it was made in.
func TestPeerSocketNamesAnIPv6LoopbackPeer(t *testing.T) {
	for _, c := range []struct{ network, addr string }{{"tcp4", "127.0.0.1:0"}, {"tcp6", "[::1]:0"}} {
		server := loopbackPair(t, c.network, c.addr)
		peer, ok := PeerSocket(server, 0)
		if !ok || int(peer.UID) != os.Getuid() || peer.Inode == 0 || peer.CgroupID == nil {
			t.Fatalf("%s: peer %+v ok %t, want uid %d with a cgroup", c.network, peer, ok, os.Getuid())
		}
	}
}

// The cgroup a socket was made in is found by its id: the folder this process runs in, as /proc/self/cgroup names it.
func TestCgroupPathFindsThisProcessesCgroup(t *testing.T) {
	text, err := os.ReadFile("/proc/self/cgroup")
	if err != nil {
		t.Skip(err)
	}
	own := ""
	for _, line := range strings.Split(string(text), "\n") {
		if p, ok := strings.CutPrefix(line, "0::"); ok {
			own = p
		}
	}
	id, ok := CgroupID(cgroupRoot + own)
	if own == "" || !ok {
		t.Skipf("no cgroup v2 folder for this process (%q)", own)
	}
	for range 2 { // the second answer comes from what the first remembered
		if got, ok := CgroupPath(id); !ok || got != own {
			t.Fatalf("CgroupPath(%d) = %q %t, want %q", id, got, ok, own)
		}
	}
	server := loopbackPair(t, "tcp4", "127.0.0.1:0")
	if peer, ok := PeerSocket(server, 0); !ok || peer.CgroupID == nil || *peer.CgroupID != id {
		t.Fatalf("the socket's cgroup is %+v, want %d", peer, id)
	}
	if got, ok := CgroupPath(1<<63 + 7); ok {
		t.Fatalf("an id no folder has was found at %q", got)
	}
}
