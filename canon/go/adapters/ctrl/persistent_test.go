package ctrl

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestPersistentClientDoesNotReplayOnReconnect(t *testing.T) {
	var dials atomic.Int64
	var sent atomic.Int64
	client := NewPersistent(func(context.Context) (net.Conn, error) {
		current := dials.Add(1)
		local, remote := net.Pipe()
		go serveTestConnection(t, remote, current, &sent)
		return local, nil
	})
	t.Cleanup(client.Retire)
	ctx := t.Context()
	identity, err := client.ConnectedIdentity(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if same, againErr := client.ConnectedIdentity(ctx); againErr != nil || same != identity || dials.Load() != 1 {
		t.Fatalf("identity of the reused connection: %+v, %v, %d dials", same, againErr, dials.Load())
	}
	old := client.Bind(identity)
	if _, err := old.Call(ctx, "tap", json.RawMessage("{}")); err == nil {
		t.Fatal("lost reply succeeded")
	}
	if n := sent.Load(); n != 1 || dials.Load() != 1 {
		t.Fatalf("failed exchange: %d writes on %d connections", n, dials.Load())
	}
	if _, err := old.Call(ctx, "tap", json.RawMessage("{}")); !errors.Is(err, ErrStale) {
		t.Fatalf("bound request was not fenced on reconnect: %v", err)
	}
	if n := sent.Load(); n != 1 || dials.Load() != 2 {
		t.Fatalf("reconnect: %d writes on %d connections", n, dials.Load())
	}
}

// An app relaunch replaces the server behind the same endpoint. The identity of a reused connection is asked again, so a call
// binds to the server that is there now, not the one the connection remembered: the first tap after a relaunch was refused as
// "tap receiver changed before injection" (h2h 12-15, 2 of 2 runs).
func TestPersistentIdentityIsTheServerThatAnswersNow(t *testing.T) {
	var dials atomic.Int64
	var sent atomic.Int64
	client := NewPersistent(func(context.Context) (net.Conn, error) {
		current := dials.Add(1)
		local, remote := net.Pipe()
		if current == 1 {
			go func() { // the app that is relaunched: it answers the first ping, then its process is gone
				serveOnePing(t, remote, current)
				_ = remote.Close()
			}()
		} else {
			go serveTestConnection(t, remote, current, &sent)
		}
		return local, nil
	})
	t.Cleanup(client.Retire)
	ctx := t.Context()
	first, err := client.ConnectedIdentity(ctx)
	if err != nil || first.Generation != 1 {
		t.Fatalf("first identity %+v, %v", first, err)
	}
	now, err := client.ConnectedIdentity(ctx)
	if err != nil || now.Generation != 2 || dials.Load() != 2 {
		t.Fatalf("identity after the relaunch %+v, %v, %d dials", now, err, dials.Load())
	}
	if _, err := client.Bind(now).Call(ctx, "tap", json.RawMessage("{}")); errors.Is(err, ErrStale) {
		t.Fatalf("a call bound to the live identity was fenced: %v", err)
	}
	if sent.Load() != 1 {
		t.Fatalf("%d taps reached the live server", sent.Load())
	}
}

// A relaunch keeps the device's supervisor, so the reused connection stays open and the same server moves to the next
// generation behind it. The tap that follows within the reuse window binds the generation that answers now: the label
// lookup's fenced read and the tap both reach the server on that one connection. Before #3180 the tap bound the generation
// the connection remembered, its fenced read found the new one and dropped the connection, and the tap's redial was refused
// as "tap receiver changed before injection" (lab 4, 12-16: 18 of 20 CLI relaunch, wait, tap rounds).
func TestAGenerationThatMovesOnALiveConnectionRebindsTheNextTap(t *testing.T) {
	var current atomic.Uint64
	current.Store(4)
	r := &resident{generation: func(int, int) Generation { return Generation(current.Load()) }}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	ctx := t.Context()
	open := func() Identity {
		t.Helper()
		identity, err := client.ConnectedIdentity(ctx)
		if err != nil {
			t.Fatal(err)
		}
		bound := client.Bind(identity)
		if _, err := bound.Tree(ctx, identity, true, false); err != nil {
			t.Fatalf("label lookup at generation %d: %v", identity.Generation, err)
		}
		if _, err := bound.Call(ctx, "tap", json.RawMessage("{}")); err != nil {
			t.Fatalf("tap at generation %d: %v", identity.Generation, err)
		}
		return identity
	}
	if first := open(); first.Generation != 4 {
		t.Fatalf("first tap bound %+v", first)
	}
	current.Store(5) // relaunch: same server, next generation
	if next := open(); next.Generation != 5 {
		t.Fatalf("the tap after the relaunch bound %+v", next)
	}
	if _, _, dials := r.snapshot(); dials != 1 {
		t.Fatalf("the live connection was dropped: %d dials", dials)
	}
}

// serveOnePing answers one ping with generation, as serveTestConnection does.
func serveOnePing(t *testing.T, conn net.Conn, generation int64) {
	t.Helper()
	var header [4]byte
	if _, err := io.ReadFull(conn, header[:]); err != nil {
		return
	}
	body := make([]byte, binary.BigEndian.Uint32(header[:]))
	if _, err := io.ReadFull(conn, body); err != nil {
		return
	}
	var req request
	if err := json.Unmarshal(body, &req); err != nil || req.Method != "ping" {
		t.Errorf("unexpected request: %s", body)
		return
	}
	payload, err := json.Marshal(struct {
		JSONRPC string   `json:"jsonrpc"`
		Result  Identity `json:"result"`
		ID      uint64   `json:"id"`
	}{Result: Identity{Version: 2, Session: "test", Epoch: "00000000000000000000000000000000",
		Generation: Generation(generation)}, JSONRPC: "2.0", ID: req.ID}) //nolint:gosec // a test dial count
	if err != nil {
		t.Error(err)
		return
	}
	binary.BigEndian.PutUint32(header[:], uint32(len(payload))) //nolint:gosec // bounded test identity
	_, _ = conn.Write(append(header[:], payload...))
}

func serveTestConnection(t *testing.T, conn net.Conn, generation int64, sent *atomic.Int64) {
	t.Helper()
	defer func() { _ = conn.Close() }()
	for id := uint64(1); ; id++ {
		var header [4]byte
		if _, err := io.ReadFull(conn, header[:]); err != nil {
			return
		}
		size := binary.BigEndian.Uint32(header[:])
		if size == 0 || size > maxRequest {
			t.Errorf("invalid frame size: %d", size)
			return
		}
		body := make([]byte, size)
		if _, err := io.ReadFull(conn, body); err != nil {
			t.Error(err)
			return
		}
		var req request
		if err := json.Unmarshal(body, &req); err != nil || req.ID != id {
			t.Errorf("unexpected sequence: %+v, %v, want %d", req, err, id)
			return
		}
		if req.Method == "tap" {
			sent.Add(1)
			return
		}
		if req.Method != "ping" {
			t.Errorf("unexpected request: %+v", req)
			return
		}
		result := Identity{Version: 2, Session: "test", Epoch: "00000000000000000000000000000000",
			Generation: Generation(generation)} //nolint:gosec // test generations are positive dial counts
		payload, err := json.Marshal(struct {
			JSONRPC string   `json:"jsonrpc"`
			Result  Identity `json:"result"`
			ID      uint64   `json:"id"`
		}{Result: result, JSONRPC: "2.0", ID: req.ID})
		if err != nil {
			t.Error(err)
			return
		}
		binary.BigEndian.PutUint32(header[:], uint32(len(payload))) //nolint:gosec // bounded test identity
		if _, err := conn.Write(append(header[:], payload...)); err != nil {
			t.Error(err)
			return
		}
	}
}

// resident answers ping with its identity and tree with an empty tree, one
// request at a time on one connection, and records what it was asked.
type resident struct {
	generation func(dial int, ping int) Generation // identity for the nth ping on a connection
	fail       map[string]string                   // method -> remote error code, for the next requests
	calls      []string
	ids        []uint64
	mu         sync.Mutex
	dials      int
	dropOnTree bool
}

func (r *resident) dial(context.Context) (net.Conn, error) {
	r.mu.Lock()
	r.dials++
	dial := r.dials
	r.mu.Unlock()
	local, remote := net.Pipe()
	go r.serve(remote, dial)
	return local, nil
}

func (r *resident) serve(conn net.Conn, dial int) {
	defer func() { _ = conn.Close() }()
	pings := 0
	for {
		var header [4]byte
		if _, err := io.ReadFull(conn, header[:]); err != nil {
			return
		}
		body := make([]byte, binary.BigEndian.Uint32(header[:]))
		if _, err := io.ReadFull(conn, body); err != nil {
			return
		}
		var req request
		if json.Unmarshal(body, &req) != nil {
			return
		}
		r.mu.Lock()
		r.calls = append(r.calls, req.Method)
		r.ids = append(r.ids, req.ID)
		drop := r.dropOnTree && req.Method == "tree"
		code := r.fail[req.Method]
		r.mu.Unlock()
		if drop {
			return
		}
		if code != "" {
			body := []byte(fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"error":{"code":%q,"message":"injected","data":{}}}`, req.ID, code))
			binary.BigEndian.PutUint32(header[:], uint32(len(body))) //nolint:gosec // fixed test reply
			if _, err := conn.Write(append(header[:], body...)); err != nil {
				return
			}
			continue
		}
		result := `{"nodes":[]}`
		if req.Method == "ping" {
			pings++
			identity, _ := json.Marshal(Identity{Version: 2, Session: "test", Epoch: "00000000000000000000000000000000",
				Generation: r.generation(dial, pings)})
			result = string(identity)
		}
		reply := []byte(fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"result":%s}`, req.ID, result))
		binary.BigEndian.PutUint32(header[:], uint32(len(reply))) //nolint:gosec // fixed test reply
		if _, err := conn.Write(append(header[:], reply...)); err != nil {
			return
		}
	}
}

