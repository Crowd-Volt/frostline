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
	"slices"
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
	relay.ask("shop.example.test")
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

// takes has try take want and at most half as much again. A busy machine only ever adds time, so a try that took longer is made again, and
// one that was shorter is wrong at once.
func takes(t *testing.T, what string, want time.Duration, try func() time.Duration) {
	t.Helper()
	var got time.Duration
	for range 10 {
		if got = try(); got < want-5*time.Millisecond || got <= want*3/2 {
			break
		}
	}
	if got < want-5*time.Millisecond || got > want*3/2 {
		t.Errorf("%s took %v, want about %v", what, got.Round(time.Millisecond), want)
	}
}

func TestARequestCostsTheRoundTripsItWouldCost(t *testing.T) {
	relay, client, asked := rig(t, func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("ok")) })
	relay.Set(conditions.Network{DelayMS: 200}, 1, 1)
	request := func() time.Duration {
		_, took, err := get(t, client, "/")
		if err != nil || asked.Load() != "shop.example.test" {
			t.Fatal(err, asked.Load())
		}
		return took
	}
	takes(t, "the first request (handshake and exchange)", 400*time.Millisecond, func() time.Duration {
		client.CloseIdleConnections()
		return request()
	})
	takes(t, "the next on the same connection", 200*time.Millisecond, request)
}

