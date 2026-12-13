package https

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"io"
	"net/http"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

// twoTokens are two tokens of one member: an admin token and an agent token, each its own credential.
func twoTokens() fakeAuth {
	return fakeAuth{"secret-token": Grant{Name: "admin", Key: 1}, "token-b": Grant{Name: "agent", Key: 2}}
}

func (h *harness) agentClient(t *testing.T) *Client {
	t.Helper()
	c, err := NewClient(h.server.URL, h.pin, "token-b", Build{}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	c.retry = []time.Duration{time.Millisecond}
	return c
}

// outStatus asks GET /v2/out/<d> as c and returns the HTTP status, the refusal kind and the body.
func outStatus(t *testing.T, c *Client, d Digest, rng string) (int, string, []byte) {
	t.Helper()
	req, err := c.request(t.Context(), http.MethodGet, "/v2/out/"+d.String(), http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	if rng != "" {
		req.Header.Set("Range", rng)
	}
	resp, err := c.do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	body, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, resp.Header.Get(HeaderError), body
}

// A parked output is served only to the token its call announced it to (REVIEW-1666 item 1). Another token of the same
// member, an uploaded input of the member and a sha nobody announced all get the same typed refusal, and the announced
// token still fetches, with a Range.
func TestOutIsServedOnlyToTheTokenItWasAnnouncedTo(t *testing.T) {
	data := outBytes(t, 5<<20) // over the inline limit, so the core parks it
	var h *harness
	h = newHarness(t, &harnessOpts{auth: twoTokens(), script: func(t *testing.T, conn *wire.Conn, c *wire.Call, fds []*os.File) {
		parkedScript(parkedFrame("rec", h.parkOn(data), int64(len(data))))(t, conn, c, fds)
	}})
	other := h.agentClient(t)
	input := h.parkOn(outBytes(t, 4<<10)) // an input the member uploaded: committed in the same store, never announced
	var got []byte
	sink := func(_ context.Context, _ wire.Artifact, f *os.File) error {
		var err error
		got, err = io.ReadAll(f)
		return err
	}
	exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sink)
	if err != nil || exit.Code != 0 || !bytes.Equal(got, data) {
		t.Fatalf("the announced token's fetch: %+v %v (%d bytes)", exit, err, len(got))
	}
	d := Digest(sha256.Sum256(data))
	if code, _, body := outStatus(t, h.client, d, "bytes=10-19"); code != http.StatusPartialContent || !bytes.Equal(body, data[10:20]) {
		t.Fatalf("the announced token's resume: %d, %d bytes", code, len(body))
	}
	for name, tc := range map[string]struct {
		c *Client
		d Digest
	}{
		"another token, the announced output": {other, d},
		"the owner token, an uploaded input":  {h.client, input},
		"another token, an uploaded input":    {other, input},
		"another token, a sha never stored":   {other, Digest(sha256.Sum256([]byte("nothing")))},
	} {
		if code, kind, _ := outStatus(t, tc.c, tc.d, ""); code != http.StatusForbidden || kind != string(KindScope) {
			t.Errorf("%s: %d %q, want 403 %s", name, code, kind, KindScope)
		}
	}
}

// An announcement is fetchable for as long as its call runs, however long, and ParkTTL after the call ends.
func TestOutAnnouncementLastsTheCallThenExpires(t *testing.T) {
	data := outBytes(t, 5<<20)
	log := &auditLog{}
	var h *harness
	var d Digest
	var during bool
	scripted := make(chan struct{}) // d and during are written on the script's goroutine: read them after this closes
	// The server's clock moves only when the test moves it: with the real one and a short TTL, the client's own fetch of the
	// output (after the exit frame) came too late on a loaded box and was refused as expired.
	const ttl = time.Minute
	var passed atomic.Int64
	pass := func(d time.Duration) { passed.Add(int64(d)) }
	h = newHarness(t, &harnessOpts{auth: twoTokens(), audit: log, limits: Limits{ParkTTL: ttl},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			d = h.parkOn(data)
			mustSend(t, conn, parkedFrame("rec", d, int64(len(data))))
			for end := time.Now().Add(time.Minute); !h.srv.announced(Grant{Name: "admin", Key: 1}, d) && time.Now().Before(end); {
				time.Sleep(5 * time.Millisecond) // the server relays the frame, and announces it, on its own goroutine
			}
			pass(100 * ttl) // the call is still running, however long
			during = h.srv.announced(Grant{Name: "admin", Key: 1}, d)
			close(scripted)
			_ = conn.Send(wire.Exit{Code: 0})
			_, _, _ = conn.Recv()
		}})
	began := time.Now()
	h.srv.now = func() time.Time { return began.Add(time.Duration(passed.Load())) } // before the first request
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil,
		func(context.Context, wire.Artifact, *os.File) error { return nil }); err != nil {
		t.Fatal(err)
	}
	<-scripted
	if !during {
		t.Fatal("the announcement expired while its call was still running")
	}
	if !h.srv.announced(Grant{Name: "admin", Key: 1}, d) {
		t.Fatal("the announcement did not last for its TTL after the call ended")
	}
	// The call's hold ends a moment after the client has its exit: the clock is moved past one TTL until it has.
	deadline := time.Now().Add(time.Minute) // a hang guard
	for h.srv.announced(Grant{Name: "admin", Key: 1}, d) {
		if time.Now().After(deadline) {
			t.Fatal("the announcement outlived its TTL after the call ended")
		}
		pass(ttl + time.Second)
		time.Sleep(10 * time.Millisecond)
	}
	if code, kind, _ := outStatus(t, h.client, d, ""); code != http.StatusForbidden || kind != string(KindScope) {
		t.Fatalf("an expired announcement: %d %q", code, kind)
	}
}

