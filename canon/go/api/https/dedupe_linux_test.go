package https

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

// A call id is used once per token: a resent call frame (the same id) is refused as duplicate before the core is dialled,
// so a call never runs twice.
func TestRepeatedCallIDIsRefused(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
		mustSend(t, conn, wire.Exit{Code: 0})
	}})
	call := testCall("alice")
	if _, err := h.client.Call(context.Background(), call, nil, Streams{}, nil, nil); err != nil {
		t.Fatal(err)
	}
	_, err := h.client.Call(context.Background(), call, nil, Streams{}, nil, nil)
	var remote *RemoteError
	if !errors.Is(err, ErrDuplicate) || !errors.As(err, &remote) || remote.Status != http.StatusConflict {
		t.Fatalf("second call with the same id: %v", err)
	}
	if n := h.core.dialled(); n != 1 {
		t.Fatalf("the core was dialled %d times", n)
	}
	if _, err = h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil); err != nil {
		t.Fatalf("a fresh id: %v", err)
	}
}

// Ids are per token, forgotten after the window, and at most dedupeCap are kept per token (oldest dropped first).
func TestCallIDWindowAndCap(t *testing.T) {
	s, err := NewServer(&Config{Auth: fakeAuth{}, Policy: allowAll{}, Blobs: &memBlobs{}, Core: &fakeCore{}, Unpinned: true,
		Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	now := time.Unix(1_000_000, 0)
	s.now = func() time.Time { return now }
	if !s.firstUse("a", "id1") || s.firstUse("a", "id1") {
		t.Fatal("a repeat within the window was accepted")
	}
	if !s.firstUse("b", "id1") {
		t.Fatal("another token's id was refused")
	}
	now = now.Add(dedupeWindow - time.Second)
	if s.firstUse("a", "id1") {
		t.Fatal("forgotten before the window ended")
	}
	now = now.Add(2 * time.Second)
	if !s.firstUse("a", "id1") {
		t.Fatal("still refused after the window")
	}
	for i := range dedupeCap {
		if !s.firstUse("c", wire.CallID("n"+strconv.Itoa(i))) {
			t.Fatalf("id %d refused", i)
		}
	}
	if !s.firstUse("c", "extra") || !s.firstUse("c", "n0") {
		t.Fatal("the oldest id was not dropped at the cap")
	}
	if s.firstUse("c", wire.CallID("n"+strconv.Itoa(dedupeCap-1))) {
		t.Fatal("a recent id was dropped")
	}
	if recent := s.seen["c"]; recent == nil || len(recent.ids) > dedupeCap {
		t.Fatal("the token log is missing or over the cap")
	}
}

// refusingBlobs refuses writes and opens with one core _blob refusal, and stats too when stat is set.
type refusingBlobs struct {
	refusal wire.BlobRefusal
	stat    bool
}

func (r refusingBlobs) err() error {
	return &BlobError{Refusal: r.refusal, Message: "refused by the core"}
}

func (r refusingBlobs) Stat(context.Context, Digest) (BlobState, error) {
	if r.stat {
		return BlobState{}, r.err()
	}
	return BlobState{}, nil
}

func (r refusingBlobs) Write(_ context.Context, _ Digest, _, _ int64, body io.Reader) (BlobState, error) {
	_, _ = io.Copy(io.Discard, body)
	return BlobState{}, r.err()
}

func (r refusingBlobs) Open(context.Context, Digest) (*os.File, error) { return nil, r.err() }

// A core _blob refusal keeps its kind through serve on HEAD, PUT and a call's slot: space is 507 and not retried, input
// is protocol, interrupted and store are unavailable (retried, then reported), and the blob kinds keep their sentinels.
func TestBlobStoreRefusalsKeepTheirKind(t *testing.T) {
	for _, tc := range []struct {
		refusal wire.BlobRefusal
		kind    Kind
	}{
		{wire.BlobSpace, KindSpace},
		{wire.BlobInput, KindProtocol},
		{wire.BlobInterrupted, KindUnavailable},
		{wire.BlobStore, KindUnavailable},
		{wire.BlobMissing, KindBlobMissing},
		{wire.BlobMismatch, KindBlobMismatch},
		{wire.BlobRange, KindBlobRange},
	} {
		t.Run(string(tc.refusal), func(t *testing.T) {
			var remote *RemoteError
			for _, stat := range []bool{false, true} { // refused on PUT, then already on HEAD
				h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, store: refusingBlobs{refusal: tc.refusal, stat: stat},
					script: func(t *testing.T, _ *wire.Conn, _ *wire.Call, _ []*os.File) { t.Error("the core was reached") }})
				_, err := h.client.Upload(context.Background(), tempFile(t, []byte("payload")))
				if !errors.As(err, &remote) || remote.Kind != tc.kind {
					t.Fatalf("upload (stat refused %v): %v", stat, err)
				}
				if tc.refusal == wire.BlobSpace && remote.Status != http.StatusInsufficientStorage {
					t.Fatalf("space answered %d", remote.Status)
				}
			}
			var err error
			if tc.refusal == wire.BlobMismatch || tc.refusal == wire.BlobRange {
				return // never an answer to an open
			}
			// The same kinds when the store refuses to open a call's committed slot.
			o := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, store: openRefusing{newMemBlobs(t), tc.refusal},
				script: func(t *testing.T, _ *wire.Conn, _ *wire.Call, _ []*os.File) { t.Error("the core was reached") }})
			call := testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInFile})
			_, err = o.client.Call(context.Background(), call, []*os.File{tempFile(t, []byte("bundle"))}, Streams{}, nil, nil)
			if !errors.As(err, &remote) || remote.Kind != tc.kind {
				t.Fatalf("call slot: %v", err)
			}
		})
	}
}