func (r *resident) snapshot() ([]string, []uint64, int) {
	r.mu.Lock()
	defer r.mu.Unlock()
	return slices.Clone(r.calls), slices.Clone(r.ids), r.dials
}

func steady(int, int) Generation { return 4 }

func testIdentity() Identity {
	return Identity{Version: 2, Session: "test", Epoch: "00000000000000000000000000000000", Generation: 4}
}

func TestPersistentFenceRunsEachReadAsOneUnitOnOneConnection(t *testing.T) {
	r := &resident{generation: steady}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	identity, err := client.ConnectedIdentity(t.Context())
	if err != nil || identity != testIdentity() {
		t.Fatalf("identity %+v, %v", identity, err)
	}
	for range 2 {
		if got, treeErr := client.Bind(identity).Tree(t.Context(), identity, true, false); treeErr != nil || string(got) != `{"nodes":[]}` {
			t.Fatalf("tree %s, %v", got, treeErr)
		}
	}
	calls, ids, dials := r.snapshot()
	wantCalls := []string{"ping", "ping", "tree", "ping", "ping", "tree", "ping"}
	wantIDs := []uint64{1, 2, 3, 4, 5, 6, 7}
	if dials != 1 || !slices.Equal(calls, wantCalls) || !slices.Equal(ids, wantIDs) {
		t.Fatalf("dials %d calls %v ids %v", dials, calls, ids)
	}
}

