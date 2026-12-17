package https

// REVIEW-1684b-1686-1688 probes (Opus 5.5, 11-26). Copy into canon/go/api/https/. Each one FAILS on f0721ba41.

import (
	"context"
	"encoding/binary"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

type rvbEnroller struct {
	delay time.Duration
	calls int
	mu    sync.Mutex
	ok    bool
}

func (e *rvbEnroller) Check(context.Context, string) (InviteAnchors, error) {
	return InviteAnchors{}, nil
}

// Enroll stands in for the serve Enroller: the core's redeem takes delay and commits whatever the request's context does.
func (e *rvbEnroller) Enroll(_ context.Context, _ string) (Enrollment, error) {
	e.mu.Lock()
	e.calls++
	e.mu.Unlock()
	time.Sleep(e.delay)
	if e.ok {
		return Enrollment{Token: "flt_x", Name: "laptop-1", Scopes: []string{"drive"}, Expires: 9}, nil
	}
	return Enrollment{}, ErrEnrollCode
}

func (e *rvbEnroller) count() int {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.calls
}

// Finding B2: one source sends a burst of refused codes on one HTTP/2 connection. enrollBlocked is checked before any
// failure is counted, so the whole burst reaches the Enroller (a core store write each) and its failures pass the box-wide
// total: enrollment is then closed for every other address for 10 minutes. One tailnet peer, one burst per window, keeps
// every invitee out.
func TestRVBOneSourceCannotCloseEnrollmentForTheBox(t *testing.T) {
	e := &rvbEnroller{delay: 300 * time.Millisecond}
	h := newHarness(t, &harnessOpts{enroller: e})
	var wg sync.WaitGroup
	for range 48 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			req, err := http.NewRequestWithContext(t.Context(), http.MethodPost, h.server.URL+"/v2/enroll", strings.NewReader(`{"code":"NNNNNNNN"}`))
			if err != nil {
				return
			}
			if resp, derr := h.client.http.Do(req); derr == nil {
				_, _ = io.Copy(io.Discard, resp.Body)
				_ = resp.Body.Close()
			}
		}()
	}
	wg.Wait()
	if n := e.count(); n > enrollIPFailures {
		t.Errorf("one source reached the Enroller %d times in one window (limit %d)", n, enrollIPFailures)
	}
	if h.srv.enrollBlocked(enrollKey{addr: netip.MustParseAddr("100.64.0.9")}, h.srv.now()) {
		t.Errorf("one source closed /v2/enroll for every other address")
	}
}

// Finding B3: an enrollment runs on a connection that has not authenticated, so the 10 s pre-auth deadline (or eviction by
// 256 newer strangers) closes it while the Enroller is still working. The code is spent and the token is issued, but the
// answer never reaches the laptop. Here the deadline is 300 ms and the redeem takes 800 ms (enrollTimeout allows 15 s).
func TestRVBEnrollmentOutlivesThePreAuthDeadline(t *testing.T) {
	e := &rvbEnroller{delay: 800 * time.Millisecond, ok: true}
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := LoadIdentity(context.Background(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	srv, err := NewServer(&Config{Auth: fakeAuth{}, Policy: allowAll{}, Blobs: newMemBlobs(t), Core: &fakeCore{t: t}, Unpinned: true,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Enroller: e, Limits: Limits{PreAuthWithin: 300 * time.Millisecond}})
	if err != nil {
		t.Fatal(err)
	}
	var lc net.ListenConfig
	raw, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	hs := srv.HTTPServer(&id)
	go func() { _ = hs.ServeTLS(srv.Listener(raw), "", "") }()
	t.Cleanup(func() { _ = hs.Close() })
	c, err := NewClient("https://"+raw.Addr().String(), id.Pin, "", Build{}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	got, err := c.Enroll(t.Context(), "K7Q29XPM")
	if err != nil || got.Token == "" {
		t.Fatalf("the code was spent (%d redeem) but the laptop got no token: %v", e.count(), err)
	}
}

// Finding A1: every Tailscale node's IPv6 address sits in tailnet6 (one /64 for the whole tailnet). The per-source caps
// (64 connections, 5 refused invites) then counted every IPv6 peer as one source: one peer filled it for all. The node
// addresses are made from tailnet6 here so that no real node address is written down; other IPv6 peers still fold to /64.
func TestRVBTailnetIPv6PeersAreSeparateSources(t *testing.T) {
	node := func(host uint32) string {
		b := tailnet6.Addr().As16()
		binary.BigEndian.PutUint32(b[12:], host)
		return netip.AddrPortFrom(netip.AddrFrom16(b), 50000).String()
	}
	a, b := sourceKey(node(0x000a0001)), sourceKey(node(0x000b0002))
	if a == b || !tailnet6.Contains(a) || !tailnet6.Contains(b) {
		t.Fatalf("two tailnet nodes share one source key %v / %v", a, b)
	}
	c, d := sourceKey("[2001:db8:1:2::a:1]:50000"), sourceKey("[2001:db8:1:2::b:2]:50000")
	if c != d || c != netip.MustParseAddr("2001:db8:1:2::") {
		t.Fatalf("two peers in one public /64 must share a source key: %v / %v", c, d)
	}
}