func (a *auditLog) waitRoute(t *testing.T, route string, n int) []Event {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		a.mu.Lock()
		var got []Event
		for i := range a.events {
			if a.events[i].Route == route {
				got = append(got, a.events[i])
			}
		}
		a.mu.Unlock()
		if len(got) >= n {
			return got
		}
		if time.Now().After(deadline) {
			t.Fatalf("%d %s audit events, want %d", len(got), route, n)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// /v2/out and the blob routes are audited with the call's sink (REVIEW-1666 item 2): token, sha, range, bytes and outcome.
func TestOutAndBlobRoutesAreAudited(t *testing.T) {
	data := outBytes(t, 1<<20)
	log := &auditLog{}
	h := newHarness(t, &harnessOpts{auth: twoTokens(), audit: log, script: parkedScript()})
	other := h.agentClient(t)
	d := h.parkOn(data)
	_ = h.srv.announce(Grant{Name: "admin", Key: 1}, d)
	if code, _, _ := outStatus(t, h.client, d, "bytes=10-19"); code != http.StatusPartialContent {
		t.Fatalf("fetch: %d", code)
	}
	if code, _, _ := outStatus(t, other, d, ""); code != http.StatusForbidden {
		t.Fatalf("refused fetch: %d", code)
	}
	outs := log.waitRoute(t, "out", 2)
	ok, refused := outs[0], outs[1]
	if ok.Token != "admin" || ok.Sha != d.String() || ok.Range != "bytes=10-19" || ok.Bytes != 10 || ok.Outcome != "ok" || ok.At.IsZero() {
		t.Errorf("out event: %+v", ok)
	}
	if refused.Token != "agent" || refused.Sha != d.String() || refused.Bytes != 0 || refused.Outcome != "refused:scope" {
		t.Errorf("refused out event: %+v", refused)
	}
	up := tempFile(t, outBytes(t, 3<<10))
	sum, err := h.client.Upload(context.Background(), up)
	if err != nil {
		t.Fatal(err)
	}
	heads, puts := log.waitRoute(t, "blob_head", 1), log.waitRoute(t, "blob_put", 1)
	if heads[0].Sha != sum.String() || heads[0].Token != "admin" || heads[0].Outcome != "ok" {
		t.Errorf("head event: %+v", heads[0])
	}
	if puts[0].Sha != sum.String() || puts[0].Bytes != 3<<10 || puts[0].Range == "" || puts[0].Outcome != "ok" {
		t.Errorf("put event: %+v", puts[0])
	}
}

// A call that exited keeps its exit code when its output cannot be fetched (REVIEW-1666 item 4): Call returns the exit beside a
// typed error that says the code, instead of an empty exit.
func TestExitCodeSurvivesAFailedOutputFetch(t *testing.T) {
	gone := Digest(sha256.Sum256([]byte("evicted")))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
		mustSend(t, conn, parkedFrame("rec", gone, 5<<20))
		_ = conn.Send(wire.Exit{Code: 7})
		_, _, _ = conn.Recv()
	}})
	exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil,
		func(context.Context, wire.Artifact, *os.File) error { return nil })
	var lost *OutputError
	var remote *RemoteError
	if !errors.As(err, &lost) || lost.Exit.Code != 7 || exit.Code != 7 || !errors.As(err, &remote) || remote.Kind != KindBlobMissing {
		t.Fatalf("a failed fetch: exit %+v, err %v", exit, err)
	}
	if !strings.Contains(err.Error(), "exited with code 7") {
		t.Fatalf("the error does not say the exit code: %v", err)
	}
}
