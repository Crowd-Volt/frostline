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
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

// REVIEW-1671 finding 1 (reviewer's probe): a parked output announced to the admin token reaches a call of the agent token as an input
// descriptor when the agent token names its sha in the slot header, without ever holding the bytes. /v2/out refuses that
// token, /v2/call does not, so the per-token binding is bypassed through push-file (install scope, 64 MiB) or any other
// verb that stages an input where a device-tree process can read it.
func TestSlotHeaderCannotNameAnotherTokensParkedOutput(t *testing.T) {
	data := outBytes(t, 5<<20)
	var h *harness
	var mu sync.Mutex
	var leaked []byte
	h = newHarness(t, &harnessOpts{auth: twoTokens(), script: func(t *testing.T, conn *wire.Conn, c *wire.Call, fds []*os.File) {
		if len(fds) == 0 { // the admin token's call: park and announce
			parkedScript(parkedFrame("rec", h.parkOn(data), int64(len(data))))(t, conn, c, fds)
			return
		}
		b, _ := io.ReadAll(fds[0]) // what the core would stage for push-file
		mu.Lock()
		leaked = b
		mu.Unlock()
		_ = conn.Send(wire.Exit{Code: 0})
		_, _, _ = conn.Recv()
	}})
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil,
		func(context.Context, wire.Artifact, *os.File) error { return nil }); err != nil {
		t.Fatal(err)
	}
	d := h.parkOn(data) // same digest the admin call parked
	other := h.agentClient(t)
	if code, _, _ := outStatus(t, other, d, ""); code != http.StatusForbidden {
		t.Fatalf("precondition: /v2/out should refuse the agent token, got %d", code)
	}
	call := testCall("alice", wire.FDSpec{Name: "file", Kind: wire.FDInFile})
	enc, err := wire.AppendFrame(nil, *call)
	if err != nil {
		t.Fatal(err)
	}
	req, err := other.request(t.Context(), http.MethodPost, "/v2/call", io.NopCloser(bytes.NewReader(enc)))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set(HeaderSlots, formatSlots([]Slot{{Name: "file", Blob: d}}))
	req.Header.Set("Content-Type", frames)
	resp, err := other.do(req)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = io.Copy(io.Discard, resp.Body)
	_ = resp.Body.Close()
	mu.Lock()
	defer mu.Unlock()
	if bytes.Equal(leaked, data) {
		t.Fatalf("the agent token got the admin token's parked output (%d bytes) as a call input; /v2/call slots are not bound to the token", len(leaked))
	}
}

// REVIEW-1671 finding 3 (reviewer's probe): two calls of one token announce the same sha; the first one's end starts the clock for both, so the
// second (still running) loses its announcement one ParkTTL later.
func TestOverlappingAnnouncementsShareOneClock(t *testing.T) {
	h := newHarness(t, &harnessOpts{auth: twoTokens(), limits: Limits{ParkTTL: time.Minute}})
	g := Grant{Name: "admin", Key: 1}
	d := h.parkOn([]byte("same output"))
	now := time.Now()
	h.srv.now = func() time.Time { return now }
	_ = h.srv.announce(g, d)           // call 1
	_ = h.srv.announce(g, d)           // call 2, still running
	h.srv.endAnnounced(g, []Digest{d}) // call 1 ends
	now = now.Add(2 * time.Minute)
	if !h.srv.announced(g, d) {
		t.Fatal("call 2 is still running but its announcement expired with call 1's clock")
	}
	h.srv.endAnnounced(g, []Digest{d}) // call 2 ends: the clock starts now, once
	now = now.Add(30 * time.Second)
	if !h.srv.announced(g, d) {
		t.Fatal("the announcement expired before one TTL after the last call ended")
	}
	now = now.Add(31 * time.Second)
	if h.srv.announced(g, d) {
		t.Fatal("the announcement outlived one TTL after the last call ended")
	}
}