func TestTheRateIsSharedByEveryConnection(t *testing.T) {
	body := bytes.Repeat([]byte("x"), 100_000)
	relay, client, _ := rig(t, func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write(body) })
	relay.Set(conditions.Network{DownKbps: 3200}, 1, 1) // 400 KB a second: two of 100 KB take half a second
	takes(t, "200 KB at 400 KB/s", 500*time.Millisecond, func() time.Duration {
		began := time.Now()
		done := make(chan error, 2)
		for range 2 {
			go func() { _, _, err := get(t, client, "/"); done <- err }()
		}
		if err := errors.Join(<-done, <-done); err != nil {
			t.Fatal(err)
		}
		return time.Since(began)
	})
	for began := time.Now(); relay.Counts().BytesDown < 200_000 && time.Since(began) < 20*time.Second; { // the client has a piece before it is counted
		time.Sleep(time.Millisecond)
	}
	if c := relay.Counts(); c.BytesDown < 200_000 || c.Connections < 2 {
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
	if err != nil || n != 500_000 || took > 15*time.Second {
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
	if _, took, err := get(t, client, "/"); err == nil || took > 10*time.Second {
		t.Errorf("an open download went on offline: %v %v", took, err)
	}
	if _, took, err := get(t, client, "/"); err == nil || took > 10*time.Second {
		t.Errorf("a new connection went through offline: %v %v", took, err)
	}
}

func TestAnotherProcessIsRefused(t *testing.T) { refuses(t, NewRelay(), false) }

func TestOneConnectionTooManyIsRefused(t *testing.T) {
	relay := NewRelay()
	relay.counts.open.Store(maxOpen)
	refuses(t, relay, true)
}

func refuses(t *testing.T, relay *Relay, own bool) {
	t.Helper()
	relay.ask("a")
	relay.dial = func(context.Context, string, int) (net.Conn, error) {
		t.Error("the connection went on")
		return nil, errors.New("far enough")
	}
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	go relay.Serve(t.Context(), l, 80, func(net.Conn) bool { return own })
	if c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp", l.Addr().String()); err == nil { // else it was reset at once
		defer func() { _ = c.Close() }()
		_, _ = fmt.Fprint(c, "GET / HTTP/1.1\r\nHost: a\r\n\r\n")
		if _, err := c.Read(make([]byte, 1)); err == nil {
			t.Error("the connection was served")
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

// A name may lead elsewhere the next time it is asked for: what is dialled is the address that was checked.
func TestTheAddressThatWasCheckedIsTheOneDialled(t *testing.T) {
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	relay, asked := NewRelay(), 0
	relay.resolve = func(context.Context, string, string) ([]netip.Addr, error) {
		if asked++; asked == 1 {
			return []netip.Addr{netip.MustParseAddr("127.0.0.1")}, nil
		}
		return []netip.Addr{netip.MustParseAddr("169.254.169.254")}, nil
	}
	c, err := relay.dialHost(t.Context(), "rebinding.invalid", l.Addr().(*net.TCPAddr).Port) //nolint:forcetypeassert // a TCP listener's
	if err != nil || asked != 1 {
		t.Fatalf("the checked address was not the one dialled: %v, looked up %d times", err, asked)
	}
	_ = c.Close()
	if _, err := relay.dialHost(t.Context(), "rebinding.invalid", 80); !errors.Is(err, errBlocked) {
		t.Errorf("the next answer was not checked: %v", err)
	}
}

func TestUploadsGoAtTheUploadRate(t *testing.T) {
	relay, client, _ := rig(t, func(_ http.ResponseWriter, r *http.Request) { _, _ = io.Copy(io.Discard, r.Body) })
	relay.Set(conditions.Network{DownKbps: 80_000, UpKbps: 800}, 1, 1) // 100 KB a second
	takes(t, "50 KB up at 100 KB/s", 500*time.Millisecond, func() time.Duration {
		began := time.Now()
		request, err := http.NewRequestWithContext(t.Context(), http.MethodPost, "http://shop.example.test/", bytes.NewReader(make([]byte, 50_000)))
		if err != nil {
			t.Fatal(err)
		}
		reply, err := client.Do(request)
		if err != nil {
			t.Fatal(err)
		}
		_ = reply.Body.Close()
		return time.Since(began)
	})
}

// sent is one connection of a device that looked names up: its first bytes, and the host they went to ("" where the relay refused it).
func sent(t *testing.T, bytes string, names ...string) (host string, refused []conditions.Refused) {
	t.Helper()
	relay := NewRelay()
	went := make(chan string, 1)
	relay.dial = func(_ context.Context, host string, _ int) (net.Conn, error) {
		went <- host
		return nil, errors.New("far enough")
	}
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	go relay.Serve(t.Context(), l, 1883, func(net.Conn) bool { return true })
	for _, name := range names {
		relay.lookup(t.Context(), name, "x")
	}
	c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = c.Close() }()
	_, _ = c.Write([]byte(bytes))
	_ = c.SetReadDeadline(time.Now().Add(20 * time.Second))
	if _, err = c.Read(make([]byte, 1)); errors.Is(err, os.ErrDeadlineExceeded) {
		t.Fatal("the connection neither went on nor ended")
	}
	for began := time.Now(); relay.Counts().Open > 0 && time.Since(began) < 20*time.Second; {
		time.Sleep(time.Millisecond)
	}
	select {
	case host = <-went:
	default:
	}
	return host, relay.Refused()
}

func TestBytesThatNameNoHostGoToTheOnlyOneTheyCanBeFor(t *testing.T) {
	const login = "\x10\x20\x00\x04MQTT user:password for mqtt.example.test"
	if host, refused := sent(t, login, "mqtt.example.test", "mqtt.example.test"); host != "mqtt.example.test" || len(refused) != 0 {
		t.Errorf("the only host looked up did not get the bytes: %q, %v", host, refused)
	}
	for _, names := range [][]string{nil, {"mqtt.example.test", "ads.other.test"}} { // however long ago: the app may have kept the address
		want := []conditions.Refused{{Port: 1883, Times: 1, Why: fmt.Sprintf("the connection does not say which of %d names it is for", len(names))}}
		if host, refused := sent(t, login, names...); host != "" || !slices.Equal(refused, want) {
			t.Errorf("with %q looked up the bytes went to %q; %v", names, host, refused)
		}
	}
}

// The relay dials from outside the device, where some of the box's guards take it for the account's own process.
func TestOnlyANameTheDeviceLookedUpIsReached(t *testing.T) {
	if host, refused := sent(t, "GET / HTTP/1.1\r\nHost: API.example.test.:1883\r\n\r\n", "api.example.test", "b.test"); host != "api.example.test" || len(refused) != 0 {
		t.Errorf("a name it looked up was not reached: %q, %v", host, refused)
	}
	for _, named := range []string{"127.0.0.1", "[::1]", "localhost", "other.test", "api.example.test.other.test"} {
		first := []string{"GET / HTTP/1.1\r\nHost: " + named + ":1883\r\n\r\n"}
		if strings.HasSuffix(named, "t") { // a TLS client names no address
			first = append(first, string(hello(t, named)))
		}
		for _, bytes := range first {
			host, refused := sent(t, bytes, "api.example.test", "b.test")
			if host != "" || len(refused) != 1 || refused[0].Port != 1883 || !strings.Contains(refused[0].Why, "did not look this name up") {
				t.Errorf("%s was dialled as %q; %v", named, host, refused)
			}
		}
	}
	for _, name := range []string{"localhost", "app.localhost", "127.0.0.1", "::1", "printer.local", "1.0.0.127.in-addr.arpa", strings.Repeat("a", 250) + ".test"} {
		if relayed(name) { // else a lookup of it would do
			t.Errorf("%s leads to the relay", name)
		}
	}
}

func TestTheRelayRemembersAsManyNamesAsAnAppLooksUp(t *testing.T) {
	relay := NewRelay()
	for i := range 2 * askedMax {
		relay.ask(fmt.Sprintf("h%d.test", i))
	}
	if host, _ := relay.whose(fmt.Sprintf("h%d.test", 2*askedMax-1)); host == "" || len(relay.asked) != askedMax {
		t.Errorf("%d names are kept, the last one is %q", len(relay.asked), host)
	}
}

func TestACancelledDownloadLeavesNothingOpen(t *testing.T) {
	relay := NewRelay()
	relay.ask("a.test")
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
		if time.Since(began) > 15*time.Second {
			t.Fatalf("%d of %d cancelled downloads are still open", relay.Counts().Open, downloads)
		}
	}
}

// An app that fills all it can must not end its own conditions. MEASURED 2026-12-22, 512 connections and 400 for lookups, all full: at most
// 352 MB under Fast 4G and Crowded venue, the kernel's socket buffers (130 MB) and Go's garbage included.
func TestAnAppCannotFillTheKeepersMemory(t *testing.T) {
	const most = 2*maxOpen*(queued+chunkMax) + namesMax*messageMax + askedMax*253
	if keeperMemory != "512M" || most > 320<<20 {
		t.Errorf("an app can fill %d MB of the keeper's %s", most>>20, keeperMemory)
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
