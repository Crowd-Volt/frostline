package https

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"testing"
)

// The install line's one fetch: GET /i/CODE answers the installer with this box's invite written into it, pinned to the key
// the line pinned, and spends nothing.
func TestInvitePageRendersTheInstaller(t *testing.T) {
	enroller := &fakeEnroller{}
	h := invitePageHarness(t, enroller)
	code, body, header := getPath(t, h, "/i/k7q2-9xpm", "")
	if code != http.StatusOK || !bytes.HasPrefix(body, []byte("#!/bin/sh")) || header.Get("Cache-Control") != "no-store" {
		t.Fatalf("invite page: %d %q", code, body)
	}
	host := strings.TrimPrefix(h.server.URL, "https://")
	want := "inv='flinv4:" + host + ":" + hex.EncodeToString(h.pin[:]) + ":" + kitFingerprint() + ":"
	if !bytes.Contains(body, []byte(want)) || !bytes.Contains(body, []byte(":3:K7Q29XPM'\n")) || bytes.Contains(body, []byte("@INVITE_FROM_BOX@")) {
		t.Fatalf("the installer does not carry this box's invite (want %q):\n%s", want, body)
	}
	if enroller.calls != 0 || enroller.checks != 1 {
		t.Fatalf("the page spent the invite or did not check it: %d redeems, %d checks", enroller.calls, enroller.checks)
	}
}

// invitePageHarness is a box with a kit whose installer has the invite line to fill, and an enroller.
func invitePageHarness(t *testing.T, enroller Enroller, audit ...Auditor) *harness {
	t.Helper()
	var log Auditor
	if len(audit) > 0 {
		log = audit[0]
	}
	amd := []byte("amd64 front binary")
	builds := map[Target]Digest{"linux-amd64": Digest(sha256.Sum256(amd))}
	kit := &memKit{bins: map[Target][]byte{"linux-amd64": amd}, pins: builds, script: []byte("#!/bin/sh\ninv='@INVITE_FROM_BOX@'\necho install\n")}
	return newHarness(t, &harnessOpts{kit: kit, builds: builds, build: Build{Target: "linux-amd64"}, enroller: enroller, audit: log})
}

