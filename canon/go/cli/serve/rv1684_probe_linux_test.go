package serve

// REVIEW-1684 probes. Copy into canon/go/cli/serve/. Each test FAILS on 3587283d5 and should pass once its finding is fixed.

import (
	"context"
	"crypto/tls"
	"io"
	"net"
	"net/netip"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/cli/servebox"
)

// Finding 1: nothing bounds the connections a stranger holds open. Every TLS connection a tailnet peer opens (no token
// needed) is accepted and kept for IdleTimeout (2 min) after the h2 preface. The request caps (Total 64, PerToken,
// Member) only count requests, which a stranger never needs to send. With the unit's LimitNOFILE=4096, ~4000 such
// connections exhaust serve's descriptors: accept backs off, and every member call fails to dial core.sock.
func TestRV1684StrangerConnectionsAreBounded(t *testing.T) {
	r := startRun(t)
	const attempts = 200 // well above any sane per-address cap (say 32) and above Total (64)
	held := make([]net.Conn, 0, attempts)
	t.Cleanup(func() {
		for _, c := range held {
			_ = c.Close()
		}
	})
	preface := append([]byte("PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"), 0, 0, 0, 4, 0, 0, 0, 0, 0) // preface + empty SETTINGS
	accepted := 0
	for range attempts {
		d := net.Dialer{Timeout: 2 * time.Second}
		raw, err := d.Dial("tcp", r.addr.String())
		if err != nil {
			continue
		}
		c := tls.Client(raw, &tls.Config{InsecureSkipVerify: true, NextProtos: []string{"h2"}, MinVersion: tls.VersionTLS13}) // #nosec G402 -- a stranger
		_ = c.SetDeadline(time.Now().Add(2 * time.Second))
		if c.HandshakeContext(t.Context()) != nil {
			_ = raw.Close()
			continue
		}
		if _, err = c.Write(preface); err != nil {
			_ = c.Close()
			continue
		}
		var hdr [9]byte // the server's SETTINGS frame: it took the connection
		if _, err = io.ReadFull(c, hdr[:]); err != nil {
			_ = c.Close()
			continue
		}
		_ = c.SetDeadline(time.Time{})
		held = append(held, c)
		accepted++
	}
	if accepted == attempts {
		t.Fatalf("serve accepted and holds all %d unauthenticated connections from one address: no connection cap before authentication", attempts)
	}
}

// Finding 4: two serves of one member run side by side on one state directory. Nothing locks State, so both replay,
// compact and append the same upload journal (and double the per-member request cap of ruling 36).
func TestRV1684OneServePerMember(t *testing.T) {
	r := startRun(t)
	sock := fakeCore(t, nil)
	kit, _ := kitWithPin(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	ready := make(chan struct{})
	done := make(chan error, 1)
	opts := Options{Log: Discard(), Tokens: sqliteBackend, Dirs: r.dirs, CoreSocket: sock, Kit: kit, Listen: servebox.Listen{Addr: netip.MustParseAddrPort("127.0.0.1:0")},
		Ready: func(net.Addr, https.Pin) { close(ready) }}
	go func() { done <- Run(ctx, &opts) }()
	select {
	case <-ready:
		t.Fatal("a second serve of the same member started on the same state directory")
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("the second serve neither started nor refused")
	}
}
