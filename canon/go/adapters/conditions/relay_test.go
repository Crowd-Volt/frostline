package conditions

import (
	"bytes"
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/domain/conditions"
)

// hello is the first flight of a real TLS client for host.
func hello(t *testing.T, host string) []byte {
	t.Helper()
	client, server := net.Pipe()
	go func() {
		_ = tls.Client(client, &tls.Config{ServerName: host, MinVersion: tls.VersionTLS12}).HandshakeContext(t.Context())
	}()
	_ = server.SetReadDeadline(time.Now().Add(300 * time.Millisecond))
	var all []byte
	for {
		b := make([]byte, 8192)
		n, err := server.Read(b)
		all = append(all, b[:n]...)
		if host, more := hostOf(all); err != nil || host != "" || !more {
			break
		}
	}
	_ = client.Close()
	return all
}

func TestTheHostIsReadFromTheFirstBytes(t *testing.T) {
	flight := hello(t, "api.example.test")
	if host, more := hostOf(flight); host != "api.example.test" || more {
		t.Errorf("TLS: %q %v", host, more)
	}
	for cut := range len(flight) { // however the bytes are cut, it waits or knows; it never gives up or guesses
		if host, more := hostOf(flight[:cut]); host != "" && host != "api.example.test" || host == "" && !more {
			t.Fatalf("TLS cut at %d: %q %v", cut, host, more)
		}
	}
	request := "GET /x HTTP/1.1\r\nAccept: */*\r\nHost: shop.example.test:8080\r\n\r\n"
	if host, more := hostOf([]byte(request)); host != "shop.example.test" || more {
		t.Errorf("HTTP: %q %v", host, more)
	}
	if host, more := hostOf([]byte(request[:30])); host != "" || !more {
		t.Errorf("half a request: %q %v", host, more)
	}
	if host, more := hostOf([]byte{0, 1, 2, 3, 4, 5, 6, 7, 8}); host != "" || more {
		t.Errorf("neither: %q %v", host, more)
	}
}

func FuzzHostOf(f *testing.F) {
	f.Add([]byte("\x16\x03\x01\x00\x05\x01\x00\x00\x01\x00"))
	f.Add([]byte("GET / HTTP/1.1\r\nHost: a\r\n\r\n"))
	f.Fuzz(func(_ *testing.T, data []byte) { hostOf(data) })
}

// rig is a device's client whose every connection goes through a relay to one test server.
func rig(t *testing.T, handler http.HandlerFunc) (*Relay, *http.Client, *atomic.Value) {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	relay := NewRelay()
	asked := new(atomic.Value)
	relay.dial = func(ctx context.Context, host string, _ int) (net.Conn, error) {
		asked.Store(host)
		return (&net.Dialer{}).DialContext(ctx, "tcp", server.Listener.Addr().String())
	}
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = l.Close() })
	go relay.Serve(t.Context(), l, 80, func(net.Conn) bool { return true })
	transport := &http.Transport{DisableCompression: true, DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "tcp", l.Addr().String())
	}}
	t.Cleanup(transport.CloseIdleConnections)
	return relay, &http.Client{Transport: transport, Timeout: 20 * time.Second}, asked
}

func get(t *testing.T, client *http.Client, path string) (int, time.Duration, error) {
	t.Helper()
	began := time.Now()
	request, err := http.NewRequestWithContext(t.Context(), http.MethodGet, "http://shop.example.test"+path, http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	reply, err := client.Do(request)
	if err != nil {
		return 0, time.Since(began), err //nolint:wrapcheck // a test's own
	}
	defer func() { _ = reply.Body.Close() }()
	n, err := io.Copy(io.Discard, reply.Body)
	return int(n), time.Since(began), err //nolint:wrapcheck // a test's own
}

func about(t *testing.T, what string, got, want time.Duration, slack float64) {
	t.Helper()
	if got < want-5*time.Millisecond || got > want+time.Duration(slack*float64(want)) {
		t.Errorf("%s took %v, want about %v", what, got.Round(time.Millisecond), want)
	}
}

func TestARequestCostsTheRoundTripsItWouldCost(t *testing.T) {
	relay, client, asked := rig(t, func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("ok")) })
	relay.Set(conditions.Network{DelayMS: 200}, 1, 1)
	_, first, err := get(t, client, "/")
	if err != nil || asked.Load() != "shop.example.test" {
		t.Fatal(err, asked.Load())
	}
	_, second, _ := get(t, client, "/")
	about(t, "the first request (handshake and exchange)", first, 400*time.Millisecond, 0.4)
	about(t, "the next on the same connection", second, 200*time.Millisecond, 0.5)
}