// getHost is GET path with a Host header of the caller's choosing.
func getHost(t *testing.T, h *harness, path, host string) (int, []byte) {
	t.Helper()
	req, err := http.NewRequestWithContext(t.Context(), http.MethodGet, h.server.URL+path, nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Host = host
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, b
}

// A refused code (unknown, used, withdrawn, expired: one answer) counts against its source like a refused redemption, and
// the page is then refused before the core is asked; a code that is not one at all counts the same. Fetching the page any
// number of times spends nothing: the same code still redeems once afterwards (a failed install keeps the invite).
func TestInvitePageIsGatedAndSpendsNothing(t *testing.T) {
	e := &fakeEnroller{}
	h := invitePageHarness(t, e)
	for range 3 {
		if code, _, _ := getPath(t, h, "/i/K7Q2-9XPM", ""); code != http.StatusOK {
			t.Fatalf("a live code: %d", code)
		}
	}
	if code, body := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != http.StatusOK || e.calls != 1 {
		t.Fatalf("the code after three page fetches did not redeem once: %d %s", code, body)
	}
	for i, bad := range []string{"NNNN-NNNN", "K7Q2-9XPU", "short", "K7Q29XPMK7Q29XPM", "K7Q2-9XP%27"} {
		if code, body, _ := getPath(t, h, "/i/"+bad, ""); code != http.StatusUnauthorized || bytes.Contains(body, []byte("#!")) {
			t.Fatalf("refusal %d (%s): %d %q", i, bad, code, body)
		}
	}
	asked := e.checks
	if code, _, _ := getPath(t, h, "/i/K7Q2-9XPM", ""); code != http.StatusTooManyRequests || e.checks != asked {
		t.Fatalf("after %d refused codes: %d, asked %d more", enrollIPFailures, code, e.checks-asked)
	}
}

// The host and port written into the installer are the ones the laptop dialed (an ssh tunnel's end, an IPv6 literal without
// its brackets); a Host header that is not a plain name or address is refused before the code is looked at.
func TestInvitePageHost(t *testing.T) {
	e := &fakeEnroller{}
	h := invitePageHarness(t, e)
	for host, want := range map[string]string{
		"127.0.0.1:7500": "flinv4:127.0.0.1:7500:", "[fd7a:115c:a1e0::5]:7401": "flinv4:fd7a:115c:a1e0::5:7401:", "box.tail.ts.net": "flinv4:box.tail.ts.net:443:",
	} {
		if code, body := getHost(t, h, "/i/K7Q29XPM", host); code != http.StatusOK || !bytes.Contains(body, []byte("inv='"+want)) {
			t.Fatalf("Host %q: %d %q", host, code, body)
		}
	}
	// a Go client will not send most broken Host headers, so the parser is asked directly; the kit's own refusal over the wire
	for _, host := range []string{"a'b:7401", "a b", "a$(x)", "h:0", "h:70000", "h:x", "", ":7401", "a\nb", "h/x:1", strings.Repeat("a", 254)} {
		if got, port, ok := requestHost(host); ok {
			t.Fatalf("Host %q taken as %q %d", host, got, port)
		}
	}
	if code, body := getHost(t, h, "/i/K7Q29XPM", "bad.example:7401"); code != http.StatusBadRequest || bytes.Contains(body, []byte("#!")) {
		t.Fatalf("a host the kit refuses to write: %d %q", code, body)
	}
}

// The code is in the path; no log line and no audit line may carry it, refused or answered.
func TestInvitePageNeverLogsTheCode(t *testing.T) {
	log := &auditLog{}
	h := invitePageHarness(t, &fakeEnroller{}, log)
	_, _, _ = getPath(t, h, "/i/K7Q2-9XPM", "")
	_, _, _ = getPath(t, h, "/i/QQQQ-QQQQ", "")
	log.mu.Lock()
	events := fmt.Sprintf("%+v", log.events)
	log.mu.Unlock()
	for _, secret := range []string{"K7Q2", "9XPM", "QQQQ"} {
		if strings.Contains(events, secret) || strings.Contains(h.log.String(), secret) {
			t.Fatalf("%s reached the audit or the log:\n%s\n%s", secret, events, h.log)
		}
	}
	if !strings.Contains(events, "installer") || !strings.Contains(events, "invite") {
		t.Fatalf("the page left no audit line: %s", events)
	}
}

// HTTP/1 is refused as on every route that takes a code, before the code is looked at.
func TestInvitePageHTTP1Refused(t *testing.T) {
	e := &fakeEnroller{}
	h := invitePageHarness(t, e)
	tlsConfig := ClientTLS(h.pin)
	tlsConfig.NextProtos = nil
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	hc := &http.Client{Transport: &http.Transport{TLSClientConfig: tlsConfig, Protocols: protocols}}
	defer hc.CloseIdleConnections()
	req, err := http.NewRequestWithContext(t.Context(), http.MethodGet, h.server.URL+"/i/K7Q29XPM", nil)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := hc.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.ProtoMajor != 1 || resp.StatusCode != http.StatusBadRequest || e.checks != 0 {
		t.Fatalf("HTTP/%d answer %d, %d checks", resp.ProtoMajor, resp.StatusCode, e.checks)
	}
}

// noAnchors checks codes like fakeEnroller but vouches for no manifest key, as a core that signs nothing would.
type noAnchors struct{ fakeEnroller }

func (n *noAnchors) Check(ctx context.Context, code string) (InviteAnchors, error) {
	_, err := n.fakeEnroller.Check(ctx, code)
	return InviteAnchors{}, err
}

// An installer is only answered with the anchors the core vouched for: none, no installer. Without an Enroller there are no
// codes and no page.
func TestInvitePageNeedsAnchorsAndAnEnroller(t *testing.T) {
	if code, body, _ := getPath(t, invitePageHarness(t, &noAnchors{}), "/i/K7Q29XPM", ""); code != http.StatusServiceUnavailable || bytes.Contains(body, []byte("#!")) {
		t.Fatalf("no anchors: %d %q", code, body)
	}
	amd := []byte("amd64 front binary")
	builds := map[Target]Digest{"linux-amd64": Digest(sha256.Sum256(amd))}
	none := newHarness(t, &harnessOpts{kit: &memKit{bins: map[Target][]byte{"linux-amd64": amd}, pins: builds, script: []byte("#!/bin/sh\n")}, builds: builds, build: Build{Target: "linux-amd64"}})
	if code, _, _ := getPath(t, none, "/i/K7Q29XPM", ""); code != http.StatusNotFound {
		t.Fatalf("a box without invites: %d", code)
	}
}

// The enroll gate is what protects a 40-bit invite code (invitecode): its numbers are part of the invite's strength, so
// changing one is a security decision made here on purpose, not a tuning change elsewhere (security read of PR 2414).
func TestEnrollGateNumbers(t *testing.T) {
	if enrollIPFailures != 5 || enrollTotalFailures != 40 || enrollWindow.Minutes() != 10 || enrollTracked != 512 {
		t.Fatalf("the enroll gate changed: %d per source, %d in all, per %v, %d sources: recompute the invite guess budget in enroll.go first",
			enrollIPFailures, enrollTotalFailures, enrollWindow, enrollTracked)
	}
}

// A server with a client kit must know the pin it is served with: it is what /i/CODE writes into every installer.
func TestAClientKitNeedsThePin(t *testing.T) {
	_, err := NewServer(&Config{Auth: testTokens(Grant{}), Policy: allowAll{}, Blobs: newMemBlobs(t), Core: &fakeCore{t: t}, Unpinned: true,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil)), ClientKit: &memKit{}, Enroller: &fakeEnroller{}})
	if !errors.Is(err, ErrConfig) {
		t.Fatalf("a client kit without a pin: %v", err)
	}
}
