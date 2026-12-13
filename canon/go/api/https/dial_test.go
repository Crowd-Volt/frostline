package https

import (
	"net"
	"testing"
	"time"
)

// login's one request to a box nothing answers is not retried: five tries of dialTimeout each took 83 s on a Mac.
func TestCheckDoesNotRetryAConnect(t *testing.T) {
	t.Parallel()
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := ln.Addr().String()
	_ = ln.Close()
	client, err := NewClient("https://"+address, Pin{}, "", Build{Target: "linux-arm64"}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	client.retry = []time.Duration{time.Minute}
	started := time.Now()
	if err = client.Check(t.Context()); err == nil || !neverConnected(err) || time.Since(started) > 20*time.Second {
		t.Fatalf("after %s: %v", time.Since(started), err)
	}
}

// A box that does not answer the connect is given up on in seconds: a transport with no dialer of its own waits for the
// system's (75 s on a Mac).
func TestTheClientBoundsAConnect(t *testing.T) {
	t.Parallel()
	if clientTransport(Pin{}, time.Second, time.Second).DialContext == nil || dialTimeout < 10*time.Second || dialTimeout > 20*time.Second {
		t.Fatalf("no bound on the connect (dialTimeout %s)", dialTimeout)
	}
}