// openRefusing stores uploads but refuses to open them.
type openRefusing struct {
	*memBlobs
	refusal wire.BlobRefusal
}

func (o openRefusing) Open(context.Context, Digest) (*os.File, error) {
	return nil, &BlobError{Refusal: o.refusal, Message: "refused by the core"}
}

// scopeGrab records the scope it is shown, then overwrites it.
type scopeGrab struct{ seen chan Scope }

func (p scopeGrab) Admit(_ context.Context, g Grant, _ *wire.Call) error {
	if len(g.Scopes) > 0 {
		p.seen <- g.Scopes[0]
		g.Scopes[0] = "admin"
	}
	return nil
}

// The policy's scopes are a copy: a policy cannot widen the authenticator's grant for later requests.
func TestPolicyGetsItsOwnScopes(t *testing.T) {
	p := scopeGrab{seen: make(chan Scope, 2)}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x", Scopes: []Scope{"drive"}}, policy: p,
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) { mustSend(t, conn, wire.Exit{Code: 0}) }})
	for range 2 {
		if _, err := h.client.Call(context.Background(), testCall(""), nil, Streams{}, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	if a, b := <-p.seen, <-p.seen; a != "drive" || b != "drive" {
		t.Fatalf("scopes %q then %q: a policy changed the token's grant", a, b)
	}
}

// Ruling 36: the member's authenticated requests are capped across all of its tokens, so two tokens cannot double the
// member's share; a refused request reaches neither the token store's limit nor the core.
func TestPerMemberLimitAcrossTokens(t *testing.T) {
	release := make(chan struct{})
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{PerToken: 8, Member: 3},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			<-release
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	other, err := NewClient(h.server.URL, h.pin, "other-token", Build{}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	errs := make(chan error, 3)
	for i := range 3 {
		c := h.client
		if i == 2 {
			c = other
		}
		go func() {
			_, cerr := c.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
			errs <- cerr
		}()
	}
	deadline := time.Now().Add(10 * time.Second)
	for h.core.dialled() < 3 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	for _, c := range []*Client{h.client, other} {
		ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
		_, err = c.Call(ctx, testCall("alice"), nil, Streams{}, nil, nil)
		stop()
		var remote *RemoteError
		if !errors.As(err, &remote) || remote.Kind != KindLimit || !strings.Contains(remote.Message, "account") {
			t.Errorf("fourth concurrent call of the member: want the account limit, got %v", err)
		}
	}
	if n := h.core.dialled(); n != 3 {
		t.Errorf("the core was dialled %d times", n)
	}
	close(release)
	for range 3 {
		if cerr := <-errs; cerr != nil {
			t.Errorf("call under the limit failed: %v", cerr)
		}
	}
}

// The dedupe memory is bounded: at most dedupeTokens token logs, the stalest dropped for a new token.
func TestCallIDTokenLogsAreBounded(t *testing.T) {
	s, err := NewServer(&Config{Auth: fakeAuth{}, Policy: allowAll{}, Blobs: &memBlobs{}, Core: &fakeCore{}, Unpinned: true,
		Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	now := time.Unix(1_000_000, 0)
	s.now = func() time.Time { return now }
	for i := range dedupeTokens + 10 {
		now = now.Add(time.Second)
		s.firstUse(TokenName("t"+strconv.Itoa(i)), "id")
	}
	if len(s.seen) != dedupeTokens {
		t.Fatalf("%d token logs", len(s.seen))
	}
	if _, kept := s.seen["t0"]; kept {
		t.Fatal("the stalest token's log was kept")
	}
	if _, kept := s.seen[TokenName("t"+strconv.Itoa(dedupeTokens+9))]; !kept {
		t.Fatal("the newest token's log was dropped")
	}
}

// refuseOnce refuses the first call with err and admits the rest.
type refuseOnce struct {
	err  error
	done atomic.Bool
}

func (p *refuseOnce) Admit(context.Context, Grant, *wire.Call) error {
	if p.done.CompareAndSwap(false, true) {
		return p.err
	}
	return nil
}

// missingOnce answers the first open as missing (an eviction), then opens normally.
type missingOnce struct {
	*memBlobs
	done atomic.Bool
}

func (m *missingOnce) Open(ctx context.Context, d Digest) (*os.File, error) {
	if m.done.CompareAndSwap(false, true) {
		return nil, ErrBlobMissing
	}
	return m.memBlobs.Open(ctx, d)
}

// failDialOnce fails the first dial (a core restart), then dials next.
type failDialOnce struct {
	next Dialer
	done atomic.Bool
}

func (f *failDialOnce) Dial(ctx context.Context) (*wire.Conn, error) {
	if f.done.CompareAndSwap(false, true) {
		return nil, errors.New("connection refused")
	}
	return f.next.Dial(ctx)
}

// REVIEW-1599-r1 B1: a call refused before its frame reached the core ran nowhere, so its id is forgotten and the same
// call (same id) is accepted when resent: after a policy refusal, a missing slot blob, and a failed core dial. The core
// runs it exactly once.
func TestRefusedCallIDCanBeResent(t *testing.T) {
	exit := func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) { mustSend(t, conn, wire.Exit{Code: 0}) }
	for _, tc := range []struct {
		setup func(t *testing.T) (*harness, *wire.Call, []*os.File)
		name  string
		first Kind
	}{
		{name: "scope", first: KindScope, setup: func(t *testing.T) (*harness, *wire.Call, []*os.File) {
			return newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, policy: &refuseOnce{err: ErrScope}, script: exit}),
				testCall("alice"), nil
		}},
		{name: "policy failure", first: KindUnavailable, setup: func(t *testing.T) (*harness, *wire.Call, []*os.File) {
			return newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, policy: &refuseOnce{err: errors.New("broken")}, script: exit}),
				testCall("alice"), nil
		}},
		{name: "missing slot blob", first: KindBlobMissing, setup: func(t *testing.T) (*harness, *wire.Call, []*os.File) {
			h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, store: &missingOnce{memBlobs: newMemBlobs(t)}, script: exit})
			return h, testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInFile}), []*os.File{tempFile(t, []byte("bundle"))}
		}},
		{name: "core unreachable", first: KindUnavailable, setup: func(t *testing.T) (*harness, *wire.Call, []*os.File) {
			dial := &failDialOnce{}
			h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, dialer: dial, script: exit})
			dial.next = h.core
			return h, testCall("alice"), nil
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h, call, files := tc.setup(t)
			_, err := h.client.Call(context.Background(), call, files, Streams{}, nil, nil)
			var remote *RemoteError
			if !errors.As(err, &remote) || remote.Kind != tc.first || h.core.dialled() != 0 {
				t.Fatalf("first: %v (core dialled %d)", err, h.core.dialled())
			}
			if _, err = h.client.Call(context.Background(), call, files, Streams{}, nil, nil); err != nil {
				t.Fatalf("resend with the same id: %v", err)
			}
			if n := h.core.dialled(); n != 1 {
				t.Fatalf("the core was dialled %d times", n)
			}
			if _, err = h.client.Call(context.Background(), call, files, Streams{}, nil, nil); !errors.Is(err, ErrDuplicate) {
				t.Fatalf("a third send after the call ran: %v", err)
			}
		})
	}
}