// A blob one token uploaded is not another token's: HEAD says missing, a call slot naming it is refused as an unknown blob,
// and the second token gets it only by sending every byte again, which serve hashes without storing a second copy
// (REVIEW-1671 finding 1, ruling 1).
func TestASecondTokenMustSendTheBytesToUseABlob(t *testing.T) {
	data := outBytes(t, 3<<20)
	var seen atomic.Pointer[[]byte]
	h := newHarness(t, &harnessOpts{auth: twoTokens(), script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, fds []*os.File) {
		if len(fds) == 1 {
			b, _ := io.ReadAll(fds[0])
			seen.Store(&b)
		}
		_ = conn.Send(wire.Exit{Code: 0})
		_, _, _ = conn.Recv()
	}})
	other := h.agentClient(t)
	d, err := h.client.Upload(context.Background(), tempFile(t, data))
	if err != nil {
		t.Fatal(err)
	}
	slotCall := func(c *Client) {
		t.Helper()
		call := testCall("alice", wire.FDSpec{Name: "file", Kind: wire.FDInFile})
		enc, aerr := wire.AppendFrame(nil, *call)
		if aerr != nil {
			t.Fatal(aerr)
		}
		req, rerr := c.request(t.Context(), http.MethodPost, "/v2/call", io.NopCloser(bytes.NewReader(enc)))
		if rerr != nil {
			t.Fatal(rerr)
		}
		req.Header.Set(HeaderSlots, formatSlots([]Slot{{Name: "file", Blob: d}}))
		req.Header.Set("Content-Type", frames)
		resp, derr := c.do(req)
		if derr != nil {
			t.Fatal(derr)
		}
		_, _ = io.Copy(io.Discard, resp.Body)
		_ = resp.Body.Close()
	}
	slotCall(other)
	if seen.Load() != nil {
		t.Fatal("the second token used a blob it never sent")
	}
	if st, serr := other.stat(t.Context(), d, other.retries()); serr != nil || st.Committed || st.Offset != 0 {
		t.Fatalf("HEAD for the second token: %+v %v", st, serr)
	}
	before := h.blobs.received
	// Wrong bytes under the right name never bind, however the request is shaped.
	err = other.UploadAs(context.Background(), tempFile(t, outBytes(t, len(data))), d)
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindBlobMismatch {
		t.Fatalf("wrong bytes under the sha: %v", err)
	}
	slotCall(other)
	if seen.Load() != nil {
		t.Fatal("wrong bytes bound a blob to the second token")
	}
	// The right bytes do, and are not stored again.
	if err = other.UploadAs(context.Background(), tempFile(t, data), d); err != nil {
		t.Fatal(err)
	}
	if h.blobs.received != before {
		t.Fatalf("the proof stored %d more bytes", h.blobs.received-before)
	}
	slotCall(other)
	if got := seen.Load(); got == nil || !bytes.Equal(*got, data) {
		t.Fatal("the second token cannot use a blob it proved")
	}
}

// A full table refuses the next entry and keeps every live one; only an expired entry is ever dropped (ruling 2). The
// call that was refused an announcement still returns its exit code, with a note saying the output was not offered.
func TestAFullHoldTableFailsClosed(t *testing.T) {
	h := newHarness(t, &harnessOpts{auth: twoTokens(), limits: Limits{ParkTTL: time.Minute}})
	admin, agent := Grant{Name: "admin", Key: 1}, Grant{Name: "agent", Key: 2}
	now := time.Now()
	h.srv.now = func() time.Time { return now }
	var first Digest
	for i := range holdsPerToken {
		d := Digest(sha256.Sum256([]byte{byte(i), byte(i >> 8)}))
		if i == 0 {
			first = d
		}
		if err := h.srv.announce(admin, d); err != nil {
			t.Fatalf("announcement %d: %v", i, err)
		}
	}
	extra := Digest(sha256.Sum256([]byte("one more")))
	if err := h.srv.announce(admin, extra); !errors.Is(err, errHoldsFull) {
		t.Fatalf("a full table took one more: %v", err)
	}
	if len(h.srv.holds) != holdsPerToken || !h.srv.announced(admin, first) {
		t.Fatalf("a full table grew or lost a live entry: %d entries", len(h.srv.holds))
	}
	if err := h.srv.announce(agent, extra); err != nil {
		t.Fatalf("one token's full table refused another token: %v", err)
	}
	// Ended calls expire, and then there is room again.
	for i := range holdsPerToken {
		h.srv.endAnnounced(admin, []Digest{Digest(sha256.Sum256([]byte{byte(i), byte(i >> 8)}))})
	}
	if !h.srv.announced(admin, first) {
		t.Fatal("an ended announcement expired before its TTL")
	}
	now = now.Add(2 * time.Minute)
	if err := h.srv.announce(admin, extra); err != nil {
		t.Fatalf("expired entries did not make room: %v", err)
	}
}

