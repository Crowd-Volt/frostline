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
	"os"
	"runtime"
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
		if _, err := NewRelay().dialHost(t.Context(), host, 80); !errors.Is(err, errBlocked) {
			t.Errorf("%s: %v", host, err)
		}
	}
	relay := NewRelay() // a name anyone can point there
	relay.resolve = func(context.Context, string, string) ([]netip.Addr, error) {
		return []netip.Addr{netip.MustParseAddr("169.254.169.254"), netip.MustParseAddr("fd00:ec2::254")}, nil
	}
	if _, err := relay.dialHost(t.Context(), "innocent.example.test", 80); !errors.Is(err, errBlocked) {
		t.Errorf("a name that leads to the metadata service: %v", err)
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

func TestUploadsGoAtTheUploadRate(t *testing.T) {
	relay, client, _ := rig(t, func(w http.ResponseWriter, r *http.Request) { _, _ = io.Copy(w, http.MaxBytesReader(w, r.Body, 1)) })
	relay.Set(conditions.Network{DownKbps: 80_000, UpKbps: 800}, 1, 1) // 100 KB a second
	began := time.Now()
	request, err := http.NewRequestWithContext(t.Context(), http.MethodPost, "http://shop.example.test/", bytes.NewReader(make([]byte, 50_000)))
	if err != nil {
		t.Fatal(err)
	}
	if reply, err := client.Do(request); err == nil {
		_ = reply.Body.Close()
	}
	for relay.Counts().BytesUp < 50_000 && time.Since(began) < 5*time.Second {
		time.Sleep(5 * time.Millisecond)
	}
	about(t, "50 KB up at 100 KB/s", time.Since(began), 500*time.Millisecond, 0.4)
}

// sink is a relay between one device connection and a host that takes everything; it says what each connection's host was.
func sink(t *testing.T, port int, names ...string) (send func(string) error, went chan string, told chan server) {
	t.Helper()
	relay := NewRelay()
	went, told = make(chan string, 1), make(chan server, 1)
	relay.nameless = func(s server, _ int) { told <- s }
	relay.dial = func(_ context.Context, host string, _ int) (net.Conn, error) {
		went <- host
		a, b := net.Pipe()
		go func() { _, _ = io.Copy(io.Discard, b) }()
		return a, nil
	}
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = l.Close() })
	go relay.Serve(t.Context(), l, port, func(net.Conn) bool { return true })
	for _, name := range names {
		relay.lookup(t.Context(), name, "x")
	}
	return func(bytes string) error {
		c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp", l.Addr().String())
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = c.Close() })
		_, _ = c.Write([]byte(bytes))
		_ = c.SetReadDeadline(time.Now().Add(300 * time.Millisecond))
		_, err = c.Read(make([]byte, 1))
		return err //nolint:wrapcheck // a test's own
	}, went, told
}

func TestBytesThatNameNoHostGoToTheOnlyOneTheyCanBeFor(t *testing.T) {
	const login = "\x10\x20\x00\x04MQTT user:password for mqtt.example.test"
	send, went, _ := sink(t, 1883, "mqtt.example.test", "mqtt.example.test")
	if err := send(login); !errors.Is(err, os.ErrDeadlineExceeded) || <-went != "mqtt.example.test" {
		t.Errorf("the only host looked up did not get the bytes: %v", err)
	}
	send, went, told := sink(t, 1883, "mqtt.example.test", "ads.other.test")
	if err := send(login); err == nil || errors.Is(err, os.ErrDeadlineExceeded) || len(went) != 0 {
		t.Errorf("with two names looked up the bytes went somewhere: %v", err)
	}
	if got := <-told; got != (server{"ads.other.test", 1883}) {
		t.Errorf("told of %+v", got)
	}
}

func TestACancelledDownloadLeavesNothingOpen(t *testing.T) {
	relay := NewRelay()
	relay.Set(conditions.Network{DelayMS: 800}, 1, 1)
	source, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = source.Close() }()
	go func() { // a reply: small pieces first, then as fast as it goes
		for {
			c, ended := source.Accept()
			if ended != nil {
				return
			}
			go func() {
				_, _ = c.Read(make([]byte, 4096)) // at 1200 ms: the handshake, and half a round trip
				for i := 0; ; i++ {
					size := 1 << 20
					if i < 12 {
						size = 500
						time.Sleep(3 * time.Millisecond)
					}
					if _, cancelled := c.Write(make([]byte, size)); cancelled != nil {
						return
					}
				}
			}()
		}
	}()
	relay.dial = func(ctx context.Context, _ string, _ int) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "tcp", source.Addr().String())
	}
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	go relay.Serve(t.Context(), l, 80, func(net.Conn) bool { return true })
	const downloads = 20
	for range downloads {
		c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp", l.Addr().String())
		if err != nil {
			t.Fatal(err)
		}
		_, _ = c.Write([]byte("GET /big HTTP/1.1\r\nHost: a.test\r\n\r\n"))
		time.AfterFunc(1500*time.Millisecond, func() { abort(c) }) // the first byte is due at 1600 ms, and a full queue behind it
	}
	time.Sleep(1800 * time.Millisecond)
	relay.Set(conditions.Network{}, 0, 1)
	for began := time.Now(); relay.Counts().Open > 0; time.Sleep(10 * time.Millisecond) {
		if time.Since(began) > 3*time.Second {
			t.Fatalf("%d of %d cancelled downloads are still open", relay.Counts().Open, downloads)
		}
	}
}

func TestWhatIsOnItsWayIsBounded(t *testing.T) {
	for _, size := range []int{1, chunkMax} { // small pieces hold their own size, and large ones stop at the bound
		relay := NewRelay()
		relay.Set(conditions.Network{DelayMS: 10_000}, 1, 1)
		near, device := net.Pipe()
		far, remote := net.Pipe()
		go relay.pump(t.Context(), remote, device, nil, true)
		var before, after runtime.MemStats
		runtime.GC()
		runtime.ReadMemStats(&before)
		_ = near.SetWriteDeadline(time.Now().Add(500 * time.Millisecond))
		taken := 0
		for piece := make([]byte, size); ; taken += size {
			if _, err := near.Write(piece); err != nil {
				break
			}
		}
		runtime.GC()
		runtime.ReadMemStats(&after)
		if held := int(after.HeapAlloc) - int(before.HeapAlloc); held > queued+(1<<20) || taken > queued+2*chunkMax || taken < min(queued, 100*size) { //nolint:gosec // a heap's size
			t.Errorf("pieces of %d: %d bytes on their way hold %d KB", size, taken, held>>10)
		}
		_, _ = near.Close(), far.Close()
	}
}