func TestPersistentFenceReportsAChangedResidentAndDropsTheConnection(t *testing.T) {
	// The trailing ping of the first read sees a new generation.
	r := &resident{generation: func(dial, ping int) Generation {
		if dial == 1 && ping == 2 {
			return 5
		}
		return 4
	}}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	if _, err := client.Tree(t.Context(), testIdentity(), true, false); !errors.Is(err, ErrStale) {
		t.Fatalf("a changed resident was not reported: %v", err)
	}
	if _, err := client.Tree(t.Context(), testIdentity(), true, false); err != nil {
		t.Fatalf("a new connection should serve the next read: %v", err)
	}
	if _, _, dials := r.snapshot(); dials != 2 {
		t.Fatalf("dials %d", dials)
	}
}

func TestPersistentFenceNeverReplaysALostRequest(t *testing.T) {
	r := &resident{generation: steady, dropOnTree: true}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	if _, err := client.Tree(t.Context(), testIdentity(), true, false); !errors.Is(err, io.EOF) {
		t.Fatalf("a dropped connection must report the failed read: %v", err)
	}
	r.mu.Lock()
	r.dropOnTree = false
	r.mu.Unlock()
	if _, err := client.Tree(t.Context(), testIdentity(), true, false); err != nil {
		t.Fatal(err)
	}
	calls, _, dials := r.snapshot()
	trees := 0
	for _, call := range calls {
		if call == "tree" {
			trees++
		}
	}
	if dials != 2 || trees != 2 {
		t.Fatalf("dials %d tree requests %d in %v: each request is sent once, on its own connection", dials, trees, calls)
	}
}