func TestARefusedAnnouncementStillReturnsTheExitCode(t *testing.T) {
	data := outBytes(t, 5<<20)
	var h *harness
	h = newHarness(t, &harnessOpts{grant: Grant{Name: "x", Key: 3}, script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
		mustSend(t, conn, parkedFrame("rec", h.parkOn(data), int64(len(data))))
		_ = conn.Send(wire.Exit{Code: 4})
		_, _, _ = conn.Recv()
	}})
	for i := range holdsPerToken {
		if err := h.srv.announce(Grant{Name: "x", Key: 3}, Digest(sha256.Sum256([]byte{byte(i), 1, byte(i >> 8)}))); err != nil {
			t.Fatal(err)
		}
	}
	var stderr bytes.Buffer
	var called atomic.Bool
	exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stderr: &stderr}, nil, sinkCalled(&called))
	if err != nil || exit.Code != 4 || called.Load() || !strings.Contains(stderr.String(), "was not offered") {
		t.Fatalf("a refused announcement: exit %+v err %v sink %v stderr %q", exit, err, called.Load(), stderr.String())
	}
}

// The bundle verbs obey the same binding (ruling 1): a token that holds a manifest but not the files it names is told they
// are missing by need, and refused by assemble; once it proves the bytes, assemble runs and its output is the token's.
func TestBundleVerbsOnlyUseBlobsTheTokenHolds(t *testing.T) {
	file := outBytes(t, 2<<20)
	fd := Digest(sha256.Sum256(file))
	manifest := []byte(`{"v":1,"entries":[{"path":"a","dir":true},{"path":"a/f","mode":420,"size":2097152,"sha256":"` + fd.String() + `"}]}`)
	assembled := Digest(sha256.Sum256([]byte("the assembled tar")))
	h := newHarness(t, &harnessOpts{auth: twoTokens(), script: func(t *testing.T, conn *wire.Conn, c *wire.Call, _ []*os.File) {
		result := `{"missing":[]}`
		if bytes.Contains(c.Args, []byte("assemble")) {
			result = `{"sha":"` + assembled.String() + `","size":10}`
		}
		_ = conn.Send(wire.Exit{Code: 0, Result: []byte(result)})
		_, _, _ = conn.Recv()
	}})
	if _, err := h.client.Upload(context.Background(), tempFile(t, file)); err != nil { // the admin token holds the file
		t.Fatal(err)
	}
	other := h.agentClient(t)
	md, err := other.Upload(context.Background(), tempFile(t, manifest)) // the agent token holds only the manifest
	if err != nil {
		t.Fatal(err)
	}
	run := func(action string) (wire.Exit, error) {
		call := testCall("alice")
		call.Verb, call.Args = "_blob", []byte(`{"action":"`+action+`","sha":"`+md.String()+`"}`)
		return other.Call(context.Background(), call, nil, Streams{}, nil, nil)
	}
	exit, err := run("need")
	if err != nil || string(exit.Result) != `{"missing":[1]}` {
		t.Fatalf("need for a token that does not hold the file: %s %v", exit.Result, err)
	}
	var remote *RemoteError
	if _, err = run("assemble"); !errors.As(err, &remote) || remote.Kind != KindBlobMissing {
		t.Fatalf("assemble over a file the token does not hold: %v", err)
	}
	if err = other.UploadAs(context.Background(), tempFile(t, file), fd); err != nil { // proves the bytes
		t.Fatal(err)
	}
	if exit, err = run("need"); err != nil || string(exit.Result) != `{"missing":[]}` {
		t.Fatalf("need after the proof: %s %v", exit.Result, err)
	}
	if _, err = run("assemble"); err != nil {
		t.Fatalf("assemble after the proof: %v", err)
	}
	if !h.srv.usable(Grant{Name: "agent", Key: 2}, assembled) || h.srv.usable(Grant{Name: "admin", Key: 1}, assembled) {
		t.Fatal("the assembled bundle is not exactly the assembling token's")
	}
	if _, err = run("get"); !errors.As(err, &remote) || remote.Kind != KindScope {
		t.Fatalf("a _blob action other than need and assemble: %v", err)
	}
}