func TestTheRateIsSharedByEveryConnection(t *testing.T) {
	body := bytes.Repeat([]byte("x"), 100_000)
	relay, client, _ := rig(t, func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write(body) })
	relay.Set(conditions.Network{DownKbps: 3200}, 1, 1) // 400 KB a second: two of 100 KB take half a second
	began := time.Now()
	done := make(chan error, 2)
	for range 2 {
		go func() { _, _, err := get(t, client, "/"); done <- err }()
	}
	if err := errors.Join(<-done, <-done); err != nil {
		t.Fatal(err)
	}
	about(t, "200 KB at 400 KB/s", time.Since(began), 500*time.Millisecond, 0.4)
	if c := relay.Counts(); c.BytesDown < 200_000 || c.Connections != 2 {
		t.Errorf("%+v", c)
	}
}

func TestConditionsChangeOnAnOpenConnection(t *testing.T) {
	relay, client, _ := rig(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/slow" {
			_, _ = w.Write(bytes.Repeat([]byte("x"), 500_000))
			return
		}
		_, _ = w.Write([]byte("ok"))
	})
	relay.Set(conditions.Network{DownKbps: 80}, 1, 1) // 50 s for the body
	go func() {
		time.Sleep(200 * time.Millisecond)
		relay.Set(conditions.Network{}, 0, 1)
	}()
	n, took, err := get(t, client, "/slow")
	if err != nil || n != 500_000 || took > 3*time.Second {
		t.Errorf("after the limit was lifted: %d bytes in %v, %v", n, took, err)
	}
}

func TestOfflineResetsWhatIsOpenAndRefusesTheRest(t *testing.T) {
	hang := make(chan struct{})
	defer close(hang)
	relay, client, _ := rig(t, func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte("x"))
		w.(http.Flusher).Flush() //nolint:forcetypeassert // a test's
		<-hang
	})
	go func() {
		time.Sleep(200 * time.Millisecond)
		relay.Set(conditions.Network{Offline: true}, 0, 1)
	}()
	if _, took, err := get(t, client, "/"); err == nil || took > 2*time.Second {
		t.Errorf("an open download went on offline: %v %v", took, err)
	}
	if _, took, err := get(t, client, "/"); err == nil || took > time.Second {
		t.Errorf("a new connection went through offline: %v %v", took, err)
	}
}

func TestAnotherProcessIsRefused(t *testing.T) {
	relay := NewRelay()
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	go relay.Serve(t.Context(), l, 80, func(net.Conn) bool { return false })
	if c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp", l.Addr().String()); err == nil { // else it was reset at once
		defer func() { _ = c.Close() }()
		_, _ = fmt.Fprint(c, "GET / HTTP/1.1\r\nHost: a\r\n\r\n")
		if _, err := c.Read(make([]byte, 1)); err == nil {
			t.Error("a connection that is not the device's was served")
		}
	}
	if relay.Counts().Refused != 1 {
		t.Error("the refusal was not counted")
	}
}

func TestTheRelayReachesNoMetadataService(t *testing.T) {
	for _, host := range []string{"169.254.169.254", "metadata.google.internal"} {
		if _, err := dialHost(t.Context(), host, 80); !errors.Is(err, errBlocked) {
			t.Errorf("%s: %v", host, err)
		}
	}
	for _, addr := range []string{"169.254.169.254", "::ffff:169.254.169.254", "fe80::1", "fd00:ec2::254", "0.0.0.0"} {
		if !blockedAddr(netip.MustParseAddr(addr)) {
			t.Errorf("%s is not blocked", addr)
		}
	}
	if blockedAddr(netip.MustParseAddr("93.184.216.34")) || !strings.Contains(errBlocked.Error(), "device") {
		t.Error("an ordinary address is blocked")
	}
}