func TestPersistentFenceRefusesAnInvalidRequestBeforeDialing(t *testing.T) {
	r := &resident{generation: steady}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	if _, err := client.fenced(t.Context(), testIdentity(), "tree", json.RawMessage(`[]`)); !errors.Is(err, ErrProtocol) {
		t.Fatal(err)
	}
	if _, _, dials := r.snapshot(); dials != 0 {
		t.Fatalf("dialed %d times", dials)
	}
}

func TestAttachmentCaptureAndCallsShareOneConnectionInOrder(t *testing.T) {
	r := &resident{generation: steady}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	received := 0
	exchange := client.AttachmentExchange(func(conn net.Conn, first []byte) (io.ReadCloser, error) {
		if _, err := io.ReadFull(conn, first); err != nil {
			return nil, fmt.Errorf("receive test attachment: %w", err)
		}
		received++
		return io.NopCloser(strings.NewReader("pixels")), nil
	})
	if _, err := client.ConnectedIdentity(t.Context()); err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	errs := make(chan error, 6)
	for range 3 {
		wg.Add(2)
		go func() {
			defer wg.Done()
			_, file, err := exchange(t.Context(), "frame.capture", json.RawMessage(`{}`))
			if file != nil {
				_ = file.Close()
			}
			errs <- err
		}()
		go func() {
			defer wg.Done()
			_, err := client.Call(t.Context(), "tap", json.RawMessage(`{}`))
			errs <- err
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
	calls, ids, dials := r.snapshot()
	if dials != 1 || received != 3 || len(calls) != 7 {
		t.Fatalf("dials %d attachments %d calls %v", dials, received, calls)
	}
	for i, id := range ids {
		if id != uint64(i+1) { //nolint:gosec // a small slice index
			t.Fatalf("requests interleaved or skipped an ID: %v", ids)
		}
	}
}

func TestOneShotFenceIsAShortLivedPersistentClient(t *testing.T) {
	r := &resident{generation: steady}
	c := Client{Dial: r.dial, SingleConnectionFence: true}
	for range 2 {
		if _, err := c.Tree(t.Context(), testIdentity(), true, false); err != nil {
			t.Fatal(err)
		}
	}
	calls, ids, dials := r.snapshot()
	// Each read dials once: the dial's ping is the leading check, so a read is
	// ping, request, ping on the wire.
	if dials != 2 || strings.Join(calls, " ") != "ping tree ping ping tree ping" || !slices.Equal(ids, []uint64{1, 2, 3, 1, 2, 3}) {
		t.Fatalf("dials %d calls %v ids %v", dials, calls, ids)
	}
}

func TestRetireStopsFurtherDials(t *testing.T) {
	r := &resident{generation: steady}
	client := NewPersistent(r.dial)
	if _, err := client.ConnectedIdentity(t.Context()); err != nil {
		t.Fatal(err)
	}
	client.Retire()
	if _, err := client.Call(t.Context(), "tap", json.RawMessage(`{}`)); !errors.Is(err, ErrStale) {
		t.Fatalf("a retired client was used: %v", err)
	}
	if _, _, dials := r.snapshot(); dials != 1 {
		t.Fatalf("a retired client dialed again: %d", dials)
	}
}

func TestPersistentWaitForThePermitEndsWithTheContext(t *testing.T) {
	r := &resident{generation: steady}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	client.persistent.permit <- struct{}{} // another exchange holds the wire
	ctx, cancel := context.WithTimeout(t.Context(), 50*time.Millisecond)
	defer cancel()
	_, err := client.Call(ctx, "tap", json.RawMessage(`{}`))
	<-client.persistent.permit
	if !errors.Is(err, context.DeadlineExceeded) || !strings.Contains(err.Error(), "wait for device control") {
		t.Fatalf("waiting for the permit: %v", err)
	}
}

func TestPersistentConnectionDropsOnStaleRemoteErrorsAndKeepsTheOthers(t *testing.T) {
	for code, wantDials := range map[string]int{"stale-epoch": 2, "stale-session": 2, "busy": 1, "no-session": 1} {
		r := &resident{generation: steady, fail: map[string]string{"tap": code}}
		client := NewPersistent(r.dial)
		_, err := client.Call(t.Context(), "tap", json.RawMessage(`{}`))
		var remote *RemoteError
		if !errors.As(err, &remote) || remote.Code != code {
			t.Fatalf("%s: %v", code, err)
		}
		r.mu.Lock()
		r.fail = nil
		r.mu.Unlock()
		if _, err = client.Call(t.Context(), "tap", json.RawMessage(`{}`)); err != nil {
			t.Fatalf("%s: the next call: %v", code, err)
		}
		if _, ids, dials := r.snapshot(); dials != wantDials {
			t.Errorf("%s: %d dials, want %d (ids %v): a stale reply must drop the connection, any other remote error keeps it", code, dials, wantDials, ids)
		}
		client.Retire()
	}
}

func TestPersistentConnectionIsReusedOnlyWhileAWholeUnitFitsUnderTheCeiling(t *testing.T) {
	for name, tc := range map[string]struct {
		last      uint64
		wantDials int
	}{
		"a fence still fits":             {last: maxSequence - unitIDs, wantDials: 1},
		"a fence would pass the ceiling": {last: maxSequence - unitIDs + 1, wantDials: 2},
		"at the ceiling":                 {last: maxSequence, wantDials: 2},
	} {
		r := &resident{generation: steady}
		client := NewPersistent(r.dial)
		if _, err := client.ConnectedIdentity(t.Context()); err != nil {
			t.Fatal(err)
		}
		client.persistent.id = tc.last
		if _, err := client.Bind(testIdentity()).Tree(t.Context(), testIdentity(), true, false); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		_, ids, dials := r.snapshot()
		if dials != tc.wantDials {
			t.Errorf("%s: %d dials, want %d", name, dials, tc.wantDials)
		}
		for _, id := range ids {
			if id > maxSequence {
				t.Errorf("%s: request ID %d is past the ceiling", name, id)
			}
		}
		client.Retire()
	}
}

// A new connection reaches a resident that reports generation 5 on the dial's ping, serves the tree from it,
// and moves to generation 4 before the trailing ping. Without the leading comparison that read would be
// returned as a valid generation 4 read.
func TestFreshDialWrongResidentIsStale(t *testing.T) {
	r := &resident{generation: func(_ int, ping int) Generation {
		if ping == 1 {
			return 5
		}
		return 4
	}}
	for _, c := range []Client{NewPersistent(r.dial), {Dial: r.dial, SingleConnectionFence: true}} {
		if _, err := c.Tree(t.Context(), testIdentity(), true, false); !errors.Is(err, ErrStale) {
			t.Fatalf("fresh dial to another generation not stale: %v", err)
		}
		c.Retire()
	}
}

func TestAPanicInsideAUnitDropsTheConnection(t *testing.T) {
	r := &resident{generation: steady}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	if _, err := client.ConnectedIdentity(t.Context()); err != nil {
		t.Fatal(err)
	}
	func() {
		defer func() {
			if recover() == nil {
				t.Error("the unit's panic was swallowed")
			}
		}()
		_, _ = client.withPersistent(t.Context(), "tap", func(net.Conn, func() uint64, bool) (json.RawMessage, error) {
			panic("a handler bug in the middle of a frame")
		})
	}()
	if _, err := client.Call(t.Context(), "tap", json.RawMessage(`{}`)); err != nil {
		t.Fatalf("a call after a panic: %v", err)
	}
	if _, ids, dials := r.snapshot(); dials != 2 || ids[len(ids)-1] != 2 {
		t.Fatalf("dials %d, ids %v: the connection must be dropped after a panic and the next unit must start a new one", dials, ids)
	}
}