// An empty file has no blob: the client never sends one (callerio.Bundle) and the core never reads one, so the guard must
// not ask for it. A real build has them (an unsigned bundle's _CodeSignature/CodeSignature is 0 bytes): before this, need
// named the empty file and the client failed "the box asked for entry N, which is not a file of this bundle".
func TestBundleVerbsNeedNoBlobForAnEmptyFile(t *testing.T) {
	empty := Digest(sha256.Sum256(nil))
	manifest := []byte(`{"v":1,"entries":[{"path":"a","dir":true},{"path":"a/Current","link":"_CodeSignature"},` +
		`{"path":"a/_CodeSignature","dir":true},{"path":"a/_CodeSignature/CodeSignature","mode":420,"size":0,"sha256":"` + empty.String() + `"}]}`)
	assembled := Digest(sha256.Sum256([]byte("the assembled tar")))
	h := newHarness(t, &harnessOpts{auth: twoTokens(), script: func(t *testing.T, conn *wire.Conn, c *wire.Call, _ []*os.File) {
		result := `{"missing":[]}`
		if bytes.Contains(c.Args, []byte("assemble")) {
			result = `{"sha":"` + assembled.String() + `","size":10}`
		}
		_ = conn.Send(wire.Exit{Code: 0, Result: []byte(result)})
		_, _, _ = conn.Recv()
	}})
	agent := h.agentClient(t)
	md, err := agent.Upload(context.Background(), tempFile(t, manifest))
	if err != nil {
		t.Fatal(err)
	}
	run := func(action string) (wire.Exit, error) {
		call := testCall("alice")
		call.Verb, call.Args = "_blob", []byte(`{"action":"`+action+`","sha":"`+md.String()+`"}`)
		return agent.Call(context.Background(), call, nil, Streams{}, nil, nil)
	}
	if exit, err := run("need"); err != nil || string(exit.Result) != `{"missing":[]}` {
		t.Fatalf("need over a tree whose only file is empty: %s %v", exit.Result, err)
	}
	if _, err := run("assemble"); err != nil {
		t.Fatalf("assemble over a tree whose only file is empty: %v", err)
	}
	if !h.srv.usable(Grant{Name: "agent", Key: 2}, assembled) {
		t.Fatal("the assembled bundle is not the assembling token's")
	}
}

// The guard decides an entry is empty by its digest, never by its declared size: a manifest that says size 0 for a digest
// the token does not hold (another token's blob) is still asked for and refused, whatever the core would say of that size.
func TestBundleVerbsAskForADigestDeclaredEmpty(t *testing.T) {
	file := []byte("another token's file")
	fd := Digest(sha256.Sum256(file))
	manifest := []byte(`{"v":1,"entries":[{"path":"a","mode":420,"size":0,"sha256":"` + fd.String() + `"}]}`)
	h := newHarness(t, &harnessOpts{auth: twoTokens(), script: func(t *testing.T, conn *wire.Conn, c *wire.Call, _ []*os.File) {
		_ = conn.Send(wire.Exit{Code: 0, Result: []byte(`{"missing":[]}`)})
		_, _, _ = conn.Recv()
	}})
	if _, err := h.client.Upload(context.Background(), tempFile(t, file)); err != nil { // the admin token holds the file
		t.Fatal(err)
	}
	agent := h.agentClient(t)
	md, err := agent.Upload(context.Background(), tempFile(t, manifest))
	if err != nil {
		t.Fatal(err)
	}
	run := func(action string) (wire.Exit, error) {
		call := testCall("alice")
		call.Verb, call.Args = "_blob", []byte(`{"action":"`+action+`","sha":"`+md.String()+`"}`)
		return agent.Call(context.Background(), call, nil, Streams{}, nil, nil)
	}
	exit, err := run("need")
	if err != nil || string(exit.Result) != `{"missing":[0]}` {
		t.Fatalf("need for a digest declared empty: %s %v", exit.Result, err)
	}
	var remote *RemoteError
	if _, err = run("assemble"); !errors.As(err, &remote) || remote.Kind != KindBlobMissing {
		t.Fatalf("assemble over a digest declared empty that the token does not hold: %v", err)
	}
}
