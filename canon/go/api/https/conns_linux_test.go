package https

import (
	"io"
	"log/slog"
	"net"
	"testing"
	"time"
)

func limitedListener(t *testing.T, l *Limits) (*Server, net.Listener) {
	t.Helper()
	srv, err := NewServer(&Config{Auth: fakeAuth{}, Policy: allowAll{}, Blobs: newMemBlobs(t), Core: &fakeCore{t: t}, Unpinned: true,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Limits: *l})
	if err != nil {
		t.Fatal(err)
	}
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	ln = srv.Listener(ln)
	t.Cleanup(func() { _ = ln.Close() })
	return srv, ln
}

// accepted drains the listener into a channel; a refused connection never appears there.
func accepted(ln net.Listener) <-chan net.Conn {
	out := make(chan net.Conn, 256)
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				close(out)
				return
			}
			out <- c
		}
	}()
	return out
}

func dialOpen(t *testing.T, ln net.Listener) net.Conn {
	t.Helper()
	var d net.Dialer
	c, err := d.DialContext(t.Context(), "tcp", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	return c
}

// closedByServer reports whether the peer closed c within d.
func closedByServer(c net.Conn, d time.Duration) bool {
	_ = c.SetReadDeadline(time.Now().Add(d))
	_, err := c.Read(make([]byte, 1))
	return err != nil && !isTimeout(err)
}

func isTimeout(err error) bool {
	ne, ok := err.(net.Error) //nolint:errorlint // a test
	return ok && ne.Timeout()
}

func waitFor(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for end := time.Now().Add(3 * time.Second); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		if ok() {
			return
		}
	}
	t.Fatalf("timed out waiting for %s", what)
}

func (c *connLimiter) counts() (all, pre int) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.all), c.pre.Len()
}

// One address may hold ConnsPerAddr connections; the next is closed unaccepted, and a closed one frees its slot.
func TestConnsPerAddressCap(t *testing.T) {
	srv, ln := limitedListener(t, &Limits{ConnsPerAddr: 3, PreAuthConns: 100, MaxConns: 100})
	got := accepted(ln)
	var held []net.Conn
	for range 3 {
		held = append(held, dialOpen(t, ln))
	}
	waitFor(t, "three accepted", func() bool { all, _ := srv.conns.counts(); return all == 3 })
	over := dialOpen(t, ln)
	if !closedByServer(over, 2*time.Second) {
		t.Fatal("a fourth connection from one address was kept")
	}
	if all, _ := srv.conns.counts(); all != 3 {
		t.Fatalf("%d counted", all)
	}
	_ = (<-got).Close() // the server side of one: its slot returns
	waitFor(t, "a slot", func() bool { all, _ := srv.conns.counts(); return all == 2 })
	_ = dialOpen(t, ln)
	waitFor(t, "the new one", func() bool { all, _ := srv.conns.counts(); return all == 3 })
	_ = held
}

// Over the unauthenticated cap the OLDEST unauthenticated connection is evicted, and an authenticated one is never.
func TestPreAuthEvictionKeepsAuthenticatedConnections(t *testing.T) {
	srv, ln := limitedListener(t, &Limits{PreAuthConns: 2, ConnsPerAddr: 100, MaxConns: 100})
	got := accepted(ln)
	first := dialOpen(t, ln)
	server1 := <-got
	srv.conns.authenticated(asLim(t, server1)) // the first one's request was admitted
	second := dialOpen(t, ln)
	<-got
	third := dialOpen(t, ln)
	<-got
	fourth := dialOpen(t, ln) // pre-auth: second, third, fourth is one over the cap of 2
	<-got
	if !closedByServer(second, 2*time.Second) {
		t.Fatal("the oldest unauthenticated connection was not evicted")
	}
	if closedByServer(first, 100*time.Millisecond) || closedByServer(third, 100*time.Millisecond) || closedByServer(fourth, 100*time.Millisecond) {
		t.Fatal("a newer or authenticated connection was closed")
	}
}

// A connection that has not authenticated within PreAuthWithin is closed; one that did is not.
func TestPreAuthDeadline(t *testing.T) {
	srv, ln := limitedListener(t, &Limits{PreAuthWithin: 150 * time.Millisecond, PreAuthConns: 10, ConnsPerAddr: 10, MaxConns: 10})
	got := accepted(ln)
	idle := dialOpen(t, ln)
	<-got
	authed := dialOpen(t, ln)
	srv.conns.authenticated(asLim(t, <-got))
	if !closedByServer(idle, 2*time.Second) {
		t.Fatal("a silent unauthenticated connection was kept past the deadline")
	}
	if closedByServer(authed, 400*time.Millisecond) {
		t.Fatal("an authenticated connection was closed by the pre-auth deadline")
	}
	waitFor(t, "idle slot returned", func() bool { all, pre := srv.conns.counts(); return all == 1 && pre == 0 })
}

// The total cap holds across addresses of the same box.
func TestTotalConnectionCap(t *testing.T) {
	srv, ln := limitedListener(t, &Limits{MaxConns: 2, PreAuthConns: 10, ConnsPerAddr: 10})
	_ = accepted(ln)
	_, _ = dialOpen(t, ln), dialOpen(t, ln)
	waitFor(t, "two", func() bool { all, _ := srv.conns.counts(); return all == 2 })
	if !closedByServer(dialOpen(t, ln), 2*time.Second) {
		t.Fatal("a connection over the total cap was kept")
	}
}

func asLim(t *testing.T, c net.Conn) *limConn {
	t.Helper()
	lc, ok := c.(*limConn)
	if !ok {
		t.Fatalf("%T is not a counted connection", c)
	}
	return lc
}