// scopeBlobs refuses everything the way serve.Blobs reports a core authorization refusal: ErrScope.
type scopeBlobs struct{ *memBlobs }

func (scopeBlobs) Stat(context.Context, Digest) (BlobState, error) {
	return BlobState{}, fmt.Errorf("%w: denied", ErrScope)
}

// scopeWrites stats normally and refuses writes with ErrScope.
type scopeWrites struct{ *memBlobs }

func (scopeWrites) Write(_ context.Context, _ Digest, _, _ int64, body io.Reader) (BlobState, error) {
	_, _ = io.Copy(io.Discard, body)
	return BlobState{}, fmt.Errorf("%w: denied", ErrScope)
}

// scopeOpens stores uploads and refuses opens with ErrScope.
type scopeOpens struct{ *memBlobs }

func (scopeOpens) Open(context.Context, Digest) (*os.File, error) {
	return nil, fmt.Errorf("%w: denied", ErrScope)
}

// REVIEW-1599-r1 N3: a core authorization refusal on HEAD, PUT or a call's slot is scope (403), not a retried
// unavailable.
func TestBlobStoreScopeRefusal(t *testing.T) {
	for name, store := range map[string]BlobStore{"head": scopeBlobs{newMemBlobs(t)}, "put": scopeWrites{newMemBlobs(t)}} {
		h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, store: store})
		_, err := h.client.Upload(context.Background(), tempFile(t, []byte("payload")))
		var remote *RemoteError
		if !errors.Is(err, ErrScope) || !errors.As(err, &remote) || remote.Status != http.StatusForbidden {
			t.Fatalf("%s: %v", name, err)
		}
	}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, store: scopeOpens{newMemBlobs(t)},
		script: func(t *testing.T, _ *wire.Conn, _ *wire.Call, _ []*os.File) { t.Error("the core was reached") }})
	call := testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInFile})
	if _, err := h.client.Call(context.Background(), call, []*os.File{tempFile(t, []byte("bundle"))}, Streams{}, nil, nil); !errors.Is(err, ErrScope) {
		t.Fatalf("slot: %v", err)
	}
}
